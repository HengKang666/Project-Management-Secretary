# 聊天工作台 · 后端接口契约（v0.2，2026-12-10）

错误码统一 `{"detail": {"code", "message"}}`；鉴权 `Authorization: Bearer <JWT>`。
前缀 REST `/api`，WS `/ws/chat`。新表在 PG schema `ad_chat`。
本契约只约束 `/api/chat/*`；`/api/todo/*` 老接口保持原结构，只多 6 个任务字段。

## 0. 公共模型

```
Conv = {"id","kind":"group|dm","name","creator_login","agent_session_id","members",
        "unread","last_seq","created_at"}
Msg = {"id","conversation_id","seq","sender_login","sender_name","sender_kind",
       "kind","body","card_json","reply_to_id","created_at"}
Draft = {"id","message_id","conversation_id","payload","status":"pending|confirmed|dismissed",
         "task_id","created_by","created_at"}
payload = {"title","owner":{"id","name"},"due","standard","done_way","priority","basis","advice"}
Task = {
  "id": 9,
  "title": "三季度预算执行分析",
  "owner": {"id": "wang", "name": "王建国"},
  "due": "2026-12-14T18:00:00+08:00",
  "status": "pending",
  "priority": "high",
  "done_way": "按 9 月口径汇总，出一页结论 + 附表",
  "standard": "一页结论 + 附表，数字与 9 月口径表对得上",
  "basis": "下周一前",
  "advice": {"steps": ["确认口径表版本"], "reasons": ["王建国发过 9 月口径表"],
             "risks": ["口径表可能已更新"], "missing": ["9 月口径表最新版"]},
  "source_message_id": 1001,
  "conversation_id": 1
}
```
`Task` 只由 `/api/chat/*` 返回，字段固定 12 个；列表 `/api/chat/todo/my`、`/sent` 每条另带 `overdue`（bool），`/sent` 另带 `readonly`（恒 true）。

## 1. 值域（写死，不许各接口自定）

| 字段 | 值域 | 说明 |
|---|---|---|
| `due` | RFC3339 带偏移，如 `2026-12-14T18:00:00+08:00`；或 `null` | 时区固定 `Asia/Shanghai`。后端存 `timestamptz`，出参一律 +08:00。`null` = 未定 |
| `status` | `pending` / `doing` / `waiting` / `closed` / `cancelled` | 后端现有状态机原值，不新造枚举 |
| `priority` | `high` / `mid` / `low` | = `todo_task.level` |
| `owner` | `{"id": login_name, "name": 姓名}` 或 `null` | 取 `todo_task_assignee` 中 `part='owner'` 那条；本期一任务一主责 |
| `overdue` | bool | `due != null && due < now && status in (pending, doing, waiting)`，现算；**不用** `overdue_flag` 列 |
| 时间戳 | RFC3339 +08:00 | `created_at` 等同 |

排序：`/todo/my` 按 `due` 升序、`null` 排最后、同 `due` 按 `created_at` 倒序；`/todo/sent` 按 `created_at` 倒序（不按 due）。两者都按 `due_at` 判逾期，不按 `reply_due_at`。

## 2. 状态与前端映射

| 后端 `status` | 前端 `TaskStatus` | 前端文案 |
|---|---|---|
| （无任务；草稿 `Draft.status=pending`） | `proposed` | 待确认 |
| `pending` | `confirmed` | 已确认 |
| `doing` | `doing` | 进行中 |
| `waiting` | `waiting` | 已回执待确认 |
| `closed` | `done` | 已完成 |
| `cancelled` | `ignored` | 已撤回 |

`priority`：`high→高`、`mid→中`、`low→低`。前端要新增 `waiting` 状态与文案。

## 3. 落库路径（每个出参字段都指到表.列）

| 出参字段 | 表.列 | 写入方 |
|---|---|---|
| `id` | `todo_task.id` | `create_task` |
| `title` | `todo_task.title` | `create_task(title=)` / confirm patch |
| `owner` | `todo_task_assignee(part='owner').login_name / name` | `create_task(owner_login=)` |
| `due` | `todo_task.due_at` | `create_task(due_at=)`；与 `due_days` 互斥，同给以 `due_at` 为准 |
| `status` | `todo_task.status` | 现有状态机 pending→doing→waiting→closed/cancelled |
| `priority` | `todo_task.level` | `create_task(level=)` / confirm patch |
| `done_way` | `todo_task.done_way` | `create_task(done_way=)` / confirm patch |
| `standard` | `todo_task.standard` | `create_task(standard=)` / confirm patch |
| `basis` | `todo_task.basis` | `create_task(basis=)`；确认后不再改 |
| `advice` | `todo_task.advice_json` | `create_task(advice_json=)`；confirm patch 必须透传 |
| `source_message_id` | `todo_task.message_id` | `create_task(message_id=)`；值是 `chat_message.id`，**不是 `seq`** |
| `conversation_id` | `todo_task.conversation_id` | `create_task(conversation_id=)` |
| `overdue` / `readonly` | 不落库 | 出参现算 |

