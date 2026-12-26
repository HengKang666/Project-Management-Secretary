# -*- coding: utf-8 -*-
"""内置工具（9 只）。一只动作一件事，错误写「怎么改」，每只写清什么时候别用。"""
import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

from agents import RunContextWrapper, function_tool

from app.agent import config, memory, skills


@dataclass
class Ctx:
    user_id: int
    session_id: str
    out_dir: str
    actor: Any = None
    howto: str = ''


def _dump(obj, cap: int | None = None) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:                              # noqa: BLE001
        text = str(obj)
    cap = config.TOOL_CAP if cap is None else cap
    return text if len(text) <= cap else text[:cap] + '…（结果超长已截断，要细节就缩小范围）'


_SQL_READONLY_HEAD = re.compile(r'^\s*(select|with|show|describe|desc|explain)\b', re.I)
_SQL_WRITE_WORD = re.compile(
    r'\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|call|execute|'
    r'merge|replace|set|lock|unlock|rename|copy|load|outfile|dumpfile|'
    r'for\s+update|lock\s+in\s+share\s+mode)\b', re.I)


def _strip_sql_comments(sql: str) -> str:
    s = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.S)
    s = re.sub(r'(?m)--[^\n]*', ' ', s)
    return s.strip()


def sql_readonly_ok(sql) -> tuple[bool, str]:
    """query_data 的只读闸：只允许单条 SELECT/WITH/SHOW/DESCRIBE/EXPLAIN，不带写关键字。"""
    s = _strip_sql_comments(str(sql or ''))
    if not s:
        return False, 'EMPTY_SQL'
    head = s
    while head.startswith('('):
        head = head[1:].strip()
    if not _SQL_READONLY_HEAD.match(head):
        return False, 'ONLY_SELECT'
    if _SQL_WRITE_WORD.search(s):
        return False, 'WRITE_KEYWORD'
    if ';' in s.rstrip(';').strip():
        return False, 'MULTI_STATEMENT'
    return True, ''


def _sql_denied(code: str, sql: str) -> dict:
    return {'error': '只读查询只允许单条 SELECT/EXPLAIN/SHOW 语句（%s）' % code,
            'sql': sql, 'columns': [], 'rows': [], 'row_count': 0}


def _file_ctx(c: Ctx) -> None:
    from app.secretary import tools_file
    tools_file.set_ctx(user_id=c.user_id, out_dir=c.out_dir, howto=c.howto)


def _err(ctx, exc) -> str:
    return '工具执行失败：%s: %s。改参数或换做法再试。' % (type(exc).__name__, str(exc)[:300])


@function_tool(failure_error_function=_err)
async def read_file(ctx: RunContextWrapper[Ctx], file_id: str, offset: int = 0,
                    limit: int = 40) -> str:
    """读取会话文件的一段正文（本轮上传的、或此前产出的）。用户说「这个文件」「刚才那份」时用它。
    一次读一段，返回 next_offset；next_offset 为 null 才算读完，读完不要重复读。
    别用在：只是聊文件是什么、不需要正文的时候。"""
    c = ctx.context

    def _run():
        _file_ctx(c)
        from app.secretary import tools_file
        return tools_file.read_file(str(file_id), int(offset or 0), int(limit or 40))

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err, strict_mode=False)
async def make_file(ctx: RunContextWrapper[Ctx], kind: str, spec: dict) -> str:
    """生成并交付一份文件。kind 为 docx / xlsx / pptx；spec 按对应形状给内容：
    docx {title, sections:[[小节,正文]], sign_off:[单位,日期], tables:[{header,rows}]}；
    xlsx {sheets:[{name,title,header,rows}]}；
    pptx {title, slides:[{layout:cover|section|bullets|end,title,bullets}]}。
    版式由技能决定，你只给内容；返回 file_id 与下载地址（这两个是给你自己后续改稿用的，
    不要写进给用户的回答里）。
    别用在：用户只是问问、没要文件的时候；也别为了凑一份文件去生成。"""
    c = ctx.context

    def _run():
        _file_ctx(c)
        from app.secretary import tools_file
        return tools_file.make_file(str(kind or 'docx').lower(), spec or {}, self_check=False)

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err)
async def read_skill(ctx: RunContextWrapper[Ctx], name: str) -> str:
    """读一篇技能的正文（步骤、口径、样板、检查项）。目录里只给了名字和用途，要正文就用它。
    正文里的《书名号》是关联技能，需要就再读。
    别用在：只想知道有哪些技能（目录里已经有名字和用途）。"""
    c = ctx.context

    def _run():
        return skills.read(c.user_id, str(name or '').strip())

    out = await asyncio.to_thread(_run)
    if out.get('ok'):
        c.howto = out.get('name') or ''
    return _dump(out, cap=30000)


