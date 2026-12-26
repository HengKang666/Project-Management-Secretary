# -*- coding: utf-8 -*-
"""记忆：会话内笔记、跨会话偏好/事实。只存摘要，不自动全量注入。

阶段 2（W139）：偏好写入槽位化 + 冲突状态机。
- 偏好固定 7 个槽位：称呼 / 汇报风格 / 时间口径 / 格式偏好 / 常用对象 / 底线 / 其他；
  fact / artifact 不占槽位（slot 为空），仍按 kind+text 精确去重。
- 同一槽位写入「同一件事」的新值时：新值插一行 active，旧行置 superseded 并记
  superseded_by 指向新行；旧行保留不删，注入/默认列表只取 active。
- 「同一件事」判定：先去掉时间词与口头词得到内容键；两键相同或 2-gram 重叠度 ≥
  SIM_THRESHOLD 视为同一件事。称呼槽位只有一个值，直接覆盖。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.agent import db


MAX_TEXT = 500

SLOTS = ('称呼', '汇报风格', '时间口径', '格式偏好', '常用对象', '底线', '其他')
DEFAULT_SLOT = '其他'

# ── W140：注入排序与使用反馈 ─────────────────────────────────────────
# score = 0.5×相关性 + 0.3×重要度 + 0.2×新近（research §3）；90 天未使用再乘 0.5（§4，降权不删）
RANK_W_RELEVANCE = 0.5
RANK_W_IMPORTANCE = 0.3
RANK_W_RECENCY = 0.2
RECENCY_HALF_LIFE_DAYS = 30.0
UNUSED_DAYS = 90
UNUSED_PENALTY = 0.5
# 重要度按 kind/slot 给权重：底线/禁用 1.0、称呼 0.3（research §3 的分档）
KIND_IMPORTANCE = {'preference': 0.5, 'fact': 0.5, 'artifact': 0.4}
SLOT_IMPORTANCE = {
    '底线': 1.0, '时间口径': 0.8, '常用对象': 0.7, '格式偏好': 0.7,
    '汇报风格': 0.6, '其他': 0.5, '称呼': 0.3,
}

# 2-gram 重叠度（交集 / 较小集合）阈值。0.8 的取舍：
# - 换说法往往只差口头词/动词（「周报周五发」vs「周报记得周五给我」→ 内容键「周报发」vs「周报」），
#   重叠 1.0 会被判为同一件事；
# - 不同对象（周报 vs 月报、预算周报 vs 预算月报）内容键重叠 0～0.75，不会被误合并；
# - 阈值只用于同一槽位内的偏好，fact/artifact 不参与。
SIM_THRESHOLD = 0.8

# 时间表达（先摘掉，剩下的才是「管什么对象」）
_TIME_RE = re.compile(
    r'(?:每(?:个)?)?(?:周|星期|礼拜)[一二三四五六日天]'
    r'|每(?:个)?(?:天|日|周|月|年|季度|季)'
    r'|上午|下午|晚上|早上|中午|凌晨|傍晚|半夜'
    r'|[0-9零一二三四五六七八九十两]{1,2}\s*[点时](?:\s*[0-9零一二三四五六七八九十]{1,2}\s*分?)?'
    r'|月底|月初|月中|月末|年初|年底|年末|年中|季末|季初|季度末|季度初'
    r'|当天|当日|次日|隔天|之前|以前|以内|截止|到期日|到期')
# 口头词/结构词（不影响「说的是哪件事」）
_FILLER_RE = re.compile(
    r'以后|今后|往后|每次|记得|别忘了|别忘|请|麻烦|帮我|给我|发我|给我发|你|我|'
    r'都|也|一律|统一|固定|平时|一般|通常|改成|改为|改到|换成|换到|调到|调成|'
    r'不要|不用|别|不能|不许|不准|禁止|不得|千万|一定|务必|按|按照|以|就|还是|'
    r'的时候|时候|的|了|吧|啊|呢|吗|把|在|和|跟|与|及|每')
_PUNCT_RE = re.compile(r'[\s，。、；：,.!！?？;:()（）\[\]【】"“”\'‘’—\-_/\\]+')

_SLOT_RULES = (
    ('称呼', re.compile(r'叫我|喊我|称呼我|称呼(?:为|是)|叫我名字|直呼')),
    ('时间口径', _TIME_RE),
    ('格式偏好', re.compile(
        r'格式|模板|排版|字数|页数|篇幅|表格|标题|字体|字号|单位|小数|万元|千元|百分比|%|'
        r'编号|分点|列表|[Mm]arkdown|Excel|excel|PPT|ppt|Word|word')),
    ('汇报风格', re.compile(
        r'风格|汇报|结论|细节|语气|口吻|正式|口语|书面|简洁|简短|详细|感叹号|形容词|先.{0,6}后')),
    ('底线', re.compile(
        r'别(?:在|用|把|发|说|提|写|问|给|让|跟|再|忘|动|太)|不要|不许|禁止|不能|不准|不得|切忌|千万|勿')),
    ('常用对象', re.compile(r'发给|交给|转给|抄送|传给|对接|联系|负责|窗口|联系人|找')),
)


def classify_slot(text: str) -> str:
    """按正文给偏好选槽位；认不出来落「其他」。"""
    t = str(text or '')
    for slot, rx in _SLOT_RULES:
        if rx.search(t):
            return slot
    return DEFAULT_SLOT


def normalize_slot(slot) -> str | None:
    s = str(slot or '').strip()
    return s if s in SLOTS else None


def content_key(text: str) -> str:
    """内容键：去掉时间词、口头词、标点后剩下的「管什么」。"""
    s = _TIME_RE.sub('', str(text or ''))
    s = _FILLER_RE.sub('', s)
    return _PUNCT_RE.sub('', s)


def _bigrams(s: str) -> set:
    s = _PUNCT_RE.sub('', s or '')
    if not s:
        return set()
    if len(s) == 1:
        return {s}
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _overlap(a: str, b: str) -> float:
    A, B = _bigrams(a), _bigrams(b)
    if not A or not B:
        return 0.0
    return len(A & B) / float(min(len(A), len(B)))


def same_point(new_text: str, old_text: str, slot: str) -> bool:
    """新的这条是不是在说同一件事（同一件事 → 覆盖旧值）。"""
    if slot == '称呼':
        return True
    ka, kb = content_key(new_text), content_key(old_text)
    if ka and kb:
        return ka == kb or _overlap(ka, kb) >= SIM_THRESHOLD
    return _overlap(ka or str(new_text or ''), kb or str(old_text or '')) >= SIM_THRESHOLD


def remember(user_id: int, kind: str, text: str, slot: str | None = None, *,
             source: str = '', source_ref: str = '') -> dict:
    """写一条长期记忆：正文截到 500 字。

    preference 按槽位归并：同一槽位同一件事只保留 1 条 active，旧值置 superseded；
    不同对象（如周报/月报）同在「时间口径」但内容键不同，各自保留。
    `source/source_ref` 记录写入来源（tool/user/page/feedback/import 等；空串=历史/未标注）；
    去重命中时不改已有行的来源，避免覆盖最初写入者。
    """
    text = (text or '').strip()[:MAX_TEXT]
    if not text:
        return {'ok': False, 'error': '要记的内容是空的'}
    kind = (kind or 'fact').strip().lower()
    if kind not in ('preference', 'fact', 'artifact'):
        kind = 'fact'
    source = str(source or '')[:32]
    source_ref = str(source_ref or '')[:500]
    from app.chat import memory_store

    memory_store.ensure_schema()
    if kind != 'preference':
        hit = db.one("select id from qa.agent_memory where user_id=%s and kind=%s and text=%s "
                     "and status='active' order by id limit 1", (user_id, kind, text))
        if hit:
            return {'ok': True, 'deduped': True, 'id': int(hit['id'])}
        row = db.one('insert into qa.agent_memory '
                     '(user_id, kind, text, slot, status, source, source_ref) '
                     'values (%s, %s, %s, null, %s, %s, %s) returning id',
                     (user_id, kind, text, 'active', source, source_ref))
        return {'ok': True, 'id': int((row or {}).get('id') or 0), 'slot': None,
                'source': source, 'source_ref': source_ref}
    slot = normalize_slot(slot) or classify_slot(text)
    hit = db.one("select id from qa.agent_memory where user_id=%s and kind='preference' "
                 "and text=%s and status='active' order by id limit 1", (user_id, text))
    if hit:
        return {'ok': True, 'deduped': True, 'id': int(hit['id']), 'slot': slot}
    rows = db.query(
        "select id, text from qa.agent_memory where user_id=%s and kind='preference' "
        "and status='active' and (slot=%s or slot is null) order by id desc",
        (user_id, slot))
    old_ids = [int(r['id']) for r in (rows or [])
               if same_point(text, str(r.get('text') or ''), slot)]
    row = db.one('insert into qa.agent_memory '
                 '(user_id, kind, text, slot, status, source, source_ref) '
                 'values (%s, %s, %s, %s, %s, %s, %s) returning id',
                 (user_id, 'preference', text, slot, 'active', source, source_ref))
    new_id = int((row or {}).get('id') or 0)
    if old_ids and new_id:
        db.execute("update qa.agent_memory set status='superseded', superseded_by=%s "
                   "where user_id=%s and id = any(%s)", (new_id, user_id, old_ids))
    return {'ok': True, 'id': new_id, 'slot': slot, 'superseded': old_ids,
            'source': source, 'source_ref': source_ref}


def recall(user_id: int, query: str, top_k: int = 5, include_history: bool = False) -> list[dict]:
    """按关键词找回记忆；默认只回 active，include_history=True 连历史（superseded）一起回。

    返回的条目算一次「命中」：usage_count+1、last_used_at/updated_at 记现在（W140 使用反馈）。
    """
    from app.chat import memory_store

    memory_store.ensure_schema()
    q = (query or '').strip()
    cond = '' if include_history else " and status='active'"
    cols = ('id, kind, text, slot, status, superseded_by, usage_count, last_used_at, '
            'created_at, updated_at')
    if not q:
        rows = db.query('select ' + cols + ' from qa.agent_memory where user_id=%s' + cond +
                        ' order by id desc limit %s', (user_id, top_k))
    else:
        rows = db.query(
            'select ' + cols + ' from qa.agent_memory where user_id=%s and text ilike %s' + cond +
            ' order by id desc limit %s', (user_id, '%' + q + '%', top_k))
    if rows:
        mark_used(user_id, [r['id'] for r in rows])
    return rows


def about(user_id: int, limit: int = 5) -> str:
    """「关于我」：只放 active 偏好，最多几行。"""
    from app.chat import memory_store

    memory_store.ensure_schema()
    rows = db.query(
        "select text from qa.agent_memory where user_id=%s and kind='preference' "
        "and status='active' order by id desc limit %s", (user_id, limit))
    return '\n'.join('- ' + r['text'][:200] for r in rows)


# ── W140：注入排序与使用反馈 ─────────────────────────────────────────


def _iso(v):
    if v is None:
        return None
    return v.isoformat() if hasattr(v, 'isoformat') else str(v)


def _ts(v):
    """把 psycopg 取出的 timestamptz 规整成带时区的 datetime（兼容 str / None）。"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def relevance(text: str, query: str) -> float:
    """相关性（0~1）：query 的 2-gram 有多少落在记忆正文里。不调模型。"""
    qb = _bigrams(query)
    if not qb:
        return 0.0
    tb = _bigrams(text)
    if not tb:
        return 0.0
    return len(qb & tb) / float(len(qb))


