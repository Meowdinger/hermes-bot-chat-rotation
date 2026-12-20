#!/usr/bin/env python3
"""Rotate one bot's Bot Chat via the SHARED Gateway (hermes gateway run).

Use ONLY when the backend is the shared Gateway (hermes gateway run / Hermes_Gateway task).
For the classic desktop serve / headless desktop serve use rotate_bot_chats.py instead.

Run with the Hermes venv python (needs `websockets`):
    venv/Scripts/python.exe rotate_shared_gateway.py <profile> [--dry-run]

Flow (matches SKILL.md "共享 Gateway 下的轮换"):
  gateway attach --json -> WS (subprotocols, max_size=None, ping_interval=None)
  -> profiles.list / session.list {title:'Bot Chat', include_hidden:true}
  -> session.mutate {operation:'archive', expected_revision}   (retry on revision_conflict)
  -> session.create {title:'Bot Chat', hidden:true, source:'gui'}
  -> session.resume -> prompt.submit {submission_id}
  -> verify via session.list / profiles.list / state.db
No secrets are printed (endpoint is 127.0.0.1, no ticket).
"""
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid

OPENING = """【新主对话开场 · 承接已归档的主对话】

你上一条主对话（本 profile 原来的 “Bot Chat”，会话 id {old}，共 {n} 条消息，起于 {date}）已按用户指示归档；本条会话就是接替它的新主对话。

先做有界承接（C 有界读·PM 2026-10-23 令，禁止全文滚动）：
1. session_search(session_id="{old}") —— 只取这一次默认返回（开头 20 条 + 结尾 10 条）；
2. 【禁止】再用 around_message_id 滚动读中段、禁止直接读 state.db 全文——旧会话的完整细节按需单点查询，不整包装载。
3. 若本 profile 的 handover/rotation-summary.md 存在（上一代承接摘要，路径固定为此），优先只读它，跳过第 1 步；首次缺失属正常，直接走第 1 步。
4. 字节闸（先量后读）：旧会话共 {n} 条、约 {chars} 字符（脚本实测已写入本句）。无论第 1 步返回多少，**每条只取前 1.5K 字符**加工；禁止「只读结尾 10 条」当替代（短而密的会话尾 10 条也可能超 120K）。单次承接装载硬上限 120K。

读完默认返回后，写两份东西：
A) 承接摘要（≤40 行）落盘到本 profile 的 handover/rotation-summary.md（覆盖旧摘要）：① 这条线在做什么；② 已完成并落盘的产出（给路径）；③ 未完成或卡住的点；④ 需要用户拍板的事项（每条带建议）。只写读到的、盘上能核的，不要猜数。
B) 用摘要内容开新对话工作，不再复述旧会话全文。"""


def hermes_root():
    env = os.environ.get("HERMES_HOME")
    if env:
        env = env.replace("\\", "/").rstrip("/")
        # HERMES_HOME may be the profiles/<name> dir or the hermes root
        parent = os.path.dirname(env)
        if os.path.basename(parent) == "profiles":
            return os.path.dirname(parent)
        return env
    local = os.environ.get("LOCALAPPDATA")
    if local and os.path.isdir(os.path.join(local, "hermes")):
        return os.path.join(local, "hermes").replace("\\", "/")
    return os.path.expanduser("~/.hermes").replace("\\", "/")


def profile_db(root, profile):
    if profile == "default":
        return root + "/state.db"
    return f"{root}/profiles/{profile}/state.db"