@function_tool(failure_error_function=_err)
async def list_skills(ctx: RunContextWrapper[Ctx]) -> str:
    """列全部技能（名字 · 什么时候用 · 产物）。目录里没列全时再调。
    别用在：目录里已经列到、名字对得上的时候。"""
    c = ctx.context
    out = await asyncio.to_thread(lambda: skills.catalog(c.user_id, 200))
    return out or '（还没有配技能）'


@function_tool(failure_error_function=_err)
async def search_kb(ctx: RunContextWrapper[Ctx], query: str, top_k: int = 6) -> str:
    """查公司知识库（制度、办法、模板、口径、示例成稿），返回三级引用：
    citations[n] 带 doc_id、chunk_id、doc_name、version_no、heading_path、snippet（≤450 字）。
    问「怎么规定的 / 有没有模板 / 这类材料怎么写」时先用它；正文引用必须写 [n] 且只能来自 citations。
    返回 hit=false 时：给通用做法，正文必须写「通用做法，无公司依据」，不许写任何文档名/章节名，
    也不许写「根据公司规定」这类没有 [n] 的依据；文档要求优先于技能做法。
    别用在：查数字（那用 query_data）；只想看技能目录（那用 list_skills）。"""
    c = ctx.context

    def _run():
        from app.services import kb_citations

        return kb_citations.search_citations(c.actor, str(query or ''),
                                             top_k=int(top_k or 6))

    return _dump(await asyncio.to_thread(_run), cap=12000)


@function_tool(failure_error_function=_err)
async def query_data(ctx: RunContextWrapper[Ctx], sql: str) -> str:
    """查业务库。只允许 SELECT，一条一句。查数前先 read_skill('查数口径') 看表名与指标算法。
    数字只能来自这个工具，查不到就写「需另行核实」。
    别用在：用户没要数字、只是想听解释的时候；也别为凑数去查。"""
    c = ctx.context

    def _run():
        from app.secretary import tools_db
        s = str(sql or '')
        ok, code = sql_readonly_ok(s)
        if not ok:
            return _sql_denied(code, s)
        return tools_db.run_sql(s)

    return _dump(await asyncio.to_thread(_run))


def _action_result(defn, out: dict) -> dict:
    aid = out.get('action_id') or (getattr(defn, 'action_id', '') or '')
    source = '接口 ' + str(aid)
    if out.get('status') == 'success':
        return {'ok': True, 'action_id': aid, 'title': getattr(defn, 'title', '') or '',
                'source': source, 'data': out.get('data'),
                'note': '回答里的每个数字都必须逐字照抄返回的原始字段值（禁换算成万、四舍五入、千分位、自算比例），'
                        '回答必须写「来源：%s」' % source}
    if out.get('status') == 'unknown':
        return {'ok': False, 'action_id': aid, 'source': source, 'error': 'ACTION_UNKNOWN',
                'message': '接口超时、结果未知，查不到；回答「查不到」，不要估算任何数字',
                'reconcile': out.get('reconcile')}
    return {'ok': False, 'action_id': aid, 'source': source, 'error': 'ACTION_FAILED',
            'message': '接口返回失败：%s；回答「查不到」，不要估算任何数字'
                       % (out.get('error') or ''),
            'http_status': out.get('http_status')}


