# -*- coding: utf-8 -*-
"""任务识别快路径（T5）：先规则预筛，命中才调模型；不命中静默、零模型调用。

模型是占位实现：`CHAT_INTAKE_MODEL` 未配置时只用规则；配置了才调 `agent.llm.chat_text`。
模型超时/报错由调用方兜（消息照常落库），本模块只抛异常。
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import threading
import time

from sqlalchemy import select
from sqlalchemy import text as sql_text

logger = logging.getLogger(__name__)

# 规则阈值（写死在常量里，先不接配置页）
MIN_LEN = 6
MAX_LEN = 500

CHITCHAT = re.compile(
    r'^(你好|您好|谢谢|多谢|收到|好的|好|嗯+|哦+|哈哈+|呵呵|在吗|在不在|早上好|上午好|'
    r'下午好|晚上好|辛苦了|明白了|了解了|没问题|OK|ok|早|晚安)[。！!，,～~…\s]*$')

_ACTION_WORDS = (
    '发我', '给我', '发给', '提交', '上报', '报送', '整理', '汇总', '准备', '安排',
    '负责', '牵头', '落实', '完成', '处理', '核对', '确认', '统计', '写', '拟', '起草',
    '修改', '更新', '对接', '通知', '提醒', '催', '请', '需要', '务必', '记得',
)

_TIME_PATTERNS = (
    r'(?:本|这|下)?(?:周|星期)[一二三四五六日天](?:前|之前|以前)?',
    r'(?:今天|明天|后天|大后天|本周|下周|这周)(?:上午|下午|中午|晚上|早上)?(?:前|之前|以前)?',
    r'(?:20\d{2}年)?(?:\d{1,2}月)?\d{1,2}[日号](?:前|之前|以前)?',
    r'\d{1,2}月\d{1,2}[日号](?:前|之前|以前)?',
    r'(?:本|这个|下个)?月(?:底|末)(?:前|之前|以前)?',
    r'(?:年|年底|年内)(?:底|末)?(?:前|之前|以前)?',
    r'(?:尽快|马上|立刻|紧急)(?:处理|完成|给我|发我)?',
)

_VERB_GROUPS = (
    (('发我', '给我', '发给', '提交', '上报', '报送', '交'), '整理成材料，发给指定的人并确认收到'),
    (('整理', '汇总', '统计'), '按给定口径整理成一页结论 + 附表，数字可核对'),
    (('核对', '确认', '对接'), '与原口径/对方逐项核对，差异列清楚'),
    (('写', '拟', '起草', '修改', '更新', '准备'), '按原话要求成稿，先给发起人过一遍'),
)


def rule_filter(text: str) -> dict:
    """返回 {'hit': bool, 'reason': str}。命中才值得调模型。"""
    t = (text or '').strip()
    if len(t) < MIN_LEN:
        return {'hit': False, 'reason': 'too_short'}
    if len(t) > MAX_LEN:
        return {'hit': False, 'reason': 'too_long'}
    if CHITCHAT.match(t):
        return {'hit': False, 'reason': 'chitchat'}
    if not any(w in t for w in _ACTION_WORDS):
        return {'hit': False, 'reason': 'no_action'}
    if not _first(_TIME_PATTERNS, t) and not any(w in t for w in ('请', '需要', '安排', '负责', '务必')):
        return {'hit': False, 'reason': 'no_time_no_request'}
    return {'hit': True, 'reason': 'action'}


def _first(patterns, text: str) -> str:
    for p in patterns:
        m = re.search(p, text)
        if m:
            return m.group(0)
    return ''


_MENTION_MARK = set('周星期月号前把请要帮明今下本于跟给发交需务记尽这那')


def _mention_rest(body: str) -> str:
    """「@王建国周五前…」没有空格时：姓名后面那截（按常见正文开头切）。"""
    for i, ch in enumerate(body):
        if i and ch in _MENTION_MARK:
            return body[i:]
    return ''


def strip_mentions(text: str) -> str:
    """去掉 @ 与其后的名字（多个 @、@ 在句中、@ 后没空格都要处理）。"""
    parts = []
    for tok in (text or '').split():
        if tok.startswith('@') and len(tok) > 1:
            body = tok[1:]
            if not body.isascii():
                rest = _mention_rest(body) if len(body) > 4 else ''
                if rest:
                    parts.append(rest)
            continue
        parts.append(tok)
    return re.sub(r'\s+', ' ', ' '.join(parts)).strip()


def _title(text: str) -> str:
    t = strip_mentions(text)
    t = re.sub(r'^(请|麻烦|需要|务必|记得)\s*', '', t)
    return (t[:40] or '（未写明事项）').strip()


def _done_way(text: str) -> str:
    for words, way in _VERB_GROUPS:
        if any(w in text for w in words):
            return way
    return '按原话要求完成并反馈结果'


def _standard(text: str) -> str:
    if any(w in text for w in ('发我', '给我', '发群里', '发给')):
        return '材料发出且对方确认收到'
    if '汇总' in text or '统计' in text:
        return '数字与口径表一致，结论能直接发群'
    return '按原话要求交付，经发起人确认'


def _priority(text: str) -> str:
    if any(w in text for w in ('尽快', '马上', '立刻', '紧急', '今天', '下班前')):
        return 'high'
    if any(w in text for w in ('本周', '这周', '明天', '后天')):
        return 'mid'
    return 'low'


_WEEKDAY = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6}


def _hour(text: str) -> int:
    m = re.search(r'(\d{1,2})\s*[:：点时]', text)
    if m and 0 <= int(m.group(1)) <= 23:
        return int(m.group(1))
    if '中午' in text:
        return 12
    if '上午' in text:
        return 10
    if '下午' in text:
        return 15
    if '晚上' in text or '下班' in text:
        return 18
    return 18


def _due_iso(text: str, now=None) -> str:
    """原话时间词 → RFC3339（+08:00）；认不出返回空串。"""
    from datetime import datetime, timedelta, timezone
    from calendar import monthrange

    cst = timezone(timedelta(hours=8))
    now = now or datetime.now(cst)
    hour = _hour(text)
    day = None
    m = re.search(r'(20\d{2})年(\d{1,2})月(\d{1,2})[日号]?', text) or \
        re.search(r'(\d{1,2})月(\d{1,2})[日号]', text)
    if m:
        parts = m.groups()
        if len(parts) == 3:
            year, mon, dd = int(parts[0]), int(parts[1]), int(parts[2])
        else:
            year, mon, dd = now.year, int(parts[0]), int(parts[1])
        try:
            day = now.replace(year=year, month=mon, day=dd, hour=hour, minute=0,
                              second=0, microsecond=0)
        except ValueError:
            day = None
    if day is None:
        wd = re.search(r'(本|这|下)?(?:周|星期)([一二三四五六日天])', text)
        if wd:
            target = _WEEKDAY[wd.group(2)]
            base = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if wd.group(1):
                # 本周X / 下周X 按自然周算（周一为第一列），不是"再过 N 天"
                monday = base - timedelta(days=now.weekday())
                day = monday + timedelta(days=target + (7 if wd.group(1) == '下' else 0))
            else:
                day = base + timedelta(days=(target - now.weekday()) % 7)
    if day is None:
        m = re.search(r'(本|这|下)周(内|前|之前|以前)?', text)
        if m:
            delta = (4 - now.weekday()) % 7
            if m.group(1) == '下':
                delta += 7
            day = now.replace(hour=hour, minute=0, second=0, microsecond=0) \
                + timedelta(days=delta)
    if day is None:
        for word, delta in (('大后天', 3), ('今天', 0), ('明天', 1), ('后天', 2)):
            if word in text:
                day = now.replace(hour=hour, minute=0, second=0, microsecond=0) \
                    + timedelta(days=delta)
                break
    if day is None and ('月底' in text or '月末' in text):
        last = monthrange(now.year, now.month)[1]
        day = now.replace(day=last, hour=hour, minute=0, second=0, microsecond=0)
    if day is None and any(w in text for w in ('尽快', '马上', '立刻', '紧急')):
        day = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if day <= now:
            day += timedelta(hours=1)
    return day.isoformat(timespec='seconds') if day is not None else ''


def _owner(text: str, login: str, name: str = '') -> dict:
    at = re.search(r'@([A-Za-z0-9_\u4e00-\u9fa5]{1,32})', text)
    if at:
        return {'id': at.group(1), 'name': ''}
    return {'id': login, 'name': name}


# ── W127：负责人兜底（借鉴 talkchatai task_owner.py，去掉老板/员工两级假设）──
_SECOND_PERSON = re.compile(r'(你|您)')
_EMP_CACHE: dict = {'at': 0.0, 'rows': []}
_EMP_TTL = 300.0
# 短名匹配的常见词黑名单（避免「预算」这类词撞到人名）
_NAME_STOP = {'预算', '工单', '台区', '项目', '供电', '公司', '情况', '数据', '报表',
              '材料', '明天', '今天', '周五', '分析', '统计', '台账', '凭证', '计划'}


def _employees() -> list[dict]:
    """业务库在职员工（login/name），缓存 5 分钟；业务库不可达时返回空。"""
    now = time.monotonic()
    if _EMP_CACHE['rows'] and now - _EMP_CACHE['at'] < _EMP_TTL:
        return _EMP_CACHE['rows']
    try:
        from app.services import identity

        rows = [{'login': c['login_name'], 'name': c.get('name') or ''}
                for c in identity.candidates(limit=500)]
    except Exception as exc:                          # noqa: BLE001 - 业务库不可达不影响识别
        logger.info('owner_employee_lookup_failed: %s', type(exc).__name__)
        return []
    _EMP_CACHE['rows'] = rows
    _EMP_CACHE['at'] = now
    return rows


def _employee_in_text(text: str, exclude: str = '') -> dict | None:
    """句子里点到的人（登录名 / 全名 / 「两水供电所张三」这种末尾短名）。"""
    t = text or ''
    heads = (t[:14],)
    for emp in _employees():
        login = (emp.get('login') or '').strip()
        name = (emp.get('name') or '').strip()
        if login and login == exclude:
            continue
        if login and re.search(r'(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])'
                               % re.escape(login), t, re.I):
            return emp
        if len(name) >= 2 and name in t:
            return emp
        short = name[-2:] if len(name) > 3 else ''
        if short and short not in _NAME_STOP and any(short in h for h in heads):
            return emp
    return None


def _peer_target(conversation_id: int | None, me: str) -> dict | None:
    """会话里「最可能被他说的那个人」：优先最近被 @ 的人，其次私聊对端。"""
    if not conversation_id:
        return None
    from app.chat.models import Conversation, Member, Message
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        conv = db.get(Conversation, int(conversation_id))
        if conv is None:
            return None
        rows = db.execute(
            select(Message.body, Message.sender_login)
            .where(Message.conversation_id == conv.id, Message.deleted_flag == 0,
                   Message.kind == 'text')
            .order_by(Message.id.desc()).limit(40)).all()
        for body, _sender in rows:
            txt = _body_text(body)
            for m in re.finditer(r'@([A-Za-z0-9_\u4e00-\u9fa5]{1,32})', txt):
                login = m.group(1)
                if login and login != me:
                    row = db.get(Member, {'conversation_id': conv.id, 'login': login})
                    return {'id': login, 'name': (row.name if row is not None else '')}
        if conv.kind in ('dm', 'direct'):
            peer = db.execute(select(Member).where(
                Member.conversation_id == conv.id, Member.login != me,
                Member.deleted_flag == 0)).scalars().first()
            if peer is not None:
                return {'id': peer.login, 'name': peer.name}
        else:
            # 群里没有 @ 记录：只有「另一个真人」时就是他，多了就认不准（不猜）
            others = [m for m in db.execute(select(Member).where(
                Member.conversation_id == conv.id, Member.login != me,
                Member.deleted_flag == 0)).scalars().all()
                if m.login != 'secretary' and (m.role or '') != 'bot']
            if len(others) == 1:
                return {'id': others[0].login, 'name': others[0].name}
    return None


def _body_text(body) -> str:
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        return str(body.get('text') or '')
    return ''


def _name_signal(text: str) -> str:
    """句子里「像个人名」的片段；没有就返回空串（避免为此去查业务库）。

    只认开头 2~4 个汉字后跟空格/标点，或「让/请/叫/通知/告诉 + 2~4 汉字」，
    以及 ASCII 登录名。
    """
    t = (text or '').strip()
    m = re.match(r'^([\u4e00-\u9fa5]{2,4})(?=[\s，,：:、])', t)
    if m:
        return m.group(1)
    m = re.search(r'(?:让|请|叫|通知|告诉|麻烦)\s*([\u4e00-\u9fa5]{2,4})', t)
    if m:
        return m.group(1)
    m = re.search(r'(?<![A-Za-z0-9_])([A-Za-z]{1,6}\d{4,}[A-Za-z0-9]*)', t)
    if m:
        return m.group(1)
    return ''


def resolve_owner(text: str, ctx: dict) -> tuple[dict, str]:
    """负责人兜底：@ → 第二人称指令 → 句中的具体人 → 发送人自己。

    返回 (owner, owner_guess)，guess ∈ mention / peer / name / self。
    """
    t = (text or '').strip()
    me = str(ctx.get('login') or '')
    name = str(ctx.get('name') or '')
    at = re.search(r'@([A-Za-z0-9_\u4e00-\u9fa5]{1,32})', t)
    if at:
        return {'id': at.group(1), 'name': ''}, 'mention'
    # 第二人称 + 交付动词 → 会话里的对方
    if _SECOND_PERSON.search(t) and any(w in t for w in _WORK_VERBS):
        target = _peer_target(ctx.get('conversation_id'), me)
        if target is not None:
            return target, 'peer'
    hit = _employee_in_text(t, exclude=me) if _name_signal(t) else None
    if hit is not None:
        return {'id': hit['login'], 'name': hit.get('name') or ''}, 'name'
    return {'id': me, 'name': name}, 'self'


def extract(text: str, ctx: dict | None = None) -> dict:
    """一句话 → 草稿 payload：规则先出底稿，配了 CHAT_INTAKE_MODEL 再让模型抽取覆盖。"""
    ctx = ctx or {}
    t = (text or '').strip()
    due_text = _first(_TIME_PATTERNS, t)
    owner, owner_guess = resolve_owner(t, ctx)
    payload = {
        'title': _title(t),
        'owner': owner,
        'owner_guess': owner_guess,
        'due': _due_iso(t),
        'standard': _standard(t),
        'done_way': _done_way(t),
        'priority': _priority(t),
        'basis': due_text or (_first(_ACTION_WORDS, t) or t[:10]),
        'model_used': False,
        'model_ms': 0,
    }
    model = (os.getenv('CHAT_INTAKE_MODEL') or '').strip()
    if not model or not ctx.get('use_model', True):
        return payload
    started = time.monotonic()
    try:
        data = _model_extract(t, payload, model)
    except Exception as exc:                          # noqa: BLE001 - 超时/解析失败一律降级
        payload['model_ms'] = int((time.monotonic() - started) * 1000)
        logger.warning('intake_model_fallback: %s: %s', type(exc).__name__, str(exc)[:120])
        return payload
    payload['model_ms'] = int((time.monotonic() - started) * 1000)
    payload['model_used'] = True
    logger.warning('intake_model_used ms=%d is_task=%s', payload['model_ms'],
                   data.get('is_task', True))
    if data.get('is_task') is False:
        payload['is_task'] = False                    # 模型判定不是任务 → 不建草稿
        return payload
    data.pop('is_task', None)
    for k in ('title', 'done_way', 'standard', 'priority', 'basis'):
        v = str(data.get(k) or '').strip()
        if v:
            payload[k] = v
    owner = data.get('owner_login')
    if isinstance(owner, str) and owner.strip():
        payload['owner'] = {'id': owner.strip(), 'name': ''}
        payload['owner_guess'] = 'model'
    due = str(data.get('due_at') or '').strip()
    if due:
        payload['due'] = due                          # _model_extract 里已校验过能解析
    return payload


_MODEL_PROMPT = (
    '你是任务识别器。把用户这句话抽成任务，只回一行 JSON，不要解释、不要代码块：\n'
    '{"is_task":true,"title":"","owner_login":null,"due_at":null,"done_way":"",'
    '"standard":"","basis":"","priority":"mid"}\n'
    '规则：\n'
    '1. title 不超过 30 字，别把 @名字 写进去；\n'
    '2. owner_login 只有原文明确 @了某人的登录名才填，否则 null；\n'
    '3. due_at 只能是 ISO 时间且带时区（例 2026-12-21T18:00:00+08:00），说不清就 null；\n'
    '4. done_way=怎么完成，standard=什么算完成；\n'
    '5. basis 必须是原文里连续的一段话（照抄，别改写），原文没有就空串；\n'
    '6. priority 只能是 high/mid/low；\n'
    '7. 不是「派活给别人做」的句子（闲聊、自述我要做、已完成的汇报）is_task=false。\n'
    '原文：'
)


def _model_timeout() -> float:
    """模型调用硬超时：给 2 秒红线留出识别+落库的余量，默认 1.9s。"""
    try:
        return max(float(os.getenv('CHAT_INTAKE_TIMEOUT') or 1.9), 0.05)
    except ValueError:
        return 1.9


def _no_thinking() -> bool:
    """群内识别要压时延：默认关掉推理（开着时单次 2~4s，关掉 0.6~1s）。"""
    return (os.getenv('CHAT_INTAKE_NO_THINKING') or '1').strip() not in ('0', 'false', 'False')


def _model_extract(text: str, base: dict, model: str) -> dict:
    """调模型抽任务；硬超时（默认 1.9s）。返回 {'is_task': bool, 其余字段}。"""
    from app.agent import llm

    extra = {'chat_template_kwargs': {'enable_thinking': False}} if _no_thinking() else None
    box: dict = {}

    def run():
        try:
            box['v'] = llm.chat_text([{'role': 'user', 'content': _MODEL_PROMPT + text}],
                                     model=model, max_tokens=300, extra_body=extra)
        except BaseException as exc:                  # noqa: BLE001 - 带回主线程
            box['e'] = exc

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(_model_timeout())
    if th.is_alive():
        raise TimeoutError('模型 %.2fs 未返回' % _model_timeout())
    if 'e' in box:
        raise box['e']

    body = str(box.get('v') or '').strip()
    if body.startswith('```'):
        body = body.strip('`').split('\n', 1)[-1].strip()
    if not body.startswith('{'):
        body = body[body.find('{'):] if '{' in body else body
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError('模型返回不是对象')

    out = {'is_task': bool(data.get('is_task', True))}
    title = str(data.get('title') or '').strip()
    if title:
        out['title'] = _title(title)[:60]
    owner = data.get('owner_login')
    out['owner_login'] = str(owner).strip() if isinstance(owner, str) and owner.strip() else None
    due = str(data.get('due_at') or '').strip()
    if due:
        try:
            from app.chat.task_view import parse_due

            parse_due(due)                            # 不合法就当没给
            out['due_at'] = due
        except (ValueError, TypeError):
            out['due_at'] = None
    out['done_way'] = str(data.get('done_way') or '').strip()
    out['standard'] = str(data.get('standard') or '').strip()
    basis = str(data.get('basis') or '').strip()
    # 依据片段必须是原话子串，编造的直接丢弃
    out['basis'] = basis if (basis and basis in text) else ''
    pri = str(data.get('priority') or '').strip().lower()
    out['priority'] = {'高': 'high', '中': 'mid', '低': 'low'}.get(pri, pri)
    if out['priority'] not in ('high', 'mid', 'low'):
        out['priority'] = ''
    return out


_SUPPLEMENT = re.compile(r'^(另外|补充|还有|再加|带上|附带|记得|顺便)')


# ── T10：群里的硬边界（只认任务话）─────────────────────────────
# 群里只有「派活给人做」的句子才值得识别；客套、闲聊、自述「我要做」一律沉默，
# 不建草稿、不发消息、不调模型。私聊不受此限（走 rule_filter）。
_WORK_VERBS = (
    '发我', '发给我', '发群里', '发过来', '发给', '给我', '交给我', '交过来', '报给我',
    '提交', '上报', '报送', '整理', '汇总', '统计', '写', '拟', '起草', '准备', '完成',
    '处理', '核对', '更新', '修改', '对接', '安排', '落实', '排查', '梳理', '回复我', '反馈',
)
_ASSIGN_WORDS = (
    '请', '麻烦', '务必', '记得', '安排', '负责', '帮忙', '帮我', '催', '需要', '要求',
    '通知', '让', '叫',
)
# 自述「我要做」不是派活：我(明天)做/写/整理…（W131 补导/核/算/查/列/汇总/统计/梳理）
_SELF_DOING = re.compile(
    r'^我(?:们)?(?:今天|明天|后天|大后天|本周|这周|下周|周[一二三四五六日天]|'
    r'\d{1,2}[月号]|上午|下午|中午|晚上|早上|今晚|明早)?.{0,18}?'
    r'(?:做|写|弄|搞|整理|准备|完成|改|看|想|导|核|算|查|列|汇总|统计|梳理|报|分)')

# W131：交付类动作（放宽后的「可能是任务」信号）——真实口语里的列/核/导/算/理/查…
_ACTION_HINTS = (
    '列出来', '列出', '列个', '清单', '整理', '汇总', '统计', '核', '算', '导', '查',
    '理一理', '理清楚', '梳理', '补齐', '归档', '装订', '更新', '维护', '跟进', '催',
    '盯', '安排', '落实', '排查', '对接', '准备', '写', '拟', '起草', '改', '做', '弄',
    '发', '交', '报', '提交', '上报名', '分一下', '分出来', '分析', '出个', '出一版',
    '弄一份', '出一份', '整一份', '过一遍', '报上来', '发过来', '给我', '发我',
)
# 明显闲聊/客套（不调模型）：CHITCHAT 之外再补一批口头语
_CHAT_NOISE = re.compile(
    r'^(收到|好的|好|行|可以|嗯+|哦+|哈+|在吗|在不在|谢谢|多谢|辛苦|了解|明白|知道|'
    r'稍等|等一下|开会了|开会|忙|网有点卡|太慢了|这个图|表情|好的收到|马上到)[。！!，,～~…\s]*$')


def _maybe_task(body: str) -> bool:
    """「可能是任务」：只要读到交付类动作（哪怕没时间、没人名）就送模型判断。"""
    return any(w in body for w in _ACTION_HINTS)


# W131：纯问数句（「请介绍…情况」「…是多少」「…分析」）不派活，不送模型
_QUERY_MARKS = ('多少', '是多少', '情况', '信息', '分析', '介绍', '数量',
                '哪个', '为什么', '报告书生成')
_DISPATCH_MARKS = ('给我', '发我', '交我', '列出来', '列出', '导给', '算出来', '核一下',
                   '核一遍', '整理给', '盯一下', '弄一下', '跟一下', '分一下', '出个',
                   '出一版', '报上来', '补齐', '汇总', '统计', '核对', '整理')


def _query_only(body: str) -> bool:
    if _SECOND_PERSON.search(body):       # 「你把…分析一下」是派活，不是问数
        return False
    if any(w in body for w in _DISPATCH_MARKS):
        return False
    return any(w in body for w in _QUERY_MARKS)


def gate_level(text: str, *, is_group: bool = True) -> str:
    """三档预筛：task（明确任务话）/ maybe（交给模型判断）/ silent（明显闲聊）。

    群里和私聊都先用它分档；silent 档一律不调模型、不发消息。
    """
    t = (text or '').strip()
    if len(t) < MIN_LEN:
        return 'silent'
    if len(t) > MAX_LEN:
        return 'silent'
    if CHITCHAT.match(t) or _CHAT_NOISE.match(t):
        return 'silent'
    body = strip_mentions(t)
    if is_group:
        polite = any(w in body for w in ('请', '麻烦', '帮', '让'))
        if not polite and _SECOND_PERSON.search(body) is None and _SELF_DOING.match(body):
            return 'silent'                       # 自述「我要做」：不插嘴
    has_verb = any(w in body for w in _WORK_VERBS)
    has_time = bool(_first(_TIME_PATTERNS, body))
    has_assign = any(w in body for w in _ASSIGN_WORDS)
    if has_verb and (has_time or has_assign or '@' in t):
        return 'task'
    if _query_only(body) and not has_verb:
        return 'silent'                           # 纯问数句：不派活，不送模型
    if _maybe_task(body) or has_verb:
        return 'maybe'
    return 'silent'


def group_task_ok(text: str) -> dict:
    """群消息算不算「任务话」。ok=True 表示明确任务话；reason 给出档位或原因。"""
    t = (text or '').strip()
    if len(t) < MIN_LEN:
        return {'ok': False, 'reason': 'too_short'}
    if len(t) > MAX_LEN:
        return {'ok': False, 'reason': 'too_long'}
    if CHITCHAT.match(t) or _CHAT_NOISE.match(t):
        return {'ok': False, 'reason': 'chitchat'}
    body = strip_mentions(t)
    polite = any(w in body for w in ('请', '麻烦', '帮', '让'))
    if not polite and _SECOND_PERSON.search(body) is None and _SELF_DOING.match(body):
        return {'ok': False, 'reason': 'self_doing'}
    has_verb = any(w in body for w in _WORK_VERBS)
    has_time = bool(_first(_TIME_PATTERNS, body))
    has_assign = any(w in body for w in _ASSIGN_WORDS)
    if has_verb and (has_time or has_assign or '@' in t):
        return {'ok': True, 'reason': 'task'}
    if _maybe_task(body) or has_verb:
        return {'ok': False, 'reason': 'maybe'}
    return {'ok': False, 'reason': 'no_work_verb'}


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a or '', b or '').ratio()


def merge_into_recent(text: str, *, conversation_id: int, login: str,
                      name: str = '') -> dict | None:
    """W78：同群近 24h、同负责人、标题相似的已存在任务 → 追加 note 事件，不建草稿。

    补充句（另外/补充/还有…）即使标题不像，也挂到最近一条同负责人的在办任务上。
    """
    t = (text or '').strip()
    if len(t) < 4:
        return None
    owner = _owner(t, login, name)['id']
    title = _title(t)
    from sqlalchemy import text as sql_text

    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(sql_text(
            "SELECT id, title, owner_login FROM ad_chat.chat_task "
            "WHERE conversation_id = :c AND status IN ('pending','doing') "
            "  AND deleted_flag = 0 AND created_at > now() - interval '24 hours' "
            "ORDER BY created_at DESC LIMIT 20"),
            {'c': int(conversation_id)}).mappings().all()
    own = [r for r in rows if r['owner_login'] == owner]
    if not own:
        return None
    best, best_ratio = own[0], 0.0
    for r in own:
        ratio = _similar(title, r['title'])
        if ratio > best_ratio:
            best, best_ratio = r, ratio
    supplement = bool(_SUPPLEMENT.match(t))
    if not supplement and best_ratio < 0.55:
        return None
    target = best if best_ratio >= 0.55 else own[0]
    payload = {'source': 'intake', 'text': t, 'title': title}
    with SessionLocalChat.begin() as db:
        db.execute(sql_text(
            'INSERT INTO ad_chat.chat_task_event '
            '(task_id, action, actor_login, actor_name, content, payload) '
            "VALUES (:t, 'note', :l, :n, :c, CAST(:p AS jsonb))"),
            {'t': int(target['id']), 'l': login, 'n': name or '',
             'c': t, 'p': json.dumps(payload, ensure_ascii=False)})
        db.execute(sql_text('UPDATE ad_chat.chat_task SET updated_at = now() WHERE id = :i'),
                   {'i': int(target['id'])})
    return {'task_id': int(target['id']), 'title': target['title'],
            'similarity': round(best_ratio, 3), 'supplement': supplement}


# ── T8：负责人回一句话改期 ──────────────────────────────────────
# 只认「短回话 + 时间」：时间词 + 交付动词（周四给 / 下周一 18:00 前给），
# 或明说改期（改到周五 / 延期到下周一）。长句、没有时间的句子一律当普通消息。
_REPLY_MAX = 30
_RE_TIME = re.compile(
    r'(?:本|这|下)?(?:周|星期)[一二三四五六日天]'
    r'|今天|明天|后天|大后天'
    r'|(?:20\d{2}年)?\d{1,2}月\d{1,2}[日号]'
    r'|(?:本|这个|下个)?月(?:底|末)')
_RE_EXPLICIT = re.compile(r'(改到|改在|改成|延期|延到|推迟|挪到|放到|延后)')
_RE_WEEKDAY = re.compile(r'(?:本|这|下)?(?:周|星期)[一二三四五六日天]')
_RE_TAIL = re.compile(
    r'(?:前|之前|以前)?[，,、\s]*(?:给|交|发|提交|完成|做完|弄完|弄好|搞定|办|做)'
    r'(?:你|您)?[吧呗哈了啊。！!～~…\s]*$')
_RE_LEAD = re.compile(r'^(?:好的|好|行|可以|没问题|还要|要|嗯|哦|另外|补充)[，,、\s]*')


def parse_reschedule(text: str, now=None) -> dict | None:
    """短回话里的改期意图：{'due': iso, 'text': 去掉填充词的原话}；认不准返回 None。"""
    t = (text or '').strip()
    if not t or len(t) > _REPLY_MAX:
        return None
    if _RE_TIME.search(t) is None:
        return None
    body = _RE_LEAD.sub('', t)
    if _RE_EXPLICIT.search(body) is None:
        if len(body) > 16 or _RE_TAIL.search(body) is None:
            return None
    due = _due_iso(body, now=now)
    if not due:
        return None
    # 「周四给」在周四当天已经过了 18:00 → 说的是下周四，不是已经过去的那天
    from datetime import datetime, timedelta

    new_due = datetime.fromisoformat(due)
    now_dt = now or datetime.now(new_due.tzinfo)
    if _RE_WEEKDAY.search(body) and new_due <= now_dt:
        new_due += timedelta(days=7)
        due = new_due.isoformat(timespec='seconds')
    return {'due': due, 'text': body}


def _same_minute(a, b) -> bool:
    if a is None:
        return False
    left = a.astimezone(b.tzinfo) if a.tzinfo else a
    return left.replace(second=0, microsecond=0) == b.replace(second=0, microsecond=0)


def _fmt_due(due) -> str:
    return '%d月%d日 %02d:%02d' % (due.month, due.day, due.hour, due.minute)


def _pick_target(db, rows, login: str):
    """多件在办时：取本人最近收到催办/提醒的那件；都没催过就取最近创建的。"""
    if len(rows) == 1:
        return rows[0]
    ids = ','.join(str(int(r['id'])) for r in rows)
    hit = db.execute(sql_text(
        'SELECT task_id FROM ad_chat.chat_task_notice '
        'WHERE task_id IN (%s) AND recipient_login = :l '
        'ORDER BY created_at DESC, id DESC LIMIT 1' % ids), {'l': login}).scalar()
    for r in rows:
        if hit is not None and int(r['id']) == int(hit):
            return r
    return rows[0]


def handle_reschedule(conversation_id: int, *, me: dict, text: str,
                      now=None) -> dict | None:
    """负责人回话改期：只改 due_at + 写 reassign 事件 + 原群回一句。

    返回 None 表示「不是改期，照普通消息处理」；返回 dict 表示已认领这条消息
    （`changed=False` 是同一句重复、不动库也不回话）。
    """
    from datetime import datetime

    from app.core.database import SessionLocalChat

    parsed = parse_reschedule(text, now=now)
    if parsed is None:
        return None
    login = str(me.get('login') or '')
    if not login:
        return None
    new_due = datetime.fromisoformat(parsed['due'])
    with SessionLocalChat() as db:
        kind = db.execute(sql_text(
            'SELECT kind FROM ad_chat.chat_conversation WHERE id = :i'),
            {'i': int(conversation_id)}).scalar()
        if kind is None:
            return None
        # 群：只改本群的；私聊：改本人名下的（私聊里没有任务归属）
        sql = ("SELECT id, title, due_at FROM ad_chat.chat_task "
               "WHERE owner_login = :l AND status IN ('pending','doing') "
               "AND deleted_flag = 0")
        params = {'l': login}
        if kind != 'dm':
            sql += ' AND conversation_id = :c'
            params['c'] = int(conversation_id)
        rows = db.execute(sql_text(sql + ' ORDER BY created_at DESC, id DESC'),
                          params).mappings().all()
        if not rows:
            return None
        target = _pick_target(db, rows, login)

    with SessionLocalChat.begin() as db:
        row = db.execute(sql_text(
            'SELECT * FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0 FOR UPDATE'),
            {'i': int(target['id'])}).mappings().first()
        if row is None or row['status'] not in ('pending', 'doing'):
            return None
        old_due = row['due_at']
        if _same_minute(old_due, new_due):
            return {'task_id': int(row['id']), 'changed': False, 'message': None}
        db.execute(sql_text(
            'UPDATE ad_chat.chat_task SET due_at = :d, updated_at = now() WHERE id = :i'),
            {'d': new_due, 'i': int(row['id'])})
        payload = {'source': 'reply',
                   'old_due': old_due.isoformat() if old_due else '',
                   'new_due': new_due.isoformat(), 'text': (text or '').strip()}
        db.execute(sql_text(
            'INSERT INTO ad_chat.chat_task_event '
            '(task_id, action, actor_login, actor_name, from_status, to_status, '
            ' content, payload) '
            "VALUES (:t, 'reassign', :l, :n, :f, :to, :c, CAST(:p AS jsonb))"),
            {'t': int(row['id']), 'l': login, 'n': me.get('name') or '',
             'f': row['status'], 'to': row['status'],
             'c': (text or '').strip(), 'p': json.dumps(payload, ensure_ascii=False)})
        title = row['title'] or ''

    from app.chat import notify

    body = '%s 把「%s」的期限改到了 %s' % (
        me.get('name') or login, title, _fmt_due(new_due))
    msg = None
    try:
        msg = notify.system_once(int(target['id']),
                                 'resched:%s' % new_due.strftime('%Y%m%d%H%M'),
                                 body, notice_type='urge', recipient=login,
                                 title=title)
    except Exception as exc:                          # noqa: BLE001 - 回话失败不回滚改期
        logger.warning('reschedule_notify_failed task=%s: %s', target['id'], exc)
    # P0-3：发起人也要收到私聊回话（按「任务 + 新期限」去重）
    try:
        from app.chat import remind

        creator = (row['creator_login'] or '').strip()
        if creator and creator != login:
            remind.dm_once({'id': int(target['id'])}, body,
                           'rescheddm:%d:%s' % (int(target['id']),
                                                new_due.strftime('%Y%m%d%H%M')),
                           recipient=creator)
    except Exception as exc:                          # noqa: BLE001 - 私聊失败不回滚改期
        logger.warning('reschedule_dm_failed task=%s: %s', target['id'], exc)
    return {'task_id': int(target['id']), 'changed': True, 'message': msg}


# ── P0-1：记忆里的周期偏好 → 任务默认截止 ───────────────────────
# 例：「以后周报都周五下午发」+ 标题含「周报」→ 默认 due = 下一个周五 17:00。
_MEM_WEEK = re.compile(r'(?:本|这|下)?(?:周|星期)[一二三四五六日天]|每(?:个)?周')
_MEM_NOISE = re.compile(
    r'(以后|今后|往后|每次|每周|都|要|请|记得|尽量|统一|一律|把|的|了|吧|'
    r'发我|发给|发|交|提交|完成|之前|以前|前)')

# 只有「这周/本周/下周/月底/尽快」这类糊时间时才让记忆覆盖
_VAGUE_TIME = re.compile(
    r'^(?:本|这|下)(?:个)?(?:周|星期)(?:内|前|之前|以前)?$'
    r'|^(?:本|这|下)(?:个)?月(?:底|末)?(?:前|之前|以前)?$'
    r'|^(?:尽快|马上|立刻|紧急|下班前)$')


def _mem_when(text: str):
    """记忆文本里的「周几 + 几点」；没有周期信息返回 None。"""
    wd = re.search(r'(?:周|星期)([一二三四五六日天])', text)
    if not wd:
        return None
    target = _WEEKDAY[wd.group(1)]
    hour, minute = 18, 0
    m = re.search(r'(\d{1,2})\s*[:：点时](?:\s*(\d{1,2}))?', text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
    elif '上午' in text or '早上' in text:
        hour = 11
    elif '中午' in text:
        hour = 12
    elif '下午' in text:
        hour = 17
    elif '晚上' in text:
        hour = 20
    return target, min(max(hour, 0), 23), min(max(minute, 0), 59)


def _mem_due(target: int, hour: int, minute: int, now) -> str:
    from datetime import timedelta

    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0) \
        + timedelta(days=(target - now.weekday()) % 7)
    if due <= now:
        due += timedelta(days=7)
    return due.isoformat(timespec='seconds')


def _mem_keywords(text: str) -> list[str]:
    t = _MEM_WEEK.sub(' ', text)
    t = re.sub(r'(上午|下午|中午|晚上|早上|下班)', ' ', t)
    t = _MEM_NOISE.sub(' ', t)
    out = []
    for tok in re.split(r'[^\u4e00-\u9fa5A-Za-z0-9]+', t):
        tok = tok.strip()
        if len(tok) >= 2:
            out.append(tok[:8])
    return out


def _vague_time(text: str) -> bool:
    """原话里的时间是不是「本周/下周/月底/尽快」这种不带具体日子的糊时间。"""
    hit = _first(_TIME_PATTERNS, text or '')
    return bool(hit and _VAGUE_TIME.match(hit))


def memory_due(title: str, login: str, now=None) -> dict | None:
    """本人记忆里与这个标题相关的周期偏好 → 默认截止。查不到返回 None。"""
    from datetime import datetime

    from app.chat import memory_store

    try:
        mems = memory_store.list_mine(login, limit=50)
    except Exception as exc:                          # noqa: BLE001 - 记忆不可达不影响识别
        logger.warning('memory_due_lookup_failed: %s', exc)
        return None
    now = now or datetime.now().astimezone()
    for m in mems or []:
        text = str(m.get('text') or '')
        when = _mem_when(text)
        if when is None:
            continue
        hit = next((k for k in _mem_keywords(text) if k and k in (title or '')), None)
        if hit is None:
            continue
        return {'due': _mem_due(*when, now=now), 'memory_id': m.get('id'),
                'text': text, 'keyword': hit}
    return None


_GATE_REASONS = {
    'too_short': '这条消息太短，认不出要做什么',
    'too_long': '这条消息太长，认不出要做什么',
    'chitchat': '这条是闲聊/客套，不是任务',
    'no_work_verb': '没读到要交付的东西（发/交/整理/汇总…），不像任务',
    'no_action': '没读到要做的事，不像任务',
    'no_time_no_request': '没读到时间或明确要求，不像任务',
    'self_doing': '这是「我要做」的自述，不是派给别人的任务',
    'maybe': '像是有事要办，但没说清要谁做什么',
}


def _guard_due(iso: str, now=None) -> tuple[str, str]:
    """防「一生成就逾期」：当天已过 → 顺延到明天同一时刻；更早 → 丢弃并标记。"""
    from datetime import datetime, timedelta

    if not iso:
        return iso, ''
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return iso, ''
    now = now or datetime.now(dt.tzinfo)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=now.tzinfo)
    if dt >= now:
        return iso, ''
    if dt.date() == now.date():
        return (dt + timedelta(days=1)).isoformat(timespec='seconds'), 'shifted'
    return '', 'ambiguous'


def _payload_for(text: str, login: str, name: str, *, force: bool = False,
                 conversation_id: int | None = None) -> dict:
    payload = extract(text, {'login': login, 'name': name,
                             'conversation_id': conversation_id})
    if force:
        payload.pop('is_task', None)          # 人工「转任务」必须生效，听人的
    # P0-1：原话只写了「这周/本周/尽快」这种糊时间（或没写时间）时，
    # 用本人的周期偏好补默认截止；命中会标 due_from_memory。
    if not payload.get('due') or _vague_time(text):
        try:
            hit = memory_due(payload.get('title') or '', login)
        except Exception as exc:                      # noqa: BLE001
            logger.warning('memory_due_failed: %s', exc)
            hit = None
        if hit:
            payload['due'] = hit['due']
            payload['due_from_memory'] = True
            payload['memory_id'] = hit.get('memory_id')
    # W127：截止时间防「一生成就逾期」
    fixed, why = _guard_due(payload.get('due') or '')
    if why == 'shifted':
        payload['due'] = fixed
        payload['due_shifted'] = True
    elif why == 'ambiguous':
        payload['due'] = ''
        payload['due_ambiguous'] = True
    return payload


def _insert_draft(*, payload: dict, message_id: int, conversation_id: int,
                  login: str) -> dict:
    from app.chat.models import Draft
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        draft = Draft(message_id=int(message_id), conversation_id=int(conversation_id),
                      payload=payload, status='pending', created_by=login)
        db.add(draft)
        db.flush()
        return {'id': draft.id, 'message_id': draft.message_id,
                'conversation_id': draft.conversation_id, 'payload': payload,
                'status': draft.status, 'task_id': None,
                'created_by': draft.created_by}


def _model_on() -> bool:
    return bool((os.getenv('CHAT_INTAKE_MODEL') or '').strip())


def maybe_draft(kind: str, text: str, *, message_id: int, conversation_id: int,
                login: str, name: str = '', is_group: bool = False) -> dict | None:
    """消息落库后调用：命中才建草稿，返回草稿 dict；不命中返回 None。失败抛异常给调用方兜。

    W131 三档：task（明确任务话）→ 建；maybe（可能是任务）→ 由模型 is_task 定，
    模型不可用/超时就不建（不猜）；silent（闲聊）→ 不调模型、不建。
    """
    if kind != 'text':
        return None
    if merge_into_recent(text, conversation_id=conversation_id, login=login, name=name):
        return None
    level = gate_level(text, is_group=is_group)
    if level == 'silent':
        return None
    if level == 'maybe' and not _model_on():
        return None                            # 没配模型时，「可能是任务」不猜
    payload = _payload_for(text, login, name, conversation_id=conversation_id)
    if payload.get('is_task') is False:
        return None                            # 模型判定不是任务：不建草稿
    if level == 'maybe' and not payload.get('model_used'):
        return None                            # maybe 档靠模型确认，模型没给结论就不建
    return _insert_draft(payload=payload, message_id=message_id,
                         conversation_id=conversation_id, login=login)


def manual_draft(text: str, *, message_id: int, conversation_id: int, login: str,
                 name: str = '', is_group: bool = False) -> dict:
    """人工「转任务」：跳过判重（人工触发必须生效），但认不出任务要给原因。"""
    level = gate_level(text, is_group=is_group)
    if level == 'silent':
        verdict = group_task_ok(text) if is_group else rule_filter(text or '')
        reason = verdict.get('reason') or 'not_task'
        return {'ok': False, 'reason': reason,
                'message': _GATE_REASONS.get(reason, '认不出这是任务')}
    payload = _payload_for(text, login, name, force=True, conversation_id=conversation_id)
    draft = _insert_draft(payload=payload, message_id=message_id,
                          conversation_id=conversation_id, login=login)
    return {'ok': True, 'reason': 'ok', 'draft': draft}


def warm_model() -> None:
    """W131：启动预热——后台发一次极短请求把模型热起来，避免第一条真实任务冷启降级。"""
    model = (os.getenv('CHAT_INTAKE_MODEL') or '').strip()
    if not model:
        return

    def run():
        try:
            from app.agent import llm

            extra = {'chat_template_kwargs': {'enable_thinking': False}} \
                if _no_thinking() else None
            llm.chat_text([{'role': 'user', 'content': '只回 OK'}], model=model,
                          max_tokens=8, extra_body=extra)
            logger.warning('intake_model_warmed model=%s', model)
        except Exception as exc:                      # noqa: BLE001 - 预热失败不影响启动
            logger.warning('intake_model_warm_failed: %s: %s', type(exc).__name__,
                           str(exc)[:120])

    threading.Thread(target=run, daemon=True, name='intake-warmup').start()
