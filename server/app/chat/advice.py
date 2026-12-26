# -*- coding: utf-8 -*-
"""任务执行建议（advice）：一句话任务该怎么做。

结构固定（方案 §2.2）：
    {"steps": [...], "basis": [...], "risks": [...], "missing": [...]}

- 有模型通道就走 `app/agent/llm.chat_text`（online/local），**1.6s 硬超时**；
- 模型不可用、超时、返回不合法 → 规则模板兜底，模板 steps 以「按模板建议」开头，
  basis 引用原话片段，能一眼看出不是模型生成的；
- `generate()` 永不抛异常（除内存类错误），失败一律降级，绝不阻断任务识别。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

# 硬超时：必须 < 2s，保证「确认条 2 秒内出现」不被模型拖住
TIMEOUT_SECONDS = 1.2
# 知识库出处回填的硬超时：检索失败/慢不能把建议拖过 3s
KB_TIMEOUT_SECONDS = 1.0
COOLDOWN_SECONDS = 30.0
_BREAKER = {'until': 0.0}
KEYS = ('steps', 'basis', 'risks', 'missing')

_PROMPT = (
    '你是企业里的任务执行助理。根据下面这句话，给出「这件事该怎么做」的执行建议。\n'
    '只输出 JSON，不要解释，结构固定：\n'
    '{"steps": ["3-5 步，每步一句动宾短句"], "basis": ["2-3 条依据：引用原话里的时间/口径/对象"], '
    '"risks": ["1-3 条可能卡住的点"], "missing": ["0-3 条还缺的材料/信息，没有就空数组"]}\n'
    '要求：结合原话里的具体时间、口径、对象，不要编造原话没提的事实。\n'
    '任务原话：'
)


def _clip(text: str, n: int) -> str:
    t = (text or '').strip().replace('\n', ' ')
    return t if len(t) <= n else t[:n] + '…'


def _breaker_open() -> bool:
    return time.monotonic() < _BREAKER['until']


def _model_available() -> bool:
    """mock 通道没有真实模型；端点没配也不硬调。"""
    from app.core.config import settings

    if (settings.model_channel or '').lower() == 'mock':
        return False
    try:
        from app.agent import config as agent_cfg

        base, _key, model = agent_cfg.llm()
        return bool(base) and bool(model)
    except Exception:                                   # noqa: BLE001 - 配不上就当没有
        return False


def _model_advice(text: str, payload: dict) -> dict:
    """模型生成；这里只管调与解析，超时由 `_run_with_timeout` 兜。"""
    from app.agent import llm

    fields = []
    for k, label in (('title', '标题'), ('basis', '时间/依据'), ('done_way', '完成方式'),
                     ('standard', '完成标准')):
        v = (payload or {}).get(k)
        if v:
            fields.append('%s：%s' % (label, v))
    user = '任务原话：%s\n规则抽取：%s' % (text, '；'.join(fields) if fields else '无')
    reply = llm.chat_text([{'role': 'system', 'content': _PROMPT},
                           {'role': 'user', 'content': user}], max_tokens=600)
    return _parse(reply)


def _parse(reply: str) -> dict:
    body = (reply or '').strip()
    if body.startswith('```'):
        body = body.strip('`')
        if '\n' in body:
            body = body.split('\n', 1)[1]
    m = re.search(r'\{.*\}', body, re.S)
    if not m:
        raise ValueError('模型没返回 JSON 对象')
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError('模型返回不是对象')
    out = {}
    for k in KEYS:
        items = data.get(k)
        if not isinstance(items, list) or any(not isinstance(x, (str, int, float)) for x in items):
            raise ValueError('advice.%s 不是字符串数组' % k)
        out[k] = [str(x).strip() for x in items if str(x).strip()]
    if not 3 <= len(out['steps']) <= 5:
        raise ValueError('steps 数量不是 3-5')
    if not out['basis']:
        raise ValueError('basis 为空')
    if len(out['basis']) > 3:
        out['basis'] = out['basis'][:3]
    if not out['risks']:
        raise ValueError('risks 为空')
    if len(out['risks']) > 3:
        out['risks'] = out['risks'][:3]
    if len(out['missing']) > 3:
        out['missing'] = out['missing'][:3]
    return out


def _run_with_timeout(fn, *args):
    """daemon 线程跑 fn；超时直接放弃（不让慢模型拖住消息接口）。"""
    box: dict = {}

    def runner():
        try:
            box['value'] = fn(*args)
        except BaseException as exc:                    # noqa: BLE001 - 带回去给主线程
            box['error'] = exc

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    t.join(TIMEOUT_SECONDS)
    if t.is_alive():
        raise TimeoutError('模型 {:.1f}s 未返回'.format(TIMEOUT_SECONDS))
    if 'error' in box:
        raise box['error']
    return box.get('value')


def template(text: str, payload: dict | None = None) -> dict:
    """规则兜底：步骤固定（带模板标记），依据引用原话片段。"""
    p = payload or {}
    basis = ['原话：' + _clip(text, 40)]
    due = (p.get('basis') or '').strip()
    if due and due not in text[:12]:
        basis.append('时间依据：' + due)
    if p.get('standard'):
        basis.append('完成标准：' + str(p['standard'])[:40])
    risks = ['口径或数据可能不是最新，动手前先核对']
    if '发' in (text or ''):
        risks.append('发出后对方可能没及时确认收到')
    missing = []
    if '口径' in (text or ''):
        missing.append('最新口径表')
    if '表' in (text or '') and '口径' not in (text or ''):
        missing.append('引用的那张表')
    steps = ['按模板建议：先确认口径与数据来源',
             '把要用的材料列个清单，缺的先要齐',
             '按原话要求整理成一页结论 + 附件',
             '发出后跟对方确认收到，再回执']
    return {'steps': steps, 'basis': basis[:3], 'risks': risks[:3], 'missing': missing[:3]}


def _kb_sources(text: str, payload: dict | None) -> list[dict]:
    """T12：给这条建议挂知识库出处（三级引用，最多 3 条）；查不到回空列表。

    后台线程里跑，没有请求身份来源 → 用检索层兜底身份（只看公开文档），
    不会把别人的私有文档带出来。
    硬超时 1.0s：知识库检索失败/慢不能拖住建议回填（模型本身才 1.2s 预算）。
    """
    query = str((payload or {}).get('title') or text or '').strip()
    if not query:
        return []
    box: dict = {}

    def _lookup():
        try:
            from app.services import kb_citations

            box['value'] = kb_citations.citations_for_text(query, top_k=3)
        except Exception as exc:                         # noqa: BLE001 - 出处失败不影响建议
            box['error'] = exc

    t = threading.Thread(target=_lookup, daemon=True)
    t.start()
    t.join(KB_TIMEOUT_SECONDS)
    if t.is_alive():
        logger.info('advice kb sources timeout')
        return []
    if box.get('error') is not None:
        exc = box['error']
        logger.info('advice kb sources failed: %s: %s', type(exc).__name__, str(exc)[:160])
        return []
    out = []
    for c in (box.get('value') or []):
        out.append({'n': c.get('n'), 'doc_id': c.get('doc_id'),
                    'chunk_id': c.get('chunk_id'), 'doc_name': c.get('doc_name') or '',
                    'version_no': c.get('version_no') or 1,
                    'heading_path': c.get('heading_path') or '',
                    'score': round(float(c.get('score') or 0), 4),
                    'match': c.get('source') or '',
                    'snippet': c.get('snippet') or ''})
    return out


def generate(text: str, payload: dict | None = None) -> dict:
    """生成建议；模型失败/超时一律模板兜底，永不抛异常。"""
    started = time.monotonic()
    advice = None
    if _model_available() and not _breaker_open():
        try:
            advice = _run_with_timeout(_model_advice, text, payload or {})
        except Exception as exc:                        # noqa: BLE001 - 降级不能断识别
            _BREAKER['until'] = time.monotonic() + COOLDOWN_SECONDS
            logger.info('advice model fallback: %s: %s', type(exc).__name__,
                        str(exc)[:160])
    source = 'model' if advice else 'template'
    if advice is None:
        advice = template(text, payload)
    # 复制一份再挂 T12 字段：模型/模板返回的字典可能被外部复用，别原地改
    advice = dict(advice)
    advice['basis'] = list(advice.get('basis') or [])
    # T12：有标准文档就挂出处；没有就在 basis 里明标「通用做法，无公司依据」
    sources = _kb_sources(text, payload)
    advice['sources'] = sources
    advice['generic'] = not sources
    if not sources:
        basis = list(advice.get('basis') or [])
        if not any('通用做法' in str(x) for x in basis):
            advice['basis'] = basis[:2] + ['通用做法，无公司依据']
    # 3.6「查了什么」：把引擎/耗时/命中文档留成 trace，确认建任务时写进事件
    advice['trace'] = {
        'engine': source,
        'elapsed_ms': int((time.monotonic() - started) * 1000),
        'documents': [{'id': s.get('doc_id'), 'title': s.get('doc_name') or '',
                       'score': s.get('score') or 0, 'match': s.get('match') or ''}
                      for s in sources],
        'tools': [],
    }
    logger.info('advice source=%s elapsed_ms=%d kb_sources=%d', source,
                int((time.monotonic() - started) * 1000), len(sources))
    return advice