def importance(kind: str, slot: str | None) -> float:
    """重要度：偏好按槽位分档（底线 1.0、称呼 0.3），fact/artifact 按 kind。"""
    k = (kind or '').strip().lower()
    if k == 'preference':
        return SLOT_IMPORTANCE.get(slot or DEFAULT_SLOT, SLOT_IMPORTANCE[DEFAULT_SLOT])
    return KIND_IMPORTANCE.get(k, 0.5)


def recency(updated_at, now=None) -> float:
    """新近（0~1）：updated_at 的 30 天半衰期指数衰减。"""
    ts = _ts(updated_at)
    if ts is None:
        return 0.0
    now = now or datetime.now(timezone.utc)
    age = max(0.0, (now - ts).total_seconds() / 86400.0)
    return 0.5 ** (age / RECENCY_HALF_LIFE_DAYS)


def unused_decay(last_used_at, anchor, now=None) -> float:
    """90 天没被用过 → 排序乘 0.5（降权不删）；从未用过的按 anchor（updated_at/created_at）算。"""
    base = _ts(last_used_at) or _ts(anchor)
    if base is None:
        return 1.0
    now = now or datetime.now(timezone.utc)
    days = (now - base).total_seconds() / 86400.0
    return UNUSED_PENALTY if days > UNUSED_DAYS else 1.0