def _action_failure(aid: str, exc) -> dict:
    source = '接口 ' + str(aid or '')
    out = {'ok': False, 'action_id': aid, 'source': source,
           'error': exc.code, 'message': exc.message}
    if exc.code == 'ACTION_FORBIDDEN':
        out['note'] = '本人没有这个动作的权限：回答里说明「无权限」，不要改用 SQL 或其他账号/方式绕过'
    elif exc.code == 'SUIZHOU_LOGIN_REQUIRED':
        out['note'] = '随州登录态失效：让用户重新登录，别换方式查'
    elif exc.code == 'ACTION_UNAVAILABLE':
        out['message'] = '业务接口不可用，查不到：%s' % exc.message
        out['note'] = '回答「查不到」，不要估算任何数字'
    elif exc.code == 'ACTION_NOT_FOUND':
        out['note'] = '没有这个动作；动作覆盖不到的业务数字才用 query_data'
    elif exc.code == 'CONFIRM_REQUIRED':
        out['note'] = ('这是需要人确认的写操作：用 action_draft_create 出草稿 + 预览，'
                       '让用户在界面上点确认；不要直接执行，也不要换方式绕过')
    return out


@function_tool(failure_error_function=_err, strict_mode=False)
async def call_action(ctx: RunContextWrapper[Ctx], action_id: str, params: dict = {}) -> str:
    """查业务数字的第一选择：调用已注册的只读业务动作（白名单，数据来自业务系统真实接口）。
    【业务动作】段列出了当前账号可用的 action_id 和参数；参数按声明的类型填（整数传数字）。
    返回 ok=true 时 data 里的数字只能原样引用（不四舍五入、不估算），回答末尾必须写「来源：接口 <action_id>」。
    返回 ok=false 时：ACTION_FORBIDDEN → 回答说明「无权限」，不要改用 SQL 或其他方式绕过；
    接口不可用/超时（ACTION_UNAVAILABLE / ACTION_UNKNOWN）→ 回答「查不到」，不出任何估算数字。
    别用在：问制度/模板（用 search_kb）；动作覆盖不到的业务数字才用 query_data。"""
    c = ctx.context

    def _run():
        from app.actions import executor, registry
        from app.core.database import SessionLocal

        aid = str(action_id or '').strip()
        defn = registry.get(aid)
        db = SessionLocal()
        try:
            out = executor.execute(db, c.actor, aid, params=dict(params or {}))
        except executor.ActionError as exc:
            return _action_failure(aid, exc)
        finally:
            db.close()
        return _action_result(defn, out)

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err, strict_mode=False)
async def action_draft_create(ctx: RunContextWrapper[Ctx], action_id: str, params: dict = {},
                              task_id: int = 0) -> str:
    """写操作先出「草稿 + 预览」等用户确认（支持 budget.adjustment.submit 预算调剂、workorder.update 改工单状态）。
    预算调剂 params：countyCompanyId、year、reason、items=[{powerStationId, delta（金额字符串，负数=调出，正数=调入）}]；
    改工单状态 params：id（工单 ID）、workStatus（3=待施工 6=施工中 7=待验收 10=验收完成）；
    requestId 可不填由系统生成；供电所 ID 可先 call_action('budget.adjustment.context', {...}) 查。
    返回 draft_id 与 card（预算：县公司/年度/调出/调入/影响金额；工单：操作前后状态；两者都含「不可撤销」）；
    把 card 内容复述给用户，让用户在界面上点确认（POST /api/actions/drafts/{id}/confirm）。你不能自己确认，也不要直接调写动作。
    别用在：只读查询（那用 call_action）。"""
    c = ctx.context

    def _run():
        from app.actions import drafts, executor
        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            out = drafts.create_from_request(
                db, c.actor, str(action_id or ''), dict(params or {}),
                task_id=int(task_id or 0) or None)
        except executor.ActionError as exc:
            return _action_failure(str(action_id or ''), exc)
        finally:
            db.close()
        return {
            'ok': True, 'draft_id': out.get('draft_id'), 'created': out.get('created'),
            'action_id': out.get('action_id'), 'status': out.get('status'),
            'expires_at': out.get('expires_at'), 'card': out.get('card'),
            'preview': out.get('preview'),
            'note': '把 card 内容给用户看；只有用户点确认才会提交（POST /api/actions/drafts/{id}/confirm），'
                    '你不要调 submit',
        }

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err)
async def db_schema(ctx: RunContextWrapper[Ctx], table: str = '', keyword: str = '',
                    list_tables: bool = False) -> str:
    """看业务库结构：给 table 看字段；给 keyword 按词找字段；list_tables=true 列出可用表。
    别用在：已经知道表名和字段的时候；也别反复列全表，一张表清单看一次就够。"""
    c = ctx.context

    def _run():
        from app.secretary import tools_db
        if list_tables:
            out = tools_db.list_tables(str(keyword or ''))
            if isinstance(out, dict) and isinstance(out.get('rows'), list) and len(out['rows']) > 40:
                out = dict(out, rows=out['rows'][:40], note='只列前 40 张；要具体的表用 table 看字段')
            return out
        if keyword:
            return tools_db.find_column(str(keyword))
        if table:
            return tools_db.describe_table(str(table))
        return {'error': '要么给 table，要么给 keyword，要么 list_tables=true'}

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err)
async def remember(ctx: RunContextWrapper[Ctx], kind: str, text: str) -> str:
    """记住一条跨会话信息。kind 三选一：preference（文风/口径偏好）、fact（单位名、人名等事实）、
    artifact（产出过的文件）。只记以后还用得上的，别记过程。
    别用在：这轮的过程细节、一次性的中间结果。"""
    c = ctx.context
    return _dump(await asyncio.to_thread(memory.remember, c.user_id, kind, text,
                                         source='tool'))


