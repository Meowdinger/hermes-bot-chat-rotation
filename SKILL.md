---
name: bot-chat-rotation
description: "归档 bot 的主对话，另开一条会读旧对话的新主对话。"
version: 0.2.0
author: meowdinger, Hermes Agent
license: MIT
platforms: [windows, macos, linux]
metadata:
  hermes:
    tags: [Bot-Mode, Session, Rotation, Handoff]
    category: autonomous-ai-agents
---

# Bot 主对话轮换

把 bot 的主对话（Bot Chat）归档，另建一条同名的新的，并让新会话先做有界承接。走桌面后端，与 Bots 面板点击同一条路。

## When to Use

- 「把所有 bot 的主对话归档，开新的读旧的」「bot chat 轮换 / 重建 / 重开一条」。
- 某条线的主对话压满了，要换一条干净的接着跑。
- 不是这个：单会话 `/compact`（不换会话）、普通会话归档（右键归档即可）。

## 先认后端（决定走老脚本还是共享 Gateway 流程）

三种后端都可能是「桌面在跑」：

1. **旧桌面 serve**（Electron 的 `hermes serve`）：`GET /` 有 `window.__HERMES_SESSION_TOKEN__` token 页 → 用 `scripts/rotate_bot_chats.py` 老脚本。
2. **headless 桌面 serve**：`GET /` 返回 404 `Headless backend (hermes serve): web UI disabled` —— 桌面其实在跑，不要判「桌面没跑」也别重启。读本机 rendezvous：`~/.local/state/hermes/gateway-locks/host-desktop-serve.json`（pid/port/profiles）和同目录 `host-desktop-serve.token`（只进环境变量，不打印）；设 `HERMES_DESKTOP_URL=http://127.0.0.1:<port>`、`HERMES_SESSION_TOKEN=***` 再跑老脚本。token 错 → WS 403。若有 `host-serve.*`，选 pid 与当前 `--profile default serve` 进程一致的那份。
3. **共享 Gateway**（`hermes gateway run`，计划任务 Hermes_Gateway 托管）：没有 `GET /` token 页；老脚本的 `session.archive` / `session.title` 方法不存在（`-32601 unknown method`）→ 走「共享 Gateway 下的轮换」一节。

两套后端并存时 `desktop.log` 会出现 `409 Exclusive maintenance refused: Gateway runtime already owns profile …` —— 这是归属冲突，不是探活失败。

## 本质

- **默认只动脚本自己所在的 profile**（发给哪个 bot，就重置哪个）。每个 bot 的 skills 目录各有一份脚本，不带参数运行时目标就是它自己（HERMES_HOME，回退看安装路径）；全机轮换必须显式 `--all`。
- **Bot Chat 的身份 = (profile, 标题正好是 `Bot Chat`)**，没有 id 指针。用 `session.create {title:'Bot Chat', hidden:true, follow_profile_config:true}` 建，并在建的时候直接把标题带上（旧桌面路径是建完再 `session.title` 落标题——行是懒建的，不落标题就会开出第二条；共享 Gateway 没有 `session.title`，只能建时带）。
- **顺序：先归档旧行，再建新行。** 归档会让旧行让出 `Bot Chat` 这个名字（旧桌面路径：title 置 NULL、hidden=1；共享 Gateway 规范归档：title 清空、hidden=0）。所以归档后旧对话**只能按 id 读，按标题已找不到**——承接指令里必须写 id。
- **新会话的第一句就是有界承接指令**（见「承接方」）。不投这句，新主对话就是空的。
- 桌面后端 = Electron 起的 `hermes serve` 或共享 Gateway，端口与 token 每次现取。**`hermes -p X chat -q` 不算**：它建的会话不是 Bot Chat，点 bot 不会落到它上面。

## 跑（老脚本；适用于 1 旧 serve / 2 headless serve）

```bash
# Windows 必须直接用 Hermes venv 的 python：系统 python 缺 websockets 会 os.execv 转生，
# 而 Windows 的 execv 不替换映像 → 退出码 0、零输出、什么都没做。
C:/Users/<user>/AppData/Local/hermes/hermes-agent/venv/Scripts/python.exe \
  "<skill>/scripts/rotate_bot_chats.py" --dry-run        # 先看会动谁（默认：本 profile）
C:/Users/<user>/AppData/Local/hermes/hermes-agent/venv/Scripts/python.exe \
  "<skill>/scripts/rotate_bot_chats.py"                  # 轮换本 profile
C:/Users/<user>/AppData/Local/hermes/hermes-agent/venv/Scripts/python.exe \
  "<skill>/scripts/rotate_bot_chats.py" <bot> [<bot>]    # 指定 profile
C:/Users/<user>/AppData/Local/hermes/hermes-agent/venv/Scripts/python.exe \
  "<skill>/scripts/rotate_bot_chats.py" --all            # 本机全部（显式全量）
```

