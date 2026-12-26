# -*- coding: utf-8 -*-
"""意图路由（RUN-01 / 后端设计 §2.1）：`office.intent_rule` 配置驱动。

- `ensure_default_rules()`：8 条内置路由 + 闲聊兜底 + 追问规则（幂等 seed；启动时调用）。
- `route(text, actor, ...)`：关键词权重 + 示例 bigram 相似度 + 槽位抽取；平分看 priority，再按 id；
  显式引用（todo_ref/draft_id）直接走对应模块；缺失槽位返回 `status='ask'` + `missing_slots`；
  没有任何 enabled 规则 → `status='not_configured'`；不匹配且无兜底 → `status='unmatched'`；
  兜底规则命中时 `matched_by='fallback'`（回答里明说没匹配到明确路由）。
- `route_trace` 输出：route_code/intent_code/intent_rule_code/intent_rule_id/confidence/
  matched_by/slots/missing_slots/module/status/rule_version。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

DEFAULT_CODES = (
    'RT-DATA-QUERY', 'RT-DATA-ANALYZE', 'RT-PRESCREEN', 'RT-ALERT', 'RT-WRITING',
    'RT-ACTION', 'RT-TASK', 'RT-KB', 'RT-FOLLOWUP', 'RT-CHAT-SMALLTALK',
    'RT-MEMORY-REMEMBER', 'RT-MEMORY-RECALL',
)

_DEFAULT_RULES = [
    {
        'code': 'RT-MEMORY-RECALL', 'name': '回忆我的记忆', 'intent_code': 'memory.recall',
        'module': 'memory',
        'examples': ['你记得我什么', '你还记得什么', '我的记忆有哪些', '你记住的关于我的事'],
        'keywords': [{'word': '你记得我', 'weight': 6}, {'word': '你还记得', 'weight': 6},
                     {'word': '记得我什么', 'weight': 5}, {'word': '我的记忆', 'weight': 6},
                     {'word': '你记住的', 'weight': 6}, {'word': '记住我什么', 'weight': 5},
                     {'word': '我有哪些记忆', 'weight': 5}, {'word': '有什么记忆', 'weight': 4},
                     {'word': '记忆里', 'weight': 3}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['memory_recall'],
        'priority': 160,
        'config': {},
    },
    {
        'code': 'RT-MEMORY-REMEMBER', 'name': '记住偏好', 'intent_code': 'memory.remember',
        'module': 'memory',
        'examples': ['以后周报都周五下午发', '记住我喜欢先看结论', '以后都先列要点',
                     '记一下：金额按万元', '别忘了周五前提醒我'],
        'keywords': [{'word': '记住', 'weight': 5}, {'word': '记一下', 'weight': 5},
                     {'word': '记下来', 'weight': 4}, {'word': '记下', 'weight': 3},
                     {'word': '别忘了', 'weight': 5}, {'word': '别忘记', 'weight': 4},
                     {'word': '不要忘了', 'weight': 5}, {'word': '以后都', 'weight': 4},
                     {'word': '以后', 'weight': 2}, {'word': '今后', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['memory_write'],
        'priority': 150,
        'config': {'regex': ['以后.*都', '往后.*都'], 'regex_weight': 4},
    },
    {
        'code': 'RT-ACTION', 'name': '业务办理', 'intent_code': 'action.write', 'module': 'action',
        'examples': ['把这个工单改成已处理', '把工单101改成验收完成', '给这笔预算做调剂',
                     '提交预算调剂', '把工单验收完成'],
        'keywords': [{'word': '改成', 'weight': 2}, {'word': '调剂', 'weight': 4},
                     {'word': '提交', 'weight': 1}, {'word': '办理', 'weight': 2},
                     {'word': '验收完成', 'weight': 3}, {'word': '撤回', 'weight': 2}],
        'required_slots': ['action'],
        'slot_spec': {'action_map': {'预算调剂': 'budget.adjustment.submit',
                                     '调剂': 'budget.adjustment.submit',
                                     '工单': 'workorder.update'}},
        'capabilities': ['tool:action_draft_create'],
        'priority': 130,
        'config': {},
    },
    {
        'code': 'RT-TASK', 'name': '任务督办', 'intent_code': 'task.dispatch', 'module': 'task',
        'examples': ['周五前把分析给我', '催一下王建国', '查一下我的待办',
                     '这周有什么逾期的', '把材料交给李强'],
        'keywords': [{'word': '待办', 'weight': 4}, {'word': '逾期', 'weight': 4},
                     {'word': '催', 'weight': 4}, {'word': '周五前', 'weight': 4},
                     {'word': '前把', 'weight': 3}, {'word': '任务', 'weight': 3},
                     {'word': '交给我', 'weight': 2}, {'word': '给我', 'weight': 1},
                     {'word': '安排', 'weight': 2}, {'word': '派', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['task_list', 'task_create', 'task_urge'],
        'priority': 125,
        'config': {},
    },
    {
        'code': 'RT-ALERT', 'name': '智能预警', 'intent_code': 'alert.manage', 'module': 'alert',
        'examples': ['有哪些超预算预警', '查一下预警规则', '看看我的预警', '有什么告警'],
        'keywords': [{'word': '预警', 'weight': 4}, {'word': '告警', 'weight': 4},
                     {'word': '超预算', 'weight': 2}, {'word': '提醒规则', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['alert_list'],
        'priority': 120,
        'config': {},
    },
    {
        'code': 'RT-WRITING', 'name': '智能写作', 'intent_code': 'writing', 'module': 'writing',
        'examples': ['写本周周报', '起草一份通知', '帮我写个周报', '写一份工作总结'],
        'keywords': [{'word': '周报', 'weight': 3}, {'word': '起草', 'weight': 4},
                     {'word': '写', 'weight': 2}, {'word': '通知', 'weight': 3},
                     {'word': '总结', 'weight': 2}, {'word': '报告', 'weight': 2},
                     {'word': '材料', 'weight': 1}, {'word': '文案', 'weight': 3}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['writing'],
        'priority': 112,
        'config': {},
    },
    {
        'code': 'RT-PRESCREEN', 'name': '智能预审', 'intent_code': 'prescreen', 'module': 'prescreen',
        'examples': ['提交前审一下', '这批申报有没有不该批的', '帮我预审一下', '审一下工单101'],
        'keywords': [{'word': '预审', 'weight': 4}, {'word': '审一下', 'weight': 4},
                     {'word': '审核', 'weight': 2}, {'word': '不该批', 'weight': 3},
                     {'word': '该不该批', 'weight': 3}, {'word': '合规', 'weight': 2}],
        'required_slots': ['object_type'],
        'slot_spec': {'object_type_map': {'工单': 'work_order', '预算': 'budget_adjustment',
                                          '申报': 'declaration', '项目': 'project'}},
        'capabilities': ['prescreen'],
        'priority': 115,
        'config': {},
    },
    {
        'code': 'RT-DATA-ANALYZE', 'name': '智能分析', 'intent_code': 'data.analysis', 'module': 'analysis',
        'examples': ['这个月预算为什么超了', '哪个所最慢', '分析一下原因', '对比一下各所'],
        'keywords': [{'word': '为什么', 'weight': 3}, {'word': '原因', 'weight': 3},
                     {'word': '分析', 'weight': 2}, {'word': '对比', 'weight': 3},
                     {'word': '趋势', 'weight': 3}, {'word': '最慢', 'weight': 3},
                     {'word': '最快', 'weight': 3}, {'word': '超支', 'weight': 2},
                     {'word': '超了', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['metric_query', 'analysis'],
        'priority': 108,
        'config': {},
    },
    {
        'code': 'RT-DATA-QUERY', 'name': '智能问数', 'intent_code': 'data.query', 'module': 'data',
        'examples': ['本月预算执行多少', '查一下预算执行率', '2026年预算执行情况',
                     '三河村1台区状态7工单', '统计一下数量'],
        'keywords': [{'word': '查', 'weight': 2}, {'word': '查询', 'weight': 2},
                     {'word': '多少', 'weight': 2}, {'word': '执行', 'weight': 1},
                     {'word': '数据', 'weight': 2}, {'word': '统计', 'weight': 2},
                     {'word': '情况', 'weight': 1}, {'word': '台账', 'weight': 2},
                     {'word': '数量', 'weight': 2}, {'word': '金额', 'weight': 2},
                     {'word': '工单', 'weight': 1}, {'word': '状态', 'weight': 1}],
        'required_slots': ['metric'],
        'slot_spec': {'metric_source': 'published'},
        'capabilities': ['metric_query'],
        'priority': 105,
        'config': {},
    },
    {
        'code': 'RT-KB', 'name': '知识问答', 'intent_code': 'kb.ask', 'module': 'kb',
        'examples': ['设备验收要哪些材料', '流程是什么', '制度怎么规定的', '查一下文件',
                     '报销标准是什么'],
        'keywords': [{'word': '制度', 'weight': 3}, {'word': '流程', 'weight': 2},
                     {'word': '规定', 'weight': 2}, {'word': '材料', 'weight': 2},
                     {'word': '办法', 'weight': 2}, {'word': '标准', 'weight': 2},
                     {'word': '要求', 'weight': 1}, {'word': '模板', 'weight': 2},
                     {'word': '依据', 'weight': 2}, {'word': '怎么做', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': ['kb_search'],
        'priority': 102,
        'config': {},
    },
    {
        'code': 'RT-FOLLOWUP', 'name': '追问上一轮', 'intent_code': 'followup', 'module': '',
        'examples': ['那上个月呢', '再查一下', '还有呢', '换个时间', '那预算呢'],
        'keywords': [{'word': '那', 'weight': 1}, {'word': '呢', 'weight': 1},
                     {'word': '再查', 'weight': 2}, {'word': '还有', 'weight': 1},
                     {'word': '换个', 'weight': 2}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': [],
        'priority': 6,
        'config': {'followup': True},
    },
    {
        'code': 'RT-CHAT-SMALLTALK', 'name': '闲聊兜底', 'intent_code': 'chat.smalltalk',
        'module': 'chat',
        'examples': ['你好', '谢谢', '在吗', '今天天气怎么样'],
        'keywords': [{'word': '你好', 'weight': 2}, {'word': '您好', 'weight': 2},
                     {'word': '谢谢', 'weight': 2}, {'word': '在吗', 'weight': 2},
                     {'word': '早上好', 'weight': 2}, {'word': '下午好', 'weight': 2},
                     {'word': '晚上好', 'weight': 2}, {'word': '天气', 'weight': 2},
                     {'word': '哈哈', 'weight': 1}],
        'required_slots': [],
        'slot_spec': {},
        'capabilities': [],
        'priority': 10,
        'config': {'fallback': True},
    },
]


def ensure_default_rules() -> int:
    """幂等 seed 默认路由（ON CONFLICT (code) DO NOTHING，不覆盖管理员改动）。"""
    n = 0
    try:
        with chat_engine.begin() as conn:
            for r in _DEFAULT_RULES:
                new_id = conn.execute(text("""
                    INSERT INTO office.intent_rule
                        (code, name, intent_code, module, examples, keywords, required_slots,
                         slot_spec, capabilities, priority, enabled, config, version_no,
                         updated_by)
                    VALUES (:code, :name, :ic, :m, CAST(:ex AS jsonb), CAST(:kw AS jsonb),
                            CAST(:rs AS jsonb), CAST(:ss AS jsonb), CAST(:cap AS jsonb),
                            :pri, 1, CAST(:cfg AS jsonb), 1, 'seed')
                    ON CONFLICT (code) DO NOTHING
                    RETURNING id"""), {
                    'code': r['code'], 'name': r['name'], 'ic': r['intent_code'],
                    'm': r['module'], 'ex': json.dumps(r['examples'], ensure_ascii=False),
                    'kw': json.dumps(r['keywords'], ensure_ascii=False),
                    'rs': json.dumps(r['required_slots'], ensure_ascii=False),
                    'ss': json.dumps(r['slot_spec'], ensure_ascii=False),
                    'cap': json.dumps(r['capabilities'], ensure_ascii=False),
                    'pri': r['priority'],
                    'cfg': json.dumps(r['config'], ensure_ascii=False),
                }).scalar()
                if new_id is not None:
                    n += 1
    except Exception as exc:                            # noqa: BLE001 - 表不可用不挡启动
        logger.warning('office intent default seed failed: %s', exc)
        return 0
    return n


def _norm(s) -> str:
    t = str(s or '').lower()
    return re.sub(r'[\s　，。、；：,.!！?？;:"“”\'‘’（）()\[\]【】—\-_/\\]+', '', t)


def _bigrams(s: str) -> set[str]:
    s = _norm(s)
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


def _rows() -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, code, name, intent_code, module, examples, keywords, required_slots,
                   slot_spec, capabilities, priority, enabled, config, version_no
            FROM office.intent_rule WHERE enabled = 1
            ORDER BY priority DESC, id""")).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        for k in ('examples', 'keywords', 'required_slots', 'slot_spec', 'capabilities', 'config'):
            v = d.get(k)
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except ValueError:
                    v = [] if k != 'config' and k != 'slot_spec' else {}
            d[k] = v
        out.append(d)
    return out