@function_tool(failure_error_function=_err)
async def recall(ctx: RunContextWrapper[Ctx], query: str = '', top_k: int = 5) -> str:
    """按关键词找回跨会话记忆（偏好/事实/产出过的文件）。用户说「上次那个」时用它。
    别用在：这轮对话里刚说过的内容（上下文里就有）。"""
    c = ctx.context
    return _dump(await asyncio.to_thread(memory.recall, c.user_id, query, int(top_k or 5)))


@function_tool(failure_error_function=_err)
async def forget_memory(ctx: RunContextWrapper[Ctx], memory_id: int) -> str:
    """忘掉一条跨会话记忆（**写操作**，只能删本人的）。用户说「忘掉周报时间」「别记这个」时，
    先用 recall 找到那条的 id，复述要忘掉的内容，得到明确同意再调。
    别用在：没确认是哪一条的时候；也别用它清空全部（那在记忆页上一键清）。"""
    c = ctx.context

    def _run():
        from app.chat import memory_store

        deleted = memory_store.forget_for_user(int(c.user_id or 0), int(memory_id))
        return {'ok': deleted, 'deleted': 1 if deleted else 0,
                'message': '已忘掉' if deleted else '没有这条记忆，或者不是你自己的'}

    return _dump(await asyncio.to_thread(_run))


# ── 待办（今日待办与任务，2026-12-08）─────────────────────────────────

def _todo_me(c: Ctx) -> dict:
    from app.services import identity as scope
    return scope.of(c.actor)


def _guard(fn):
    """TodoError 不抛给模型看栈，回一句带 code 的人话，让模型改做法。"""
    from app.chat.task_store import TodoError
    try:
        return fn()
    except TodoError as exc:
        return {'ok': False, 'code': exc.code, 'message': exc.message}


@function_tool(failure_error_function=_err)
async def todo_list(ctx: RunContextWrapper[Ctx], kind: str = 'both', status: str = '',
                    limit: int = 20) -> str:
    """列我的今日待办：kind 是 alert（预警）/ task（任务）/ both。用户问「我有哪些待办」时用它。
    别用在：已经知道是哪一条（那就 todo_get）。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        return todo_tools.todo_list(_todo_me(c), kind, status, int(limit or 20))

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


@function_tool(failure_error_function=_err)
async def todo_get(ctx: RunContextWrapper[Ctx], kind: str, ref_id: int) -> str:
    """取一条待办的详情：预警带 payload（字段形状随发送工作流，先看有哪些键），任务带要求、时限、参与人。
    收到待办消息（【待办上下文】）时**第一件事就是调它**，先讲事实与依据再给建议。
    别用在：还不知道 id 的时候（先 todo_list）。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        return todo_tools.todo_get(_todo_me(c), kind, int(ref_id))

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


