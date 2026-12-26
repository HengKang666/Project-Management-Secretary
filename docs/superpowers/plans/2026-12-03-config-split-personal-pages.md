# 配置分线与个人页 实施计划

> **For agentic workers:** 按任务顺序执行，每个任务结尾跑一次给出的验证命令。步骤用 `- [ ]` 跟踪。需求来源：`docs/specs/2026-12-03-配置分线与个人页.md`。

**Goal:** 公司级配置只对 admin 开放、普通员工只改自己那份；侧栏按角色分三组，管理组五个入口，我的组三个入口。

**Architecture:** 权限码仍用 `app/core/rbac_config.py` 的常量矩阵，新增四个码；后端每个写接口挂 `require_permission`，前端按 `roles.includes('admin')` 过滤菜单并加 `RequireAdmin` 路由守卫。个人数据沿用三处现成表：`t_user_pref`（扩两个键）、`knowledge_base/document`（`created_by=本人`）、`kb.spec.owner_id`。管理组五页复用现有页��：思考过的取舍是「不重写设置页，只换入口和闸口」。

**Tech Stack:** FastAPI + psycopg/SQLAlchemy、React 18 + antd 5 + react-router 6、vite。

## Global Constraints

- 不引入 alembic；DDL 只走 `server/app/db_init.py` 或各模块 `ensure()`。
- 问数线（`POST /api/ask/data`、`/api/ask/progress`）与检索逻辑一行不改。
- 后端必须在 `server/` 下起，改完代码要重启进程才生效。
- 前端只有一条产物路径：`cd web; npm run build` → `web/dist`，后端直接托管。
- 权限码判断一律用具体码，不用 `"*"` 通配。
- 页面文案：标题行只有「标题 + 右侧主操作」，不写用途说明段。

---

### Task 1: 权限码扩展 + 角色矩阵

**Files:**
- Modify: `server/app/core/rbac_config.py`
- Test: `server/tests/test_role_visibility.py`

**Interfaces:**
- Produces: `ALL_PERMISSIONS` 新增 `prompt:manage`、`agent:config`、`conn:config`、`catalog:manage`；`permissions_for(role) -> set[str]`；`is_admin_role(role) -> bool`。

- [ ] 在 `ALL_PERMISSIONS` 末尾加一组：

```python
    # 管理面（2026-12-03 配置分线）
    "prompt:manage": "改问数口径、作答规则、纠错词典、元数据说明",
    "agent:config": "改智能体身份、默认回答风格、工具开关、技能范围",
    "conn:config": "改数据库连接与模型通道",
    "catalog:manage": "改数据表说明、文档目录与元数据",
```

- [ ] `admin` 仍取 `set(ALL_PERMISSIONS)`；`user` 保持原 9 个，不新增任何管理码。
- [ ] 写测试 `server/tests/test_role_visibility.py`（沿用 `test_site_login.py` 的 `check()` 风格，不连库）：

```python
from fastapi import HTTPException
from app.core.deps import CurrentActor, require_permission
from app.core.rbac_config import ALL_PERMISSIONS, permissions_for

ADMIN_CODES = ("prompt:manage", "agent:config", "conn:config", "catalog:manage")
user = CurrentActor(type="user", user_id=2, role_codes=["user"], permissions=permissions_for("user"))
admin = CurrentActor(type="user", user_id=1, role_codes=["admin"], permissions=permissions_for("admin"))

# 1 普通用户一个管理码都没有；admin 全有
# 2 require_permission("conn:config")(user) 抛 403
# 3 require_permission("conn:config")(admin) 返回 admin 本体
```

- [ ] 验证：`cd server; py -X utf8 tests\test_role_visibility.py` → 末行失败数为 0。

### Task 2: 给写接口挂闸