- 脚本无 argparse：未知 flag（含 `--help`）被静默忽略＝无参数＝轮换当前 profile。只许 `--dry-run` 探，绝不用真参数试用法。
- 脚本一条龙：找后端端口/token → `profiles.list` 取各 profile 的 `canonical_session` → `session.archive` → `session.create` → `session.title` → 回读 state.db（找得到就读，找不到只给 RPC 侧）核验 → `prompt.submit` 首句承接指令。首句模板在脚本顶部 `OPENING`。
- **共享 Gateway 上别用老脚本**：必报 `-32601 unknown method: session.archive`，按下一节手工流程走。

## 共享 Gateway（hermes-gateway-v1 / 多 profile 网关）下的轮换

1. 取连接：`HERMES_HOME=<profile> venv/Scripts/python.exe -m hermes_cli.main gateway attach --json` → `url` + `protocols`（含一次性 ticket subprotocol）；WS 连接带 `subprotocols=obj['protocols']`、`ping_interval=None`、`max_size=None`。
2. 等空闲：`session_turn_leases`（`expires_at > now`）清空才动手，不要打断在途回合。
3. 找旧会话：`session.list {profile, title:'Bot Chat', include_hidden:true}` → `sessions[0]['session_id']`（带 title 时不能同时传 scope；忙时会报 4001 `runtime_coordination_required`）。
4. 归档：`session.mutate {profile, session_id, request_id, expected_revision, operation:'archive', payload:{archived:true}}`。`expected_revision` 读 state.db `sessions.runtime_revision`；被拒 `revision_conflict` 时 error.data.revision 里带新值，换新 request_id 重试。归档会清 title、置 hidden=0。
5. 建新会话：`session.create {profile, source:'gui', title:'Bot Chat', hidden:true, follow_profile_config:true, request_id}` → 结果取 `session_id`（runtime id，`local-<hex>`；另有 `stored_session_id`）。
6. 投承接指令：先 `session.resume {profile, session_id}` 订阅，再 `prompt.submit {profile, session_id, text, submission_id:<非空 uuid>}` —— **必须带 `submission_id`（或 input_id），否则 4001 invalid_params**。
7. 核验：`session.list {title:'Bot Chat'}` 只返回新 id；`profiles.list` 的 `canonical_session.id` = 新 id；state.db 新行 `title='Bot Chat' hidden=1 source='gui'`（created_source desktop），旧行 `archived=1`。
8. 分步失败后从头检查状态（archive 与 create 可能已成功），不要重复归档或重复建会话；只差投递时重连 → `session.resume` → 补 `prompt.submit`。

现成脚本：`scripts/rotate_shared_gateway.py <profile> [--dry-run]` 已把上面 1–8 步写成一条龙（用 Hermes venv 的 python 跑）。实测：自轮换（当前回合的 lease 在自己手上、未等空闲）时 `session.list` / `session.mutate` 照常通过；`prompt.submit` 返回 `status=queued` 也算受理（数秒后新会话开跑）。文案里的「共 N 条消息」取 `sessions.message_count`，别用 `count(*) FROM messages`（同一逻辑消息在 messages 表有多行，实测 533 vs 3358）；`chars` 用 `SUM(LENGTH(content))`。

## 轮换错误速查（都踩过）

| 现象 | 原因 | 解法 |
|---|---|---|
| `桌面后端没找到：没有本地端口在提供 session token 页` | 后端是 headless serve 或共享 Gateway，已没有 token 页 | 按「先认后端」2 / 3 走 |
| `-32601 unknown method: session.archive`（或 `session.title`） | 共享 Gateway 没这两个方法 | `session.mutate(operation=archive)` + `session.create` 直接带 title |
| `4001 invalid_params`（prompt.submit） | 缺 `submission_id`（或 input_id） | 带上；并先 `session.resume` |
| `4001 runtime_coordination_required` | 会话忙；或 `session.list` 带 title 又带 scope | 等 lease 归零；带 title 时不传 scope |
| `revision_conflict` | `expected_revision` 过期 | 用 error.data.revision 当新的 expected_revision，换新 request_id 重试 |
| WS 连接被掐 / 1MB 限制 | 服务端重放 `gateway.ready` 大帧 | `max_size=None`、`ping_interval=None` |
| Windows：脚本退出码 0、零输出 | 系统 python 没 websockets，`os.execv` 转生失败（Windows execv 不换映像） | 直接用 Hermes venv 的 python 跑 |
| WS 403 | token 不对（拿错端口 / 拿错 kind 的 token） | 读同目录 `host-desktop-serve.token` 配 env；别拿别的端口 token 乱试 |
| 核验见「旧行 title 还在、新行不存在」 | 只拷了 `state.db`，没带 `-wal` | 连 `state.db-wal`/`-shm` 一起拷到 scratch，或走 RPC 核验 |
| 旧会话标题后来变成别的（如「Debug xxx exit code 1」） | 归档后桌面 LLM 自动标题 | 正常，它已让出 Bot Chat 名字 |
| 新行建好但 title 没落 / 开出两条 Bot Chat | 旧路径建完没落标题 | `session.create` 建时直接带 `title`；用 `session.list` 核唯一性 |