@function_tool(failure_error_function=_err)
async def todo_people(ctx: RunContextWrapper[Ctx], unit_name: str = '', role_code: str = '',
                      keyword: str = '') -> str:
    """找派任务的候选人（单位 + 岗位），并标出与我的层级关系：can_owner / can_collab / can_cc。
    role_code 例：sz 所长、xgscwb 县财务、cto 县运检、yxb 县营销、sgscwb 市财务。
    别用在：没有具体人选需求、只是聊流程的时候。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        return todo_tools.todo_people(_todo_me(c), unit_name, role_code, keyword)

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


@function_tool(failure_error_function=_err)
async def todo_task_draft(ctx: RunContextWrapper[Ctx], title: str, owner_login: str,
                          inbox_id: int = 0, requirement: str = '', level: str = 'mid',
                          reply_hours: int = 0, due_days: int = 0, collab: str = '',
                          auto_close: bool = False) -> str:
    """拟一份任务草稿：**不落库**，返回 draft_id 与校验结果。层级不合法会写在 problems 里。
    collab 传逗号分隔的登录名。level 是 high / mid / low（回执时限 24 小时 / 3 天 / 7 天）。
    auto_close=true 表示来源预警解决后自动闭环。
    别用在：还没跟用户说清要做成什么的时候。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        cols = [x.strip() for x in (collab or '').split(',') if x.strip()]
        return todo_tools.todo_task_draft(
            _todo_me(c), title=title, owner_login=owner_login, inbox_id=int(inbox_id or 0),
            requirement=requirement, level=level,
            reply_hours=int(reply_hours or 0) or None,
            due_days=int(due_days or 0) or None, collab=cols, auto_close=auto_close)

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


@function_tool(failure_error_function=_err)
async def todo_task_create(ctx: RunContextWrapper[Ctx], draft_id: str) -> str:
    """按草稿真写库，返回任务号。**写操作**：调用前必须在对话里复述将要做的事并得到明确同意。
    别用在：用户只是说「可以」「嗯」这种没明确指向本次下发的回应时。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        return todo_tools.todo_task_create(_todo_me(c), draft_id)

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


@function_tool(failure_error_function=_err)
async def todo_act(ctx: RunContextWrapper[Ctx], kind: str, ref_id: int, action: str,
                   text: str = '') -> str:
    """对一条待办执行动作：任务 accept 接单 / decline 拒接 / receipt 交回执 / confirm 确认闭环 /
    cancel 撤回 / reassign 改派；预警 resolve 已解决 / ignore 忽略 / reopen 重开。
    **写操作**：先复述将要做的事，得到明确同意再调。
    别用在：状态不对或越权时硬调（工具会回 409/403，照它说的改）。"""
    c = ctx.context

    def _run():
        from app.chat import task_tools as todo_tools
        return todo_tools.todo_act(_todo_me(c), kind, int(ref_id), action, text)

    return _dump(await asyncio.to_thread(lambda: _guard(_run)))


# ── 任务问答（只读 chat_task，T5 / W83）──────────────────────────────

@function_tool(failure_error_function=_err)
async def my_tasks(ctx: RunContextWrapper[Ctx], status: str = '', limit: int = 100) -> str:
    """问我自己的任务：状态、截止、是否逾期。status 省略 = 未完成（pending+doing）；
    也可填 doing / pending / closed / done / cancelled / all。
    别用在：问「我发出去了哪些」（那是 todo_list 之外的发出列表）；也别用它查别人的任务。"""
    c = ctx.context

    def _run():
        from app.chat import task_qa

        return task_qa.my_tasks(_todo_me(c).get('login') or '', status, int(limit or 100))

    return _dump(await asyncio.to_thread(_run))


@function_tool(failure_error_function=_err)
async def task_digest(ctx: RunContextWrapper[Ctx], period: str = 'month') -> str:
    """按周/月统计我自己的任务：完成几条、进行中几条、逾期几条，各自带标题。
    用户问「这个月我完成了哪些」「本周做了什么」时用它。period 是 week / month。
    别用在：问单条任务详情（那用 todo_get）；也别把这里的条数换成自己编的数字。"""
    c = ctx.context

    def _run():
        from app.chat import task_qa

        return task_qa.task_digest(_todo_me(c).get('login') or '', period)

    return _dump(await asyncio.to_thread(_run))


TOOLS = [read_file, make_file, read_skill, list_skills, search_kb, query_data,
         call_action, action_draft_create, db_schema, remember, recall, forget_memory,
         todo_list, todo_get, todo_people, todo_task_draft, todo_task_create, todo_act,
         my_tasks, task_digest]
