# -*- coding: utf-8 -*-
"""运行时：一个循环 + 内置工具 + 技能目录 + 会话 + SSE 事件。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date

from agents import (Agent, OpenAIChatCompletionsModel, Runner, set_tracing_disabled)
from openai import AsyncOpenAI

from app.agent import config, db, memory, session as sess, skills, trace
from app.agent.tools import Ctx, TOOLS

set_tracing_disabled(True)

logger = logging.getLogger(__name__)

STOP: dict[str, bool] = {}
_CLIENTS: dict[str, AsyncOpenAI] = {}


def _client(base: str, key: str) -> AsyncOpenAI:
    c = _CLIENTS.get(base + '|' + key[-8:])
    if c is None:
        c = AsyncOpenAI(base_url=base, api_key=key, timeout=180.0)
        _CLIENTS[base + '|' + key[-8:]] = c
    return c


def _model():
    base, key, name = config.llm()
    return OpenAIChatCompletionsModel(model=name, openai_client=_client(base, key))


# 兜底身份：与现场无关的一句（真正的身份在库里的 cfg.prompt_text，key=identity）。
DEFAULT_IDENTITY = (
    '你是当前这个人的私人秘书，不是通用助手。别把自己说成通用助手。'
    '帮他记事、盯任务、推该做的事；要跟别人说的话先打草稿。说话像同事，短句、口语、先说结论。'
)

# 三段标记：单测与以后维护都靠它断言（T2）。
SECTION_IDENTITY = '【身份】'
SECTION_CAPABILITY = '【能力】'
SECTION_BOUNDARY = '【边界】'
SECTION_MEMORY = '【记忆】'
SECTION_TASK_QA = '【任务问答】'
SECTION_KB = '【知识库】'
SECTION_ACTIONS = '【业务动作】'

RULES = [
    '要读文件、查数、查制度、出文件，就用工具做；不需要工具就直接回答。',
    '数字只能来自工具结果（call_action 或 query_data）；查不到就写「查不到」或「需另行核实」，不估算。',
    '查业务数字优先用 call_action（【业务动作】段列出的只读动作）；动作覆盖不到才用 query_data。'
    '回答必须标来源：接口 <action_id>（如 来源：接口 budget.dashboard.read）或 SQL；'
    '回答里的每个数字（含金额、万元、百分比）都必须与工具返回的某个字段值逐字一致：'
    '金额照抄原始字段（如 budgetAmount "27500000.00" 写成 27500000.00 元），要写万元或比例就照抄返回里的 '
    '*Wan / executionRate 字段原值；禁止自己换算、四舍五入、加千分位或算比例；'
    '接口不可用就回「查不到」；无权限就说明无权限，不要换别的账号或方式绕。',
    '写操作（L1/L2，如预算调剂 submit、工单改状态 workorder.update）不能直接 call_action：'
    '先用 action_draft_create 出草稿 + 预览，把确认卡（含「提交后不可撤销」）复述给用户，'
    '让用户在界面上点确认；你不能自己确认，也不能在用户确认前调用任何写动作。',
    '出文件前先看技能目录：有对应技能就 read_skill 读完整篇再照做；没有就按自己的能力做。',
    '技能里写了检查项的，交付前自己逐条核对并在回答里说明；不要调自检工具。',
    '用户说「这个文件」「刚才那份」「再改一版」时，用 read_file 按 file_id 读回来再改，别重写无关部分。',
    '用户要改动（换地点、加一句、换格式）时，改完必须交出新的文件；只回一句「已改」不交文件，等于没改完。',
    '查数：先读《查数口径》，口径里有的表直接用；表清单最多看一次，别反复列全表。',
    '同一种查询失败或返回空两次，就换做法；换不了就在回答里写「需另行核实」，别硬凑。',
    '要查多个数时，把互不依赖的查询一次发出来（同一条消息里多个 query_data），别一条一条排队。',
    '没有数字要求时，不要为了凑数去查库。',
    '用户明确要文件（说了 word / excel / ppt，或说「出一份」「做个表」）时，先把文件做出来；'
    '缺的信息用【待确认】标在正文里，在回答末尾列出来让他补，不要只反问不动手。',
    '缺关键信息又猜不出来时，问一句再动手；能从上下文推出来的不要问。',
    '回答里不要出现 file_id、下载地址、/api/ 路径；文件由界面以附件卡片交付，你只说文件名和要点。',
]


# T4 记忆纪律（T3 接进 instructions）。
MEMORY_RULES = '\n'.join([
    '用户问「你记得我什么」：先 recall 或按类型把记忆列出来，不要编。',
    '说「忘掉 X」：先 recall 找到那条的 id，复述要删的内容，得到明确同意再调 forget_memory。',
    '说「全部忘掉」：先确认是全部，再告诉他去记忆页一键清（POST /api/chat/memory/forget-all），不要自己顺手清。',
])

# T12 知识库衔接纪律（search_kb 返回三级引用）。
KB_RULES = '\n'.join([
    '给建议、起草材料、答「这类任务怎么做 / 有什么规定 / 有没有模板」时，先调 search_kb 查公司知识库；'
    '做法类问题再 read_skill 看技能。',
    '引用必须带 [n]：正文里的每个 [n] 都要对应 search_kb 返回 citations 里同 n 的条目；'
    '不许写 citations 之外的文档名、文号、章节名；只有与问题直接相关的才引用，'
    '都不相关就按未命中处理。',
    '文档优先：文档里写了公司口径/规范就按文档说并标 [n]；技能库只给「怎么做」；'
    '两者矛盾时先说文档要求（带 [n]），再说技能做法，并明确哪句来自文档。',
    'search_kb 返回 hit=false 时：回答第一句必须原样写「通用做法，无公司依据」；'
    '不得出现「根据公司规定 / 按照制度」这类没有 [n] 的依据；'
    '正文一律不要用《》书名号写任何文件名、表名、证件名、章节名，通用做法要用普通说法。',
    '一次最多引用 6 条，按相关度截断；不要为凑引用反复查；回答末尾只列实际用到的引用。',
])

# 每轮注入的硬预算（估算：1 token ≈ 2 字符）；超了截断，不报错。
INJECT_TOKEN_BUDGET = 1200


def _est_tokens(text: str) -> int:
    return max(1, len(text or '') // 2)


def _clip_tokens(lines: list[str], budget: int = INJECT_TOKEN_BUDGET) -> tuple[list[str], int]:
    out: list[str] = []
    used = 0
    for ln in lines:
        cost = _est_tokens(ln)
        if used + cost > budget:
            out.append('…（记忆注入超预算，已截断）')
            break
        out.append(ln)
        used += cost
    return out, used


def _field(obj, name: str) -> str:
    """SDK 的事件对象有的是模型、有的是 dict（工具输出就是 TypedDict），两种都取得到。"""
    v = getattr(obj, name, None)
    if v is None and isinstance(obj, dict):
        v = obj.get(name)
    return str(v or '')


def identity(user_id: int | None = None) -> str:
    """身份只有一处：提示词页的「身份」。读不到才用代码兜底。占位符要替换掉再给模型。

    2026-12-03：个人在「我的偏好」里填的身份补充**追加**在全局之后，只对本人生效。
    """
    try:
        from app.secretary import prefs, prompt_text, prompts_data, project
        t = (prompt_text.get('identity', prompts_data.IDENTITY_FALLBACK) or '').strip()
        base = project.fill(t) if t else DEFAULT_IDENTITY
        return prefs.resolve_persona(base, prefs.get(int(user_id)) if user_id else {})
    except Exception:                              # noqa: BLE001
        return DEFAULT_IDENTITY


def style_text(user_id: int | None = None) -> str:
    """回答风格是页面上的一段话；没配就不加这一节，走中性。

    2026-12-03：个人那份（我的偏好里的``answer_style``）优先于全站默认。
    """
    try:
        from app.secretary import prefs, prompt_text
        base = prompt_text.get('agent_style', '') or ''
        return prefs.resolve_style(base, prefs.get(int(user_id)) if user_id else {})
    except Exception:                              # noqa: BLE001
        return ''


def boundary(user_id: int | None = None) -> str:
    """边界是单独一段（页面 key=boundary 可改）；读不到用代码兜底。"""
    try:
        from app.secretary import project, prompt_text, prompts_data
        t = (prompt_text.get('boundary', prompts_data.BOUNDARY_FALLBACK) or '').strip()
        return project.fill(t) if t else prompts_data.BOUNDARY_FALLBACK
    except Exception:                              # noqa: BLE001
        from app.secretary import prompts_data
        return prompts_data.BOUNDARY_FALLBACK


def _strip_tool(chunk: str, inside: bool) -> tuple[str, bool]:
    """模型在没有工具可用时会把调用语法当正文吐出来，这里把它整段丢掉。"""
    out = ''
    while chunk:
        if inside:
            i = chunk.find('</tool_use>')
            if i < 0:
                return out, True
            chunk = chunk[i + len('</tool_use>'):]
            inside = False
            continue
        i = chunk.find('<tool_use>')
        if i < 0:
            return out + chunk, False
        out += chunk[:i]
        chunk = chunk[i + len('<tool_use>'):]
        inside = True
    return out, inside


def disabled_tools() -> set[str]:
    """页面上关掉的工具名。"""
    try:
        from app.secretary import prompt_text
        raw = (prompt_text.get('agent_tools', '') or '').strip()
        if raw:
            v = json.loads(raw)
            if isinstance(v, list):
                return {str(x) for x in v}
    except Exception:                              # noqa: BLE001
        pass
    return set()


def active_tools() -> list:
    off = disabled_tools()
    return [t for t in TOOLS if getattr(t, 'name', '') not in off]


def skills_scope() -> tuple[str, list[str]]:
    """技能范围：all（默认）/ off / selected（只给名单里的）。"""
    try:
        from app.secretary import prompt_text
        raw = (prompt_text.get('agent_skills', '') or '').strip()
        if raw:
            v = json.loads(raw)
            mode = str(v.get('mode') or 'all')
            if mode in ('off', 'selected'):
                return mode, [str(x) for x in (v.get('names') or [])]
    except Exception:                              # noqa: BLE001
        pass
    return 'all', []


def catalog_text(user_id: int) -> str:
    mode, names = skills_scope()
    if mode == 'off':
        return ''
    text = skills.catalog(user_id, config.CATALOG_MAX) or ''
    if mode == 'selected' and names:
        keep = [ln for ln in text.split('\n')
                if any(ln.lstrip('- ').strip().startswith(n) for n in names)]
        return '\n'.join(keep)
    return text


def actions_text(actor) -> str:
    """【业务动作】段：从注册表生成当前账号可用的只读/写动作清单（加动作只改注册表，不改提示词）。"""
    try:
        from app.actions import registry

        perms = getattr(actor, 'permissions', None) or set()
        lines = []
        for d in registry.all_defs():
            if d.permission and d.permission not in perms:
                continue
            # ACT-01：有 tool_def 登记时再按 登记状态/功能码/工具策略 过滤（模型侧看不到不可用工具）
            try:
                from app.office import policy as office_policy
                from app.office import tools as office_tools

                row = office_tools.tool_row(d.action_id)
                if row is not None:
                    if row.get('status') != 'active' or not int(row.get('enabled') or 0):
                        continue
                    fn = getattr(d, 'function_code', '') or row.get('function_code') or ''
                    if fn and not office_policy.function_allowed(actor, fn):
                        continue
                    pol = office_tools.policy_for(actor, d)
                    if pol is not None and not pol.get('allow'):
                        continue
            except Exception:                      # noqa: BLE001 - 登记表不可用按老权限码白名单
                pass
            props = (d.params_schema or {}).get('properties') or {}
            req = set((d.params_schema or {}).get('required') or [])
            args = '、'.join(
                '%s:%s%s' % (k, (v or {}).get('type', '?'),
                             '（必填）' if (k in req or (v or {}).get('required')) else '')
                for k, v in props.items()) or '无'
            lines.append('- %s：%s（%s，%s；参数 %s）' % (
                d.action_id, d.title, d.risk,
                '需确认' if d.need_confirm else '只读', args))
        return '\n'.join(lines)
    except Exception:                                  # noqa: BLE001 - 动作注册表读不到不挡回答
        return ''


def instructions(ctx: Ctx, query: str = '') -> str:
    """段落顺序：身份 → 能力 → 任务问答 → 边界 → 记忆 → 今天。

    记忆注入（按本轮原话排序的偏好 top5 / 未完成任务 10/待办计数）受 INJECT_TOKEN_BUDGET 限制，超了截断。
    """
    names = _active_names()
    catalog = catalog_text(ctx.user_id) or '（还没配技能，按通用能力做）'
    lines = [SECTION_IDENTITY, identity(ctx.user_id), '',
             SECTION_CAPABILITY] + ['- ' + r for r in RULES] + ['', '【技能目录】', catalog]
    act_text = actions_text(getattr(ctx, 'actor', None))
    if act_text:
        lines += ['', SECTION_ACTIONS] + act_text.splitlines()
    style = style_text(ctx.user_id)
    if style:
        lines += ['', '【回答风格】', style]
    if 'search_kb' in names:
        lines += ['', SECTION_KB, KB_RULES]
    rules = todo_rules() if any(t.startswith('todo_') for t in names) else ''
    if rules:
        lines += ['', '【待办】', rules]
    off = disabled_tools()
    if off:
        lines += ['', '【这轮不能用的工具】' + '、'.join(sorted(off)),
                  '这些工具这轮关了：不要输出调用语法，直接说明这件事现在做不了。']
    task_text = task_rules() if any(n in ('my_tasks', 'task_digest') for n in names) else ''
    if task_text:
        lines += ['', SECTION_TASK_QA, task_text]
    lines += ['', SECTION_BOUNDARY, boundary(ctx.user_id)]
    mem_lines, _used = _clip_tokens(memory_injection(ctx, query))
    mem = ([MEMORY_RULES] if 'forget_memory' in names else []) + mem_lines
    if mem:
        lines += ['', SECTION_MEMORY] + mem
    lines += ['', '【今天】' + date.today().isoformat()]
    return '\n'.join(lines)


def _active_names() -> list[str]:
    return [getattr(t, 'name', '') for t in active_tools()]


# ── 今日待办：点击进对话（设计 §7）───────────────────────────────────

TODO_TAG = re.compile(r'\[todo:(alert|task):(\d+)\]')

TODO_PREFIX = ('【待办上下文】kind=%s id=%s\n'
               '先调 todo_get(kind="%s", id=%s) 取这条待办的详情；先讲事实与依据，'
               '再给 2~3 条处置建议；要写库的动作先复述，等我明确同意。')


def parse_todo_ref(todo_ref, text: str = '') -> dict | None:
    """识别待办上下文：结构化 `todo_ref` 优先，其次正文里的 `[todo:alert:12]`。"""
    if isinstance(todo_ref, dict):
        kind = str(todo_ref.get('kind') or '')
        try:
            ref_id = int(todo_ref.get('id') or 0)
        except (TypeError, ValueError):
            ref_id = 0
        if kind in ('alert', 'task') and ref_id:
            return {'kind': kind, 'id': ref_id}
    hit = TODO_TAG.search(text or '')
    if hit:
        return {'kind': hit.group(1), 'id': int(hit.group(2))}
    return None


def todo_prefix(ref: dict) -> str:
    return TODO_PREFIX % (ref['kind'], ref['id'], ref['kind'], ref['id'])


def todo_rules() -> str:
    """待办工具纪律（设计 §5.2）。正文在提示词页（key=todo_rules），代码里只留兜底。"""
    from app.secretary import prompt_text, prompts_data
    try:
        return (prompt_text.get('todo_rules', prompts_data.TODO_RULES_FALLBACK) or '').strip()
    except Exception:                                  # noqa: BLE001
        return prompts_data.TODO_RULES_FALLBACK


def task_rules() -> str:
    """任务问答纪律（T5）：正文在提示词页 key=task_rules，代码只留兜底。"""
    from app.secretary import prompt_text, prompts_data
    try:
        return (prompt_text.get('task_rules', prompts_data.TASK_RULES_FALLBACK) or '').strip()
    except Exception:                                  # noqa: BLE001
        return prompts_data.TASK_RULES_FALLBACK


def _bigrams(text: str) -> set[str]:
    s = re.sub(r'[\s，。、；：,.!！?？;:()（）\[\]【】"“”\'‘’—\-_/\\]+', '', text or '')
    if len(s) <= 1:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _ranked_prefs(user_id: int, query: str, limit: int) -> list[str] | None:
    """调记忆域的相关性排序（W140 `rank_for_context`）；函数还没就绪返回 None 由本地兜底。"""
    from app.chat import memory_store

    fn = getattr(memory, 'rank_for_context', None) or getattr(memory_store, 'rank_for_context', None)
    if fn is None:
        return None
    rows = fn(user_id=user_id, query=query, limit=limit)
    q = (query or '').strip()
    out: list[str] = []
    for r in rows or []:
        if isinstance(r, dict):
            t, rel = r.get('text'), r.get('relevance')
        else:
            t, rel = getattr(r, 'text', None), getattr(r, 'relevance', None)
        if not t:
            continue
        # 这轮话题跟这条完全不搭的，不占 top5 的位置（排序函数自己会打分，只做一道过滤）
        if q and rel is not None and float(rel) <= 0:
            continue
        out.append(str(t))
    return out[:limit]


def _fallback_prefs(user_id: int, query: str, limit: int) -> list[str]:
    """排序函数未就绪时的兜底：全部 active 偏好里按字符 bigram 重叠度排，全无关不占位。"""
    from app.chat import memory_store

    rows = memory_store.list_for_user(user_id, memory_store.LIMIT_MAX)
    prefs = [r for r in rows if r.get('type') == 'preference']
    q = (query or '').strip()
    if q:
        qb = _bigrams(q)
        scored = []
        for r in prefs:
            hit = len(qb & _bigrams(str(r.get('text') or '')))
            if hit:
                scored.append((hit, int(r.get('id') or 0), str(r.get('text') or '')))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [t for _hit, _id, t in scored[:limit]]
    prefs.sort(key=lambda r: -int(r.get('id') or 0))
    return [str(r.get('text') or '') for r in prefs[:limit]]


def memory_injection(ctx: Ctx, query: str = '') -> list[str]:
    """每轮注入：按本轮原话排的本人偏好 top5、未完成任务 10 条、当前待办计数。失败返回空，不影响回答。"""
    login = str(getattr(getattr(ctx, 'actor', None), 'username', '') or '')
    lines: list[str] = []
    try:
        if ctx.user_id:
            prefs = _ranked_prefs(ctx.user_id, query, config.ABOUT_MAX)
            if prefs is None:
                prefs = _fallback_prefs(ctx.user_id, query, config.ABOUT_MAX)
            if prefs:
                lines.append('记得的事：')
                lines += ['- ' + t[:200] for t in prefs]
    except Exception as exc:                            # noqa: BLE001 - 记忆库不可用不影响回答
        logger.warning('memory_inject_failed: %s', exc)
    if login:
        try:
            from app.chat import task_qa

            data = task_qa.my_tasks(login, status='open', limit=10)
            items = data.get('items') or []
            if items:
                lines.append('未完成任务：')
                for i in items[:10]:
                    overdue = ('，已逾期%d天' % int(i.get('overdue_days') or 0)
                               if i.get('overdue') else '')
                    lines.append('- %s（%s%s）' % (i.get('title') or '',
                                                 i.get('status') or '', overdue))
            counts = data.get('counts') or {}
            lines.append('当前待办：pending %d / doing %d' % (
                int(counts.get('pending') or 0), int(counts.get('doing') or 0)))
        except Exception as exc:                        # noqa: BLE001 - 任务库不可用不影响回答
            logger.warning('task_inject_failed: %s', exc)
    return lines


def _input_text(text: str, file_ids: list[str], user_id: int) -> str:
    out = (text or '').strip()
    if not file_ids:
        return out
    from app.secretary import doc_files
    rows = []
    for fid in file_ids:
        try:
            meta = doc_files.load(fid, user_id)
            rows.append('- 《%s》 file_id=%s' % (meta.get('name') or fid, fid))
        except Exception:                          # noqa: BLE001
            rows.append('- file_id=%s（取不到名字）' % fid)
    return out + '\n\n【本轮文件】\n' + '\n'.join(rows) + '\n（要正文用 read_file）'


def _item_text(payload) -> str:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return payload
    if not isinstance(payload, dict):
        return ''
    content = payload.get('content')
    parts = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for c in content:
            if isinstance(c, dict):
                parts.append(str(c.get('text') or c.get('content') or ''))
            elif isinstance(c, str):
                parts.append(c)
    if not parts:
        for key in ('text', 'content'):
            v = payload.get(key)
            if isinstance(v, str):
                parts.append(v)
    return ' '.join(x for x in parts if x).strip()


def _maybe_reask_rephrase(actor, user_id: int, session_id: str, run_id: str,
                          text: str) -> None:
    """同会话/同一人、10 分钟内重复或换说法 → reask / rephrase 隐式事件。"""
    try:
        from app.office import feedback_events as FE
        from app.office import intent as office_intent

        rows = db.query(
            "select id, payload, run_id, "
            "extract(epoch from (now() - created_at)) as seconds_ago "
            "from qa.agent_item where session_id=%s::uuid and type='user' "
            "order by id desc limit 1", (session_id,))
        if not rows:
            return
        prev = rows[0]
        prev_text = _item_text(prev.get('payload'))
        if not prev_text:
            return
        seconds_ago = float(prev.get('seconds_ago') or 0)
        if seconds_ago < 0 or seconds_ago > 600:
            return
        pnorm = office_intent._norm(prev_text)
        cnorm = office_intent._norm(text)
        if not pnorm or not cnorm:
            return
        if pnorm == cnorm:
            sig, sim = 'reask', 1.0
        else:
            sim = float(office_intent._overlap(prev_text, text))
            if sim >= 0.9:
                sig = 'reask'
            elif sim >= 0.6:
                sig = 'rephrase'
            else:
                return
        user = actor if actor is not None else {'user_id': user_id}
        kw = dict(run_id=prev.get('run_id') or run_id, session_id=session_id,
                  query_text=text,
                  payload={'previous_run_id': str(prev.get('run_id') or ''),
                           'run_id': str(run_id or ''),
                           'interval_seconds': int(seconds_ago), 'similarity': round(sim, 3)},
                  context={'route': 'agent'}, channel='im', dedupe_minutes=10)
        if sig == 'reask':
            FE.record_reask(user, **kw)
        else:
            FE.record_rephrase(user, **kw)
    except Exception as exc:                            # noqa: BLE001 - 埋点失败不影响回答
        logger.debug('legacy reask/rephrase hook failed: %s', exc)


async def run_stream(*, user_id: int, text: str, session_id: str | None = None,
                     file_ids: list[str] | None = None, actor=None, todo_ref=None):
    """产出 SSE 事件字典。调用方负责拼成 event-stream。"""
    base, key, model_name = config.llm()
    file_ids = [str(x) for x in (file_ids or []) if str(x).strip()]
    ref = parse_todo_ref(todo_ref, text or '')
    turn_text = (todo_prefix(ref) + '\n' + (text or '')).strip() if ref else (text or '')
    db.ensure()
    session_id = sess.resolve_alias(session_id or '', user_id, title=(text or '')[:40])
    sess.ensure(session_id, user_id)
    sess.touch(session_id, title=(text or '')[:40])

    out_dir = 'data/agent_out/%s' % session_id
    ctx = Ctx(user_id=user_id, session_id=session_id, out_dir=out_dir, actor=actor)
    run_id = trace.start(session_id, user_id, model_name)
    _maybe_reask_rephrase(actor, user_id, session_id, run_id, text or '')
    root = trace.span(run_id, 'agent', '秘书', inp={'text': (text or '')[:500]})
    STOP[run_id] = False
    started = time.time()
    answer, stopped, error = '', False, ''
    artifacts: list[dict] = []
    calls: dict[str, dict] = {}
    gen_t0 = time.time()
    leak = False

    yield {'type': 'run', 'run_id': run_id, 'session_id': session_id,
           'model': model_name}

    agent = Agent(name='秘书', instructions=instructions(ctx, query=(text or '')[:500]),
                  model=_model(), tools=active_tools())
    result = Runner.run_streamed(agent, _input_text(turn_text, file_ids, user_id),
                                 session=sess.PGSession(session_id),
                                 context=ctx,
                                 max_turns=config.MAX_TURNS)
    try:
        async for ev in result.stream_events():
            if STOP.get(run_id):
                stopped = True
                result.cancel(mode='after_turn')
                break
            if ev.type == 'raw_response_event':
                d = getattr(ev, 'data', None)
                dt = getattr(d, 'type', '')
                if dt == 'response.output_text.delta':
                    delta = getattr(d, 'delta', '') or ''
                    if delta:
                        if not gen_t0:
                            gen_t0 = time.time()
                        delta, leak = _strip_tool(delta, leak)
                        if delta:
                            yield {'type': 'text-delta', 'text': delta}
                elif dt in ('response.completed', 'response.incomplete'):
                    resp = getattr(d, 'response', None)
                    usage = getattr(resp, 'usage', None)
                    tok = int(getattr(usage, 'total_tokens', 0) or 0)
                    trace.span(run_id, 'generation', model_name,
                                          parent_id=root or None,
                                          inp={'model': model_name},
                                          out={'tokens': tok},
                                          ms=int((time.time() - gen_t0) * 1000) if gen_t0 else 0,
                                          level='ERROR' if dt == 'response.incomplete' else 'DEFAULT')
                    gen_t0 = 0.0
            elif ev.type == 'run_item_stream_event':
                name = getattr(ev, 'name', '')
                item = getattr(ev, 'item', None)
                raw = getattr(item, 'raw_item', None)
                if name == 'tool_called':
                    fname = _field(raw, 'name')
                    args = _field(raw, 'arguments')
                    cid = _field(raw, 'call_id')
                    calls[cid] = {'name': fname, 'args': str(args), 't0': time.time()}
                    yield {'type': 'tool-call-start', 'tool_call_id': cid, 'name': fname}
                    if args:
                        yield {'type': 'tool-call-args-delta', 'tool_call_id': cid,
                               'text': str(args)[:2000]}
                elif name == 'tool_output':
                    cid = _field(raw, 'call_id')
                    info = calls.pop(cid, None) or {}
                    fname = info.get('name') or 'tool'
                    ms = int((time.time() - info.get('t0', time.time())) * 1000)
                    body = getattr(item, 'output', '') or ''
                    text_body = body if isinstance(body, str) else json.dumps(
                        body, ensure_ascii=False, default=str)
                    is_error = text_body.startswith('工具执行失败')
                    trace.span(run_id, 'tool', fname, parent_id=root or None, call_id=cid,
                               inp={'args': str(info.get('args', ''))[:2000]},
                               out={'result': text_body[:2000]}, ms=ms,
                               level='ERROR' if is_error else 'DEFAULT')
                    yield {'type': 'tool-call-result', 'tool_call_id': cid,
                           'result': text_body[:4000], 'is_error': is_error}
                    gen_t0 = time.time()
                    if fname == 'make_file':
                        try:
                            d = json.loads(text_body)
                        except Exception:          # noqa: BLE001
                            d = None
                        if isinstance(d, dict) and d.get('url'):
                            made = {'name': d.get('name'), 'file_id': d.get('file_id'),
                                    'url': d.get('url'), 'kind': d.get('kind'),
                                    'size': d.get('bytes') or 0}
                            artifacts.append(made)
                            yield {'type': 'file', **made}
    except Exception as exc:                       # noqa: BLE001
        error = '%s: %s' % (type(exc).__name__, str(exc)[:400])
        yield {'type': 'error', 'message': error}
    finally:
        STOP.pop(run_id, None)

    try:
        answer = _strip_tool(str(getattr(result, 'final_output', '') or ''), False)[0]
    except Exception:                              # noqa: BLE001
        answer = ''

    tokens = 0
    try:
        usage = getattr(getattr(result, 'context_wrapper', None), 'usage', None)
        tokens = int(getattr(usage, 'total_tokens', 0) or 0)
    except Exception:                              # noqa: BLE001
        pass

    ms = int((time.time() - started) * 1000)
    status = 'stopped' if stopped else ('failed' if error else 'done')
    trace.end(run_id, status, error=error, tokens=tokens, ms=ms)
    try:
        await asyncio.to_thread(sess.maybe_compact, session_id, model_name)
    except Exception:                              # noqa: BLE001
        pass
    yield {'type': 'finish', 'run_id': run_id, 'session_id': session_id,
           'status': status, 'answer': answer, 'artifacts': artifacts,
           'usage': {'tokens': tokens}, 'error': error, 'ms': ms}


def stop(run_id: str) -> None:
    STOP[run_id] = True