**Files:**
- Modify: `server/app/api/v1/runtime.py`（GET/PUT 都挂 `conn:config`）
- Modify: `server/app/api/v1/prompts.py`（本文件所有 `@router.put|post|delete` 加 `dependencies=[Depends(require_permission("prompt:manage"))]`）
- Modify: `server/app/api/v1/caliber.py`（写接口挂 `prompt:manage`）
- Modify: `server/app/api/v1/catalog.py`、`server/app/api/v1/schema_map.py`（写接口挂 `catalog:manage`）
- Modify: `server/app/api/v1/inject.py`（`POST /text` 全局分支、`POST /budget` 挂 `agent:config`；`scope=user` 分支不挂）
- Modify: `server/app/agent/api.py`（`GET/PUT /agent/config` 挂 `agent:config`）
- Modify: `server/app/api/v1/specs.py`（`create` 里 `owner_scope` 非 admin 时强制 `own`）

- [ ] 每个文件顶部确保已 import `require_permission`。
- [ ] `inject.py` 的 `save_text` 不能整条挂依赖（`scope=user` 要留给本人），在里面判：

```python
    if str(body.get("scope") or "") == "user":
        ...
    else:
        if not actor.is_admin:
            raise HTTPException(status_code=403, detail={"code": "NO_PERMISSION", "message": "只有管理员能改全局注入文本"})
```

- [ ] `specs.py` `create`：`owner_scope="global" if (body.get("owner_scope") == "global" and actor.is_admin) else "own"`。
- [ ] 验证：`py -X utf8 tests\test_role_visibility.py` 追加 HTTP 层检查（`TestClient` 打 `/api/v1/runtime/config` 未带 token → 401）。

### Task 3: 个人偏好扩两个键

**Files:**
- Modify: `server/app/secretary/prefs.py`
- Test: `server/tests/test_personal_prefs.py`

**Interfaces:**
- Produces: `WHITELIST` 增 `answer_style`（≤2000 字）、`persona`（≤800 字）；`resolve_style(global_text: str, prefs: dict) -> str`。

- [ ] `WHITELIST` 加两键，并把「长度 60」改成按键取上限：

```python
WHITELIST = {
    ...,
    "answer_style": ("str", "我自己的回答风格（≤2000 字，优先于全站默认）"),
    "persona": ("str", "我自己的身份追加（≤800 字，只对我生效）"),
}
_LIMITS = {"answer_style": 2000, "persona": 800}
# 校验处：lim = _LIMITS.get(k, 60)
```

- [ ] 加纯函数：

```python
def resolve_style(global_text: str, prefs: dict | None) -> str:
    """个人风格优先；没配就用全站默认。"""
    mine = str(((prefs or {}).get("answer_style") or "")).strip()
    return mine or str(global_text or "").strip()
```

- [ ] 测试：`normalize({"answer_style": "先说结论"*300})` 不报错；`normalize({"answer_style": "x"*2001})` 报 PrefError；`normalize({"persona": "x"*801})` 报；`resolve_style("默认", {"answer_style": "我的"}) == "我的"`；`resolve_style("默认", {}) == "默认"`。
- [ ] 验证：`py -X utf8 tests\test_personal_prefs.py` 失败数 0。

### Task 4: 智能体按用户读风格与身份

**Files:**
- Modify: `server/app/agent/runtime.py`

- [ ] `style_text(user_id: int | None = None)`：先 `prefs.get(user_id)` 取 `answer_style`，没有再回 `prompt_text.get('agent_style')`。
- [ ] `identity(user_id: int | None = None)`：`prefs.get(user_id)` 有 `persona` 就追加在全局身份之后（追加，不覆盖）。
- [ ] `instructions(ctx)` 调用处传 `ctx.user_id`。
- [ ] 验证：`py -X utf8 tests\test_personal_prefs.py` 加一条——`runtime.style_text` 在无库时返回全站默认（不抛）。

### Task 5: 个人资料库「规则类」接口

**Files:**
- Modify: `server/app/secretary/personal_kb.py`（加 `set_doc_type(user_id, doc_id, doc_type)`）
- Modify: `server/app/api/v1/agent.py`（加 `PATCH /me/personal-kb/{doc_id}/type`）

- [ ] `set_doc_type`：只允许 `rule` / `doc`；`UPDATE knowledge_base k JOIN` 语义用子查询确认目标文档属于本人库，否则 `PersonalKbError('不是你的文件')`。
- [ ] 路由返回 `{"doc_id": ..., "doc_type": ...}`。
- [ ] 验证：起临时实例（8299）用真 token 打一次，写库前后 `select doc_type` 对得上；验完立刻关掉临时实例。