def mark_used(user_id: int, memory_ids, now=None) -> int:
    """使用反馈：命中的记忆 usage_count+1、last_used_at/updated_at 记现在；返回更新行数。"""
    ids = [int(x) for x in (memory_ids or []) if x]
    if not ids:
        return 0
    from app.chat import memory_store

    memory_store.ensure_schema()
    rows = db.query(
        'update qa.agent_memory set usage_count = coalesce(usage_count, 0) + 1, '
        'last_used_at = now(), updated_at = now() '
        'where user_id=%s and id = any(%s) returning id', (user_id, ids))
    return len(rows or [])


def rank_for_context(user_id: int, query: str = '', limit: int = 5, touch: bool = True,
                     kinds=None) -> list[dict]:
    """每轮注入用的记忆排序（W140）。

    只取 active；score = (0.5×相关性 + 0.3×重要度 + 0.2×新近) × 90 天未使用降权(0.5)：
    - 相关性：query 的 2-gram 落在记忆正文的比例（0~1，不调模型）；
    - 重要度：底线 1.0 / 时间口径 0.8 / 常用对象·格式偏好 0.7 / 汇报风格 0.6 / 其他 0.5 / 称呼 0.3；
    - 新近：updated_at 的 30 天半衰期衰减；
    - 90 天未使用（last_used_at 为空时按 updated_at/created_at）乘 0.5，但不删除、列表仍可见。
    touch=True（默认）时把返回的条目记一次使用（usage_count+1、last_used_at/updated_at=now）。
    kinds 可选：只取某几类（如 ('preference',)），不传则 fact/artifact 也一起参与排序。
    """
    from app.chat import memory_store

    memory_store.ensure_schema()
    uid = int(user_id or 0)
    if not uid:
        return []
    n = max(1, min(int(limit or 5), 50))
    rows = db.query(
        "select id, kind, text, slot, status, usage_count, last_used_at, created_at, updated_at "
        "from qa.agent_memory where user_id=%s and status='active'", (uid,))
    if kinds:
        wanted = {str(k).strip().lower() for k in kinds}
        rows = [r for r in (rows or []) if str(r.get('kind') or '').lower() in wanted]
    now = datetime.now(timezone.utc)
    scored = []
    for r in rows or []:
        kind = r.get('kind') or 'fact'
        slot = r.get('slot')
        text = str(r.get('text') or '')
        rel = relevance(text, query)
        imp = importance(kind, slot)
        anchor = r.get('updated_at') or r.get('created_at')
        rec = recency(anchor, now)
        dec = unused_decay(r.get('last_used_at'), anchor, now)
        score = (RANK_W_RELEVANCE * rel + RANK_W_IMPORTANCE * imp +
                 RANK_W_RECENCY * rec) * dec
        scored.append({
            'id': int(r['id']), 'kind': kind, 'type': kind, 'text': text, 'slot': slot,
            'score': round(score, 4), 'relevance': round(rel, 4),
            'importance': round(imp, 4), 'recency': round(rec, 4),
            'unused_decay': dec,
            'usage_count': int(r.get('usage_count') or 0),
            'last_used_at': _iso(r.get('last_used_at')),
            'updated_at': _iso(r.get('updated_at')),
        })
    scored.sort(key=lambda x: (x['score'], x['id']), reverse=True)
    top = scored[:n]
    if touch and top:
        mark_used(uid, [x['id'] for x in top])
    return top


def save_note(session_id: str, key: str, body: str) -> dict:
    key = (key or '').strip()[:40]
    if not key:
        return {'ok': False, 'error': 'key 不能空'}
    db.execute(
        'insert into qa.agent_note (session_id, key, body) values (%s, %s, %s) '
        'on conflict (session_id, key) do update set body=excluded.body, updated_at=now()',
        (session_id, key, body or ''))
    return {'ok': True}


def read_note(session_id: str, key: str) -> dict:
    row = db.one('select key, body, updated_at from qa.agent_note '
                 'where session_id=%s and key=%s', (session_id, key))
    return row or {'ok': False, 'error': '没有这条笔记'}