## 4. 错误码（按接口分组）

| 码 | HTTP | 出现在 |
|---|---|---|
| `NOT_MEMBER` | 403 | 会话详情、成员列表、发消息、已读、草稿、确认、回执、溯源 |
| `NOT_OWNER` | 403 | 拉人、踢人 |
| `NOT_FOUND` | 404 | 未知会话 |
| `BAD_MEMBER` | 400 | 拉的工号不存在 |
| `BAD_NAME` | 400 | 建群名为空 |
| `BAD_FILE` | 400 | 文件消息缺 `body.url` |
| `BAD_SEQ` | 422（非整数）/ 400（负数） | 已读 `seq` 非整数由 FastAPI 参数校验直接回 422；负整数走到接口回 400 `BAD_SEQ` |
| `BAD_ADVICE` | 400 | `advice` 不是对象或四键类型不对（缺键补空数组，不报错） |
| `BAD_DUE` | 400 | confirm 的 `due` 不是 RFC3339 |
| `OWNER_CANNOT_LEAVE` | 400 | 群主退群/被踢（本期不允许，转让下一期） |
| `DRAFT_NOT_FOUND` | 404 | 确认/忽略的草稿不存在 |
| `DRAFT_CLOSED` | 409 | 已忽略的草稿再确认、已确认的草稿再忽略；已确认的草稿再确认是 200 幂等（回同一 task_id） |
| `MSG_NOT_FOUND` | 404 | 溯源消息软删 |
| `URGE_TOO_SOON` | 409 | 同任务 24h 内二次催办 |
| `TODO_FORBIDDEN` | 403 | 非主责回执 |

## 5. 会话 conversations

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| GET | `/api/chat/conversations` | — | `{"items":[Conv]}` |
| POST | `/api/chat/conversations` | `{"name","members":[login]}` | `Conv` |
| GET | `/api/chat/conversations/{id}` | — | `Conv` + `members_detail` |

示例 1/22 `GET /api/chat/conversations`
→ 200 `{"items":[{"id":1,"kind":"group","name":"预算执行推进会","creator_login":"wang","agent_session_id":null,"members":8,"unread":2,"last_seq":42,"created_at":"2026-12-09T10:00:00+08:00"}]}`

示例 2/22 `POST /api/chat/conversations`
请求 `{"name":"预算执行推进会","members":["li","zhao"]}`
→ 201 `{"id":1,"kind":"group","name":"预算执行推进会","creator_login":"wang","agent_session_id":null,"members":3,"unread":0,"last_seq":0,"created_at":"2026-12-10T09:00:00+08:00"}`

示例 3/22 `GET /api/chat/conversations/1`
→ 200 `{"id":1,...,"members":3,"members_detail":[{"login":"wang","name":"王建国","role":"owner","joined_at":"2026-12-10T09:00:00+08:00","last_read_seq":40}]}`

错误：`BAD_NAME` 400、`BAD_MEMBER` 400、`NOT_MEMBER` 403、`NOT_FOUND` 404。

## 6. 成员 members

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| GET | `/api/chat/conversations/{id}/members` | — | `{"items":[{login,name,role,joined_at,last_read_seq}]}` |
| POST | `/api/chat/conversations/{id}/members` | `{"logins":[...]}` | `{"items":[...]}` 全量 |
| DELETE | `/api/chat/conversations/{id}/members/{login}` | — | `{"ok":true}` |

示例 4/22 `GET .../members` → 200 `{"items":[{"login":"wang","name":"王建国","role":"owner","joined_at":"2026-12-10T09:00:00+08:00","last_read_seq":40}]}`

示例 5/22 `POST .../members` 请求 `{"logins":["li"]}` → 200 `{"items":[...]}`（全量，含 li；路由未声明 201）