def _published_metrics(actor) -> list[dict]:
    try:
        from app.office import semantic

        return list(semantic.list_metrics(actor) or [])
    except Exception:                                   # noqa: BLE001
        return []


def _extract_metric(rule: dict, text_norm: str, actor) -> tuple[str, str]:
    """返回 (code, 显示名)；找不到 ('' , '')。来源：已发布指标 code/name/synonyms。"""
    spec = rule.get('slot_spec') or {}
    metrics = []
    if isinstance(spec.get('metrics'), list):
        metrics = [m for m in spec['metrics'] if isinstance(m, dict)]
    else:
        metrics = _published_metrics(actor)
    best = None
    for m in metrics:
        code = str(m.get('code') or '').strip()
        name = str(m.get('name') or '').strip()
        names = [code, name] + [str(x) for x in (m.get('synonyms') or []) if x]
        for cand in names:
            c = _norm(cand)
            if not c:
                continue
            if c in text_norm:
                key = len(c)
                if best is None or key > best[0]:
                    best = (key, code, name or code)
    if best:
        return best[1], best[2]
    return '', ''


_TIME_PATTERNS = (
    re.compile(r'(20\d{2})\s*[-/]\s*(\d{1,2})'),
    re.compile(r'(20\d{2})\s*年\s*(\d{1,2})\s*月'),
    re.compile(r'(20\d{2})\s*年'),
    re.compile(r'(Q[1-4])'),
)