def attach(root, profile):
    env = os.environ.copy()
    env["HERMES_HOME"] = root if profile == "default" else f"{root}/profiles/{profile}"
    agent_dir = root + "/hermes-agent"
    cwd = agent_dir if os.path.isdir(agent_dir) else root
    p = subprocess.run([sys.executable, "-m", "hermes_cli.main", "gateway", "attach", "--json"],
                       cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
    lines = [x for x in p.stdout.splitlines() if x.strip().startswith("{")]
    if not lines:
        raise RuntimeError("gateway attach produced no json: " + (p.stdout + p.stderr)[-500:])
    return json.loads(lines[-1])


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry = "--dry-run" in argv
    if not args:
        print("usage: rotate_shared_gateway.py <profile> [--dry-run]")
        return 2
    profile = args[0]
    root = hermes_root()
    db = profile_db(root, profile)
    if not os.path.exists(db):
        print(f"state.db not found: {db}")
        return 2

    from websockets.sync.client import connect
    obj = attach(root, profile)
    ws = connect(obj["url"], subprotocols=obj.get("protocols") or [], max_size=None, ping_interval=None)
    ctr = {"i": 0}

    def call(method, params, timeout=60):
        ctr["i"] += 1
        rid = ctr["i"]
        ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        while True:
            msg = json.loads(ws.recv(timeout))
            if msg.get("id") == rid:
                return msg

    out = {"profile": profile, "endpoint": obj["url"], "dry_run": dry}
    prof = call("profiles.list", {})
    me = next((x for x in ((prof.get("result") or {}).get("profiles") or []) if x.get("name") == profile), None)
    canon = (me or {}).get("canonical_session") or {}
    out["canonical_id_before"] = canon.get("id")

    sl = call("session.list", {"profile": profile, "title": "Bot Chat", "include_hidden": True})
    holders = [s.get("session_id") for s in ((sl.get("result") or {}).get("sessions") or [])]
    out["title_holders_before"] = holders
    if sl.get("error"):
        out["title_list_error"] = sl["error"]
    old_id = holders[0] if holders else canon.get("id")
    out["old_id"] = old_id
    if not old_id:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 1

    c = sqlite3.connect(db)
    row = c.execute("select runtime_revision, message_count, started_at from sessions where id=?", (old_id,)).fetchone()
    chars = c.execute("select coalesce(sum(length(content)),0) from messages where session_id=?", (old_id,)).fetchone()[0]
    c.close()
    rev, n, started = row if row else (0, 0, time.time())
    date = time.strftime("%Y-%m-%d", time.localtime(started or time.time()))
    out.update({"runtime_revision": rev, "n": n, "chars": chars, "started": date})
    if dry:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    archived = False
    for _ in range(3):
        m = call("session.mutate", {"profile": profile, "session_id": old_id, "request_id": uuid.uuid4().hex,
                                    "expected_revision": rev, "operation": "archive",
                                    "payload": {"archived": True}})
        if m.get("result") is not None:
            archived = True
            out["archive_revision_after"] = (m["result"] or {}).get("revision")
            break
        err = m.get("error") or {}
        out.setdefault("archive_errors", []).append({"code": err.get("code"), "message": str(err.get("message"))[:200],
                                                       "data": err.get("data")})
        data = err.get("data") or {}
        if data.get("revision") is not None:
            rev = data["revision"]
            continue
        break
    if not archived:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 3

    created = call("session.create", {"profile": profile, "source": "gui", "title": "Bot Chat", "hidden": True,
                                       "follow_profile_config": True, "request_id": uuid.uuid4().hex})
    if created.get("error"):
        out["create_error"] = created["error"]
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 4
    res = created.get("result") or {}
    new_rt = res.get("session_id")
    out.update({"new_runtime_id": new_rt, "new_stored_id": res.get("stored_session_id")})

    rs = call("session.resume", {"profile": profile, "session_id": new_rt})
    out["resume"] = "ok" if rs.get("result") is not None else rs.get("error")
    text = OPENING.format(old=old_id, n=n, date=date, chars=chars)
    sub = call("prompt.submit", {"profile": profile, "session_id": new_rt, "text": text,
                                  "submission_id": uuid.uuid4().hex})
    if sub.get("error"):
        out["submit_error"] = sub["error"]
    else:
        sr = sub.get("result") or {}
        out["submit"] = {"status": sr.get("status"), "outcome": sr.get("outcome"), "admission_id": sr.get("admission_id")}

    time.sleep(3)
    sl2 = call("session.list", {"profile": profile, "title": "Bot Chat", "include_hidden": True})
    out["title_holders_after"] = [s.get("session_id") for s in ((sl2.get("result") or {}).get("sessions") or [])]
    prof2 = call("profiles.list", {})
    me2 = next((x for x in ((prof2.get("result") or {}).get("profiles") or []) if x.get("name") == profile), None)
    out["canonical_id_after"] = ((me2 or {}).get("canonical_session") or {}).get("id")
    c = sqlite3.connect(db)
    for r in c.execute("select id, title, title_source, archived, hidden, source, created_source, message_count from sessions where id in (?,?)",
                       (old_id, res.get("stored_session_id") or new_rt)).fetchall():
        out.setdefault("db_rows", []).append({"id": r[0], "title": r[1], "title_source": r[2], "archived": r[3],
                                               "hidden": r[4], "source": r[5], "created_source": r[6], "message_count": r[7]})
    c.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