示例 6/22 `DELETE .../members/li` → 200 `{"ok":true}`（自己退群同样 200；软删，重拉恢复）

错误：`NOT_MEMBER` 403、`NOT_OWNER` 403、`OWNER_CANNOT_LEAVE` 400、`BAD_MEMBER` 400。

## 7. 消息 messages

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| POST | `/api/chat/conversations/{id}/messages` | `{"kind":"text|file|card|system","body","card_json?","reply_to_id?"}` | `Msg` |
| GET | `/api/chat/conversations/{id}/messages?before_seq=&limit=30` | — | `{"items":[Msg],"has_more"}` |
| GET | `/api/chat/conversations/{id}/messages?after_seq=` | — | `{"items":[Msg]}` |

正文：文字消息 `body` 是字符串；文件消息 `body` 是 `{"name","url","size"}`；任务卡用 `card_json`。
`sender_name`：human 取 `chat_member.name`、bot 恒「秘书」、system 空串。

示例 7/22 `POST .../messages` 请求 `{"kind":"text","body":"下周一前把三季度预算执行分析发我，数据口径按上次那张表。"}`
→ 201 `{"id":1001,"conversation_id":1,"seq":43,"sender_login":"wang","sender_name":"王建国","sender_kind":"human","kind":"text","body":"下周一前把三季度预算执行分析发我，数据口径按上次那张表。","card_json":null,"reply_to_id":null,"created_at":"2026-12-10T09:10:00+08:00"}`

示例 8/22 `GET .../messages?before_seq=43&limit=30` → 200 `{"items":[Msg...],"has_more":true}`

示例 9/22 `GET .../messages?after_seq=40` → 200 `{"items":[{"id":1000,"conversation_id":1,"seq":41,...,"body":"收到。"}]}`

错误：`NOT_MEMBER` 403、`BAD_KIND`/`BAD_BODY` 400、`BAD_FILE` 400。

## 8. 已读 read

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| POST | `/api/chat/conversations/{id}/read` | `{"seq":42}` | `{"conversation_id":1,"login":"li","last_read_seq":42,"unread":1}` |

示例 10/22 `POST .../read` `{"seq":42}` → 200 `{"conversation_id":1,"login":"li","last_read_seq":42,"unread":1}`（回包含操作人与会话 id）
错误：`NOT_MEMBER` 403、`BAD_SEQ` 400。

## 9. 任务字段扩展（老接口，结构不变）

`/api/todo/tasks/{id}` 与 `POST /api/todo/tasks` 在原有字段上多 6 个键：`conversation_id`、`message_id`、`done_way`、`standard`、`basis`、`advice_json`；老任务为 `null`。
`/api/todo/today` 结构完全不变。`/api/todo/*` 回 `level`/`status` 原值，不改成 `Task`。

示例 11/22 `GET /api/todo/tasks/9`
→ 200 `{"id":9,"task_no":"T202612100009","status":"pending","level":"high","conversation_id":1,"message_id":1001,"done_way":"...","standard":"...","basis":"下周一前","advice_json":{"steps":[],"reasons":[],"risks":[],"missing":[]},"creator_name":"王建国","owner_name":"我",...}`

示例 12/22 `POST /api/todo/tasks`
请求 `{"title":"...","owner_login":"wang","level":"high","conversation_id":1,"message_id":1001,"done_way":"...","standard":"...","basis":"下周一前","advice_json":{"steps":["确认口径表版本"],"reasons":[],"risks":[],"missing":[]}}` → 200 同 11

示例 13/22 `GET /api/todo/today`
→ 200 `{"date":"2026-12-10","inbox":[],"tasks":[{"id":9,"task_no":"...","title":"...","status":"pending","level":"high"}]}`

错误：`TODO_FORBIDDEN` 403、`TODO_STATE` 409、`BAD_ADVICE` 400（advice 不是对象或四键类型不对）。

## 10. 识别草稿 drafts

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| GET | `/api/chat/tasks/drafts?conversation_id=&status=` | — | `{"items":[Draft]}` |

示例 14/22 `GET .../drafts?conversation_id=1&status=pending`
→ 200 `{"items":[{"id":3,"message_id":1001,"conversation_id":1,"payload":{"title":"...","owner":{"id":"wang","name":"王建国"},"due":"2026-12-14T18:00:00+08:00","standard":"...","done_way":"...","priority":"high","basis":"下周一前","advice":null},"status":"pending","task_id":null,"created_by":"wang","created_at":"..."}]}`