def _extract_time(text: str) -> str:
    t = str(text or '')
    for rx in _TIME_PATTERNS:
        m = rx.search(t)
        if m:
            if rx is _TIME_PATTERNS[0]:
                return '%s-%02d' % (m.group(1), int(m.group(2)))
            if rx is _TIME_PATTERNS[1]:
                return '%s-%02d' % (m.group(1), int(m.group(2)))
            if rx is _TIME_PATTERNS[2]:
                return m.group(1)
            return m.group(1)
    now = datetime.now()
    if '上个月' in t or '上月' in t:
        y, m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
        return '%04d-%02d' % (y, m)
    if '本月' in t or '这个月' in t:
        return '%04d-%02d' % (now.year, now.month)
    if '今年' in t or '本年' in t:
        return '%04d' % now.year
    if '去年' in t:
        return '%04d' % (now.year - 1)
    return ''


def _extract_action(rule: dict, text: str) -> str:
    spec = rule.get('slot_spec') or {}
    amap = spec.get('action_map')
    if not isinstance(amap, dict) or not amap:
        amap = {'预算调剂': 'budget.adjustment.submit', '调剂': 'budget.adjustment.submit',
                '工单': 'workorder.update'}
    hit = ''
    for word in sorted(amap, key=len, reverse=True):
        if word and word in text:
            hit = str(amap[word] or '')
            break
    return hit