## 核验（不信 ACK）

- 旧行以 `archived=1` 为准；`hidden` 是 0 还是 1 **不是判据**（共享 Gateway 规范归档后 hidden=0；旧桌面后端是 1）。
- 新行 `title='Bot Chat'`、`archived=0`（hidden=1；source 依后端为 gui/desktop）。
- `profiles.list` 的 `canonical_session` 指向新 id。
- `prompt.submit` 返回 `submit.status=streaming` 属正常，不是失败；新线短时有 live lease 也属正常——先验收旧/新/canonical 三项，等承接回合自然结束后再复查；别把活跃 lease 当轮换失败。
- 本机有 `state.db` 就直读两行核验；**拷库必须带 `-wal`/`-shm`**（否则读到旧快照＝假故障）。

## 判定「该轮换谁」

- 只认 `archived=0` 且 `source='desktop'` 的在题行。
- 已归档会话的 token 计数是**冻结 anchor**（归档后不再更新），拿它判阈值会虚高 2–4 倍（实测 math 306K vs 真实 178,673；qp2-sec 553K vs 真实 133,559）→ 会把没过线的 bot 也轮掉（空闲轮换）。

## 承接方：有界承接（新主对话）

- 优先只看本 profile 的 `handover/rotation-summary.md`（先量大小再读；存在就只读它，跳过旧会话查询；缺失属正常）。
- 没有摘要时：只调一次 `session_search(session_id=<旧 id>)` 默认首 20／尾 10；结果进上下文前每条只取前 1,500 字符，总装载 ≤120K 字符。禁止 `around_message_id` 滚中段、禁止直接全量读 state.db、禁止顺着旧承接指令递归加载更早会话。
- 写回 ≤40 行 `handover/rotation-summary.md`：① 这条线在做什么 ② 已完成并落盘的产出（绝对路径）③ 未完成或卡住的点 ④ 需要业主拍板的事项（每条带建议）；只写读到的、盘上能核的。执行方自报与独立验收分列，旧快照不当现状。
- 若确需查旧会话细节：只读 state.db 查 `messages`，跳过以 `[Recent Summary` 开头的 user 行（压缩摘要重放），assistant 按前缀去重；但 PM 线要求有界读，不整包装载。

## 装到别的机器 / 别的 bot

- 把整个 `bot-chat-rotation/` 目录拷到目标机任意 profile 的 `skills/<category>/` 下就能用；**profiles 互不继承**，要每个 bot 都能用就逐 profile 拷一份。
- 目标机前提：桌面应用（或任何 `hermes serve` 后端 / 共享 Gateway）在跑、脚本能连上它的 127.0.0.1 WS。脚本不写死 profile 名、端口、路径；`HERMES_PYTHON` / `HERMES_DESKTOP_URL` / `HERMES_SESSION_TOKEN` 可覆盖探测结果。
- 后端在别的机器（SSH / 远程 connection）时，脚本要在**那台机器上**跑——它只走 127.0.0.1。

## 坑（其余）

- 动手前查 `session_turn_leases`：忙会话会被 `prompt.submit` 打断当前回合；用户只说「轮换」时等 lease 为空，不要擅自硬换。
- **自轮换**（业主令「本 BOT 也轮换掉」）：当前会话租约归自己不是拒绝理由；脚本会归档当前行并开新行起承接；当前回合的回复可能落在已归档旧线，别把新线还没回复当失败。
- **先处理过期 `handover/rotation-summary.md`**：轮换前读它第一行/旧 id 与 mtime；若写的是上一代（不是本次 old id，或 mtime 早于旧会话 started_at），先备份为 `.bak-<日期>` 并从默认路径移走，再轮换。否则新线按 OPENING 只读旧摘要、把陈年状态当现状。
- dry-run 的旧 id、消息数必须与目标 profile 的当前 Bot Chat 对上，避免短名/旧新代错换。
- 回退：旧桌面路径 `session.archive {archived:false}` 解归档；要让旧行拿回 `Bot Chat` 标题，得先让新行让位。
- 只动 `Bot Chat`，不碰别的会话；不手改 state.db。