错误：`NOT_MEMBER` 403、`NOT_FOUND` 404。

## 11. 确认条 confirm / dismiss

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| POST | `/api/chat/tasks/{draft_id}/confirm` | `{"patch":{"title","owner":{"id"},"due","standard","done_way","priority","advice"}}` | `{"draft":Draft,"task":Task}` |
| POST | `/api/chat/tasks/{draft_id}/dismiss` | — | `{"draft":Draft}` |

`patch` 落库按「落库路径」表：`due`→`create_task(due_at=)`（RFC3339）、`owner.id`→`owner_login`、`priority`→`level`、`advice`→`advice_json`。

示例 15/22 `POST /api/chat/tasks/3/confirm`
请求 `{"patch":{"due":"2026-12-14T18:00:00+08:00","owner":{"id":"wang","name":"王建国"},"standard":"一页结论 + 附表，数字与 9 月口径表对得上","advice":{"steps":["确认口径表版本"],"reasons":["王建国发过 9 月口径表"],"risks":["口径表可能已更新"],"missing":["9 月口径表最新版"]}}}`
→ 200 `{"draft":{"id":3,"status":"confirmed","task_id":9,...},"task":{"id":9,"title":"...","owner":{"id":"wang","name":"王建国"},"due":"2026-12-14T18:00:00+08:00","status":"pending","priority":"high","done_way":"...","standard":"...","basis":"下周一前","advice":{...},"source_message_id":1001,"conversation_id":1}}`

示例 16/22 `POST /api/chat/tasks/3/dismiss` → 200 `{"draft":{"id":3,"status":"dismissed","task_id":null,...}}`

错误：`DRAFT_NOT_FOUND` 404、`DRAFT_CLOSED` 409、`NOT_MEMBER` 403、`BAD_DUE` 400、`BAD_ADVICE` 400。
连点两次 confirm 回同一 `task_id`，`todo_task` 只一行。

## 12. 待办与回执 todo / receipt

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| GET | `/api/chat/todo/my` | — | `{"items":[Task+overdue]}` 按 `due` 升序，null 最后 |
| GET | `/api/chat/todo/sent` | — | `{"items":[Task+overdue+readonly]}` |
| POST | `/api/chat/tasks/{id}/receipt` | `{"text","files?":[]}` | `{"task":Task,"message":Msg}` |
| POST | `/api/chat/tasks/{id}/urge` | `{"text?":""}` | `{"notice_id":n,"message":Msg|null}` |

示例 17/22 `GET /api/chat/todo/my` → 200 `{"items":[{"id":9,"title":"...","owner":{"id":"wang","name":"王建国"},"due":"2026-12-14T18:00:00+08:00","status":"pending","priority":"high","done_way":"...","standard":"...","basis":"下周一前","advice":null,"source_message_id":1001,"conversation_id":1,"overdue":false}]}`

示例 18/22 `GET /api/chat/todo/sent` → 200 `{"items":[{...同 Task,"overdue":false,"readonly":true}]}`

示例 19/22 `POST /api/chat/tasks/9/receipt` 请求 `{"text":"分析已发群里","files":[]}`
→ 200 `{"task":{"id":9,...,"status":"closed"},"message":{"id":1002,"conversation_id":1,"seq":44,"sender_login":"system","sender_name":"","sender_kind":"system","kind":"system","body":"「三季度预算执行分析」已回执并关闭","card_json":null,"reply_to_id":1001,"created_at":"..."}}`

示例 20/22 `POST /api/chat/tasks/9/urge` 请求 `{"text":"这条今天到期，还需要吗"}`
→ 200 `{"notice_id":7,"message":{"id":1002,"conversation_id":1,"seq":44,"sender_login":"system","sender_name":"","sender_kind":"system","kind":"system","body":"催办：「三季度预算执行分析」请尽快回执","card_json":null,"reply_to_id":null,"created_at":"..."}}`（任务不在会话里时 `message` 为 `null`）；24h 内第二次 → 409 `{"detail":{"code":"URGE_TOO_SOON","message":"同一任务 24 小时内只能催一次"}}`

聊天里直接回「好了 / 完成了 / 搞定了 / 已办」也算回执：把本会话该人主责、未结束的最近一条任务置 `closed`，并追加一条 `kind=system` 消息。
错误：`NOT_MEMBER` 403、`TODO_FORBIDDEN` 403、`URGE_TOO_SOON` 409。

## 13. 溯源 trace