def _extract_object_type(rule: dict, text: str) -> str:
    spec = rule.get('slot_spec') or {}
    omap = spec.get('object_type_map')
    if not isinstance(omap, dict) or not omap:
        omap = {'工单': 'work_order', '预算': 'budget_adjustment',
                '申报': 'declaration', '项目': 'project'}
    for word in sorted(omap, key=len, reverse=True):
        if word and word in text:
            return str(omap[word] or '')
    return ''


_OBJECT_ID_RE = re.compile(
    r'(?:工单|预算单|项目|申报|#|id\s*[=:：]?)\s*[#:=：]?\s*(\d{1,12})', re.I)
_STATUS_WORDS = {
    # 真实可提交目标枚举：3 审核通过待施工 / 6 施工中 / 7 施工完成待验收 / 10 验收完成
    '验收完成': 10, '验收通过': 10, '已完成': 10, '已处理': 10, '处理完成': 10,
    '施工完成': 7, '已完工': 7, '完工': 7, '待验收': 7,
    '施工中': 6, '处理中': 6,
    '审核通过': 3, '待施工': 3, '待处理': 3, '未处理': 3, '未施工': 3,
    '完成': 10,
}


def extract_slots(rule: dict, text: str, actor) -> dict:
    t = str(text or '')
    tn = _norm(t)
    slots: dict = {}
    required = [str(x) for x in (rule.get('required_slots') or [])]
    spec = rule.get('slot_spec') or {}
    wants_metric = 'metric' in required or bool(spec.get('metrics')) or \
        str(rule.get('intent_code') or '') == 'data.query'
    if wants_metric:
        code, name = _extract_metric(rule, tn, actor)
        if code:
            slots['metric_code'] = code
            slots['metric'] = name
    period = _extract_time(t)
    if period:
        slots['time'] = period
    action = _extract_action(rule, t) if ('action' in required or '工单' in t or '调剂' in t) else ''
    if action:
        slots['action'] = action
    otype = _extract_object_type(rule, t) if ('object_type' in required or '工单' in t or '申报' in t) else ''
    if otype:
        slots['object_type'] = otype
    m = _OBJECT_ID_RE.search(t)
    if m:
        slots['object_id'] = m.group(1)
    for word, status in _STATUS_WORDS.items():
        if word in t:
            slots['work_status'] = status
            break
    try:
        from app.chat import intake

        due = intake._due_iso(t)
        if due:
            slots['due'] = due
    except Exception:                                   # noqa: BLE001
        pass
    m = re.search(r'催(?:一下|一催)?\s*([\u4e00-\u9fa5]{2,4})', t)
    if m:
        slots['owner_name'] = m.group(1)
    if str(rule.get('module') or '') == 'writing' or \
            str(rule.get('intent_code') or '') == 'writing':
        try:
            from app.office.modules.writing import resolve_template

            tpl = resolve_template({}, t)
            if tpl:
                slots['template_code'] = tpl
                slots['doc_type'] = tpl
        except Exception:                               # noqa: BLE001
            pass
    return slots