### Task 6: 前端菜单、路由与守卫

**Files:**
- Modify: `web/src/layouts/MainLayout.tsx`
- Modify: `web/src/App.tsx`
- Create: `web/src/components/ui/RequireAdmin.tsx`

- [ ] `NAV` 改三组：

```tsx
const GROUPS = [
  { key: 'biz', title: '', items: [
    { key: '/home', label: '概览' }, { key: '/chat', label: '智能体' },
    { key: '/screen', label: '大屏问数' }, { key: '/skills', label: '技能' },
    { key: '/kb', label: '知识库' }, { key: '/alerts', label: '工作流' } ] },
  { key: 'me', title: '我的', items: [
    { key: '/me/prefs', label: '我的偏好' }, { key: '/me/skills', label: '我的技能' },
    { key: '/me/kb', label: '我的资料库' } ] },
  { key: 'admin', title: '管理', admin: true, items: [
    { key: '/admin/ask', label: '问数配置' }, { key: '/admin/agent', label: '智能体配置' },
    { key: '/admin/db', label: '数据库连接' }, { key: '/admin/users', label: '账号与权限' },
    { key: '/admin/system', label: '系统配置' } ] },
]
```

- [ ] `isAdmin = roles.includes('admin')`；`admin` 组在非 admin 时不渲染（antd `Menu` 的 `items` 里给组加 `type: 'group'`）。
- [ ] `RequireAdmin`：非 admin → `<Navigate to="/home" replace />`。
- [ ] 路由表：`/admin/ask`→`Prompts`、`/admin/agent`→`Agent`、`/admin/db`→`SiteConfig`、`/admin/users`→`Users`、`/admin/system`→`Settings`、`/me/*`→新页；旧地址 `/prompts` `/site` `/settings` `/agent` 重定向到对应 admin 路径（不是 admin 就落 `/home`）。

### Task 7: 我的组三个页面 + 账号页

**Files:**
- Create: `web/src/pages/MyPrefs.tsx`、`web/src/pages/MyKb.tsx`、`web/src/pages/Users.tsx`
- Modify: `web/src/pages/Skills.tsx`（加 `mine?: boolean`，为真时只留 `owner === '本人'`）
- Modify: `web/src/api/index.ts`（`meApi.prefs/prefsSave/personalKb/setDocType`，`usersApi.list/roles/permissions`）

- [ ] `MyPrefs`：两个文本框（我的回答风格、我的身份追加）+ 公文格式七项（字体、字号、行距、金额单位、日期格式、落款），读 `GET api/me/prefs`（返回 `whitelist` 说明），存 `POST api/me/prefs`（整体替换 `{prefs: {...}}`）。
- [ ] `MyKb`：`GET api/me/personal-kb` 列表 + 上传（`docApi.uploadAndWait(kb_id, file, false, [])`）+ 每行「设为规则/设为资料」+ 删除。
- [ ] `Users`：`GET api/v1/users`（列：账号、姓名、部门、角色、管理员标记、是否已登录过）+ 上半部分 `GET api/v1/permissions` 字典表（只读）。
- [ ] `Skills` 传 `mine` 时列表标题「我的技能」，只显示本人技能。
- [ ] 验证：`cd web; npx tsc -b --noEmit` 无报错。

### Task 8: 构建与整体验证

- [ ] `cd web; npm run build` → 结尾 `built in`，`web/dist/index.html` 存在。
- [ ] `cd server; py -X utf8 tests\selfcheck.py` → 末行 `结果：47/47 通过`。
- [ ] `py -X utf8 tests\test_role_visibility.py`、`py -X utf8 tests\test_personal_prefs.py` → 失败 0。
- [ ] 起临时实例 8299，用 `app.core.security.create_access_token` 造 user/admin 两个 token，打 `GET /api/v1/runtime/config`：user → 403，admin → 200；验完关实例。
- [ ] 结论写回 spec 文件的验收节（条目 → 实际结果）。