| 方法 | 路径 | 入参 | 出参 |
|---|---|---|---|
| GET | `/api/chat/conversations/{id}/messages?around_message_id=&limit=20` | — | `{"items":[Msg],"hit_message_id","hit_seq"}` |

参数是 `chat_message.id`（主键），不是 `seq`；任务上 `source_message_id` 也是 `id`。

示例 21/22 `GET .../messages?around_message_id=1001&limit=20`
→ 200 `{"items":[Msg...],"hit_message_id":1001,"hit_seq":43}`

错误：消息软删 → `MSG_NOT_FOUND` 404；别群消息 → `NOT_MEMBER` 403。

## 14. WS

`WS /ws/chat?token=&after_seq=`

示例 22/22 连上后事件：
`{"type":"message","conversation_id":1,"seq":43}`
`{"type":"read","conversation_id":1,"login":"li","seq":42}`
`{"type":"task_card","conversation_id":1,"draft_id":3}`
`{"type":"task_update","conversation_id":1,"task_id":9}`
`{"type":"receipt","conversation_id":1,"task_id":9}`

无 token/过期 → 关闭码 `4401`；心跳 30s，10s 无 pong 关 `4408`。nginx 需 `Upgrade` 段（`deploy/nginx/kb.conf` 已加）。

## 15. message_id 迁移（旧数据）

T6/T7 早期版本把 `todo_task.message_id` 当 `chat_message.seq` 写；本版起存 `chat_message.id`。
历史行用 `server/scripts/migrate_todo_message_id.py` 转换（聊天库与待办库分开也能跑）：同一会话里「没有 id 等于该值、但有 seq 等于该值」的行换成消息 id；id 与 seq 恰好相等的行不动（两种语义指向同一条）。脚本幂等，跑两遍结果不变。同库部署也可用 `server/db/migrate_todo_message_id_seq_to_id.sql`。

## 16. 字段对照（前端 `web/src/workbench/model.ts`）

Task（`model.ts:36-58`）：

| 前端字段 | 后端 `Task` 字段 | 结论 |
|---|---|---|
| `id` | `id`（int） | 有；前端 `String(id)` |
| `convId` | `conversation_id` | 有；前端 `String()` |
| `msgId` | `source_message_id` | 有；是 `chat_message.id`，不是 seq；null 时前端显示空串 |
| `title` | `title` | 有 |
| `due` | `due`（RFC3339 +08:00） | 形态不同：前端要加格式化函数；null 显示「未定」 |
| `standard` | `standard` | 有 |
| `method` | `done_way` | 改名映射 |
| `priority` | `priority`（high/mid/low） | 值域不同：前端按映射表转 |
| `basis` | `basis` | 有 |
| `advice`（单串） | `advice`（对象 steps/reasons/risks/missing） | 形态不同：前端拼串，空段跳过 |
| `owner`（字符串） | `owner{id,name}` | 表单不同：前端用 owner.name |
| `ownerMe` | 不返回 | 前端推导 |
| `creator` | 不返回；详情用 `/api/todo/tasks/{id}.creator_name` | 列表不回 |
| `creatorMe` | 不返回 | 前端推导 |
| `status` | `status`（五值） | 值域不同：按状态映射表转，前端加 `waiting` |
| `source`（原话） | 不返回 | 本期不回：用 `source_message_id` 调消息接口取 body |
| （无） | `overdue`、`readonly` | 列表专属，前端直接显示 |

Msg（`model.ts:60-67`）：

| 前端字段 | 后端 `Msg` | 结论 |
|---|---|---|
| `id` | `id`（int） | 有 |
| `convId` | `conversation_id` | 有 |
| `who.id` | `sender_login` | 有 |
| `who.name` | `sender_name` | 新增字段；human 取成员名、bot「秘书」、system 空串 |
| `who.short/color/me` | 不返回 | 前端推导 |
| `text` | `body`（文字消息是字符串） | 形态不同 |
| `time` | `created_at` | 形态不同：前端格式化 |
| `taskId` | `card_json.task_id` | 任务卡消息带 |

Conv（`model.ts:24-34`）：`members` 前后端同名；`short/color/last/time` **本期不回**，前端按名称与最后消息推导。

**缺口一节**：`Conv.short/color/last/time`、`Msg.who.short/color/me`、`Task.source`（用 `source_message_id` 回查）、`Task.ownerMe/creatorMe`（前端推导）。除这些，其余字段均有落库路径与映射。