def _slots_for(rule: dict, text: str, actor) -> tuple[dict, list[str]]:
    slots = extract_slots(rule, text, actor)
    missing = [s for s in (rule.get('required_slots') or []) if not slots.get(s)]
    return slots, missing


def _result(rule: dict | None, *, status: str, slots: dict, missing: list[str],
            confidence: float, matched_by: str, text: str = '') -> dict:
    rule = rule or {}
    ic = str(rule.get('intent_code') or '')
    return {
        'status': status,
        'route_code': ic,
        'intent_code': ic,
        'intent_rule_code': str(rule.get('code') or ''),
        'intent_rule_id': int(rule['id']) if rule.get('id') is not None else None,
        'intent_rule_name': str(rule.get('name') or ''),
        'confidence': float(round(confidence, 3)),
        'matched_by': matched_by,
        'slots': slots or {},
        'missing_slots': list(missing or []),
        'module': str(rule.get('module') or ''),
        'capabilities': list(rule.get('capabilities') or []),
        'priority': int(rule.get('priority') or 0),
        'rule_version': int(rule.get('version_no') or 1),
        'text': (text or '')[:500],
    }


def route(text: str, actor, *, todo_ref=None, draft_id=None,
          previous_route: dict | None = None) -> dict:
    """一句话 → 路由结果（含 route_code/intent_rule_code/confidence/missing_slots）。"""
    t = str(text or '').strip()
    # 确定性覆盖：显式引用
    if todo_ref:
        return {
            'status': 'matched', 'route_code': 'task.dispatch', 'intent_code': 'task.dispatch',
            'intent_rule_code': '', 'intent_rule_id': None, 'intent_rule_name': '显式待办引用',
            'confidence': 1.0, 'matched_by': 'explicit', 'slots': {'todo_ref': str(todo_ref)},
            'missing_slots': [], 'module': 'task', 'capabilities': ['task_list'],
            'priority': 0, 'rule_version': 0, 'text': t[:500],
        }
    if draft_id:
        return {
            'status': 'matched', 'route_code': 'action.write', 'intent_code': 'action.write',
            'intent_rule_code': '', 'intent_rule_id': None, 'intent_rule_name': '显式草稿回调',
            'confidence': 1.0, 'matched_by': 'explicit', 'slots': {'draft_id': str(draft_id)},
            'missing_slots': [], 'module': 'action', 'capabilities': ['action_draft_create'],
            'priority': 0, 'rule_version': 0, 'text': t[:500],
        }
    rules = _rows()
    if not rules:
        return {
            'status': 'not_configured', 'route_code': '', 'intent_code': '',
            'intent_rule_code': '', 'intent_rule_id': None, 'confidence': 0.0,
            'matched_by': 'none', 'slots': {}, 'missing_slots': [], 'module': '',
            'capabilities': [], 'priority': 0, 'rule_version': 0, 'text': t[:500],
            'message': '未配置指令路由规则',
        }
    tn = _norm(t)
    scored = []
    for r in rules:
        kw = sum(float(x.get('weight') or 1) for x in (r.get('keywords') or [])
                 if isinstance(x, dict) and x.get('word')
                 and _norm(x['word']) in tn)
        sim = max([_overlap(t, str(e)) for e in (r.get('examples') or [])] or [0.0])
        rcfg = r.get('config') or {}
        rx_boost = 0.0
        for pat in (rcfg.get('regex') or []):
            try:
                if re.search(str(pat), t):
                    rx_boost = max(rx_boost, float(rcfg.get('regex_weight') or 4.0))
            except re.error:
                continue
        score = kw + sim * 4.0 + rx_boost
        if kw > 0 or sim >= 0.34 or rx_boost > 0:
            conf = min(0.99, 0.35 + kw * 0.10 + sim * 0.55 + rx_boost * 0.05)
            scored.append((score, int(r.get('priority') or 0), int(r.get('id') or 0), conf, r))
    if not scored:
        fallback = next((r for r in rules if (r.get('config') or {}).get('fallback')), None)
        if fallback is not None:
            slots, missing = _slots_for(fallback, t, actor)
            res = _result(fallback, status='fallback', slots=slots, missing=missing,
                          confidence=0.0, matched_by='fallback', text=t)
            res['message'] = '没有匹配到明确路由'
            return res
        return {
            'status': 'unmatched', 'route_code': '', 'intent_code': '',
            'intent_rule_code': '', 'intent_rule_id': None, 'confidence': 0.0,
            'matched_by': 'none', 'slots': {}, 'missing_slots': [], 'module': '',
            'capabilities': [], 'priority': 0, 'rule_version': 0, 'text': t[:500],
            'message': '没有匹配到可用的指令路由',
        }
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    _score, _pri, _id, conf, rule = scored[0]
    cfg = rule.get('config') or {}
    if cfg.get('followup'):
        if previous_route and previous_route.get('intent_code') and \
                previous_route.get('intent_code') != 'followup':
            prev_code = previous_route.get('intent_rule_code')
            prev_rule = next((r for r in rules if r.get('code') == prev_code), None)
            base_slots = dict(previous_route.get('slots') or {})
            slots = dict(base_slots)
            if prev_rule is not None:
                slots.update(extract_slots(prev_rule, t, actor))
                missing = [s for s in (prev_rule.get('required_slots') or []) if not slots.get(s)]
            else:
                missing = []
            res = _result(prev_rule, status='matched' if not missing else 'ask', slots=slots,
                          missing=missing, confidence=float(previous_route.get('confidence') or 0.8),
                          matched_by='followup', text=t)
            res['followup_of'] = previous_route.get('intent_rule_code') or ''
            res['intent_code'] = previous_route.get('intent_code') or ''
            res['route_code'] = res['intent_code']
            res['module'] = previous_route.get('module') or ''
            return res
        slots, missing = _slots_for(rule, t, actor)
        res = _result(rule, status='ask', slots=slots, missing=missing or ['context'],
                      confidence=conf, matched_by='rule', text=t)
        res['message'] = '没有上一轮可追问的上下文'
        return res
    slots, missing = _slots_for(rule, t, actor)
    status = 'ask' if missing else 'matched'
    res = _result(rule, status=status, slots=slots, missing=missing,
                  confidence=conf, matched_by='rule', text=t)
    if missing:
        res['message'] = '缺少槽位：' + '、'.join(missing)
    return res
