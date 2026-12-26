# -*- coding: utf-8 -*-
"""评测接口（阶段 6 / EVAL-01 扩展）：题集 / 跑分 / 改造前后对比。

题集与跑分都落库（`qa.eval_suite` / `qa.eval_run` / `qa.eval_item`），
页面上能看每题的结果与判据命中，不是只看一个总分。

EVAL-01 扩展：
- 题项支持 `target`：`ask`（默认，走 `app.secretary.agent.ask`）或 `secretary_runtime`
  （POST `/api/office/secretary/turns` SSE，适配器 `_secretary_runtime_http`）；
- `expect` 支持对象：`must_contain/must_not/expected_answer/expect_metric/expect_citation`
  /`judge`（substring|exact|human|rubric）以及旧写法（字符串/数组子串）；
- 结果 `qa.eval_item.case_id` 关联 `office.eval_case`，`extra` 记判据明细与运行信息。
"""
from __future__ import annotations

import json
import os
import re
import time

from fastapi import APIRouter, Depends, Request
from psycopg.rows import dict_row

from app.core.deps import CurrentActor, get_current_actor
from app.secretary import pgdb

router = APIRouter(prefix='/eval', tags=['评测'])

CLASSES = ('闲聊', '写通知', '速写', '纠错', '汇报', '台账', '查数', '接力', '未命中', '归属')


class EvalError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _q(sql, params=None):
    import psycopg
    with psycopg.connect(pgdb.DSN, autocommit=True, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params or ())
            return cur.fetchall() if cur.description else []


def _jr(data, status_code: int = 200):
    from fastapi.responses import JSONResponse
    return JSONResponse(content=json.loads(json.dumps(data, ensure_ascii=False, default=str)),
                        status_code=status_code)


def ensure() -> None:
    _q("""create table if not exists qa.eval_suite (
              id bigserial primary key, name varchar(80) not null, note text not null default '',
              questions jsonb not null default '[]', created_at timestamptz not null default now())""")
    _q("""create table if not exists qa.eval_run (
              id bigserial primary key, suite_id bigint, tag varchar(80) not null default '',
              model varchar(80) not null default '', total integer not null default 0,
              passed integer not null default 0, score numeric(5,2) not null default 0,
              by_class jsonb not null default '{}', created_at timestamptz not null default now())""")
    _q("""create table if not exists qa.eval_item (
              id bigserial primary key, run_id bigint not null, seq integer not null,
              cls varchar(20) not null default '', question text not null default '',
              answer text not null default '', passed boolean not null default false,
              verdict varchar(200) not null default '', secs numeric(8,1) not null default 0,
              extra jsonb not null default '{}')""")
    # EVAL-01：结果关联 office.eval_case（office.init 也会加；这里保证独立可跑）
    _q("alter table if exists qa.eval_item add column if not exists case_id bigint")


# ── 题项 / 判据 ─────────────────────────────────────────────────────────

def _as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _norm(value) -> str:
    return re.sub(r'\s+', '', str(value or '')).strip()


def _extract_citations(result) -> list:
    out: list = []

    def add(value):
        if isinstance(value, list):
            for x in value:
                if isinstance(x, dict):
                    out.append(x)

    if isinstance(result, dict):
        add(result.get('citations'))
        nested = result.get('result')
        if isinstance(nested, dict):
            add(nested.get('citations'))
    return out


def _extract_metric_refs(result) -> list:
    refs: list = []

    def add(value):
        if isinstance(value, list):
            for x in value:
                if isinstance(x, dict):
                    refs.append(x)
        elif isinstance(value, dict):
            refs.append(value)

    if isinstance(result, dict):
        for key in ('metric_refs', 'metrics'):
            add(result.get(key))
        nested = result.get('result')
        if isinstance(nested, dict):
            for key in ('metric_refs', 'metrics'):
                add(nested.get(key))
        extra = result.get('extra')
        if isinstance(extra, dict):
            for key in ('metric_refs', 'metrics'):
                add(extra.get(key))
    return refs


def _metric_version_map(result) -> dict:
    out: dict = {}

    def scan(obj):
        if not isinstance(obj, dict):
            return
        cv = obj.get('config_version') or obj.get('context_version')
        if isinstance(cv, dict) and isinstance(cv.get('metric'), dict):
            for k, v in cv['metric'].items():
                out[str(k)] = v

    if isinstance(result, dict):
        scan(result)
        scan(result.get('result'))
        scan(result.get('extra'))
    return out


def evaluate_expect(item, result) -> dict:
    """按 expect 判题；返回 {passed, verdict, checks}。不编判据。"""
    result = result if isinstance(result, dict) else {}
    ans = str(result.get('answer') or '')
    checks: dict = {}
    reasons: list = []
    if isinstance(item, str):
        ok = bool(ans.strip())
        return {'passed': ok, 'verdict': '通过' if ok else '回答为空',
                'checks': {'non_empty': {'passed': ok}}}
    d = item if isinstance(item, dict) else {}
    exp_raw = d.get('expect')
    if exp_raw is None:
        exp = {}
    elif isinstance(exp_raw, dict):
        exp = dict(exp_raw)
    elif isinstance(exp_raw, (list, tuple, set)):
        exp = {'must_contain': list(exp_raw), 'judge': 'substring'}
    else:
        exp = {'must_contain': [str(exp_raw)], 'judge': 'substring'}
    if 'must_contain' not in exp and d.get('must_contain') is not None:
        exp['must_contain'] = d.get('must_contain')
    if 'must_not' not in exp and d.get('must_not') is not None:
        exp['must_not'] = d.get('must_not')
    judge = str(exp.get('judge') or d.get('judge') or '').strip().lower()

    if exp.get('must_contain') is not None:
        wanted = [str(x) for x in _as_list(exp.get('must_contain'))]
        missing = [x for x in wanted if x not in ans]
        checks['must_contain'] = {'passed': not missing, 'missing': missing}
        if missing:
            reasons.append('缺少必含内容：' + ','.join(missing[:5]))
    if exp.get('must_not') is not None:
        banned = [str(x) for x in _as_list(exp.get('must_not'))]
        present = [x for x in banned if x and x in ans]
        checks['must_not'] = {'passed': not present, 'present': present}
        if present:
            reasons.append('出现禁用内容：' + ','.join(present[:5]))
    expected = exp.get('expected_answer')
    if expected not in (None, '') and judge == 'exact':
        ok = _norm(ans) == _norm(expected)
        checks['expected_answer'] = {'passed': ok, 'mode': 'exact'}
        if not ok:
            reasons.append('与期望答案不一致')
    elif expected not in (None, '') and judge == 'substring':
        ok = str(expected) in ans
        checks['expected_answer'] = {'passed': ok, 'mode': 'substring'}
        if not ok:
            reasons.append('未包含期望答案')

    em = exp.get('expect_metric')
    if em:
        refs = _extract_metric_refs(result)
        ver_map = _metric_version_map(result)
        for m in (em if isinstance(em, list) else [em]):
            if not isinstance(m, dict):
                continue
            code = str(m.get('code') or '').strip()
            version = m.get('version')
            value = m.get('value')
            ok = True
            why: list = []
            matched = refs
            if code:
                matched = [r for r in refs
                           if str(r.get('code') or r.get('metric_code') or '') == code]
                if not matched and value is None and version is None and code not in ans:
                    ok = False
                    why.append('未找到指标 %s 的证据' % code)
            if value is not None:
                if str(value) not in ans:
                    ok = False
                    why.append('答案中没有期望值 %s' % value)
                if matched:
                    vals = [str(r.get('value')) for r in matched
                            if r.get('value') is not None]
                    if vals and str(value) not in vals:
                        ok = False
                        why.append('指标结构化值 %s 与期望 %s 不一致' % (vals, value))
            if version is not None:
                found = ver_map.get(code) if code else None
                if found is None and matched:
                    found = next((r.get('version') for r in matched
                                  if r.get('version') is not None), None)
                if found is None:
                    ok = False
                    why.append('缺少指标版本证据（%s 应为 %s）' % (code, version))
                elif str(found) != str(version):
                    ok = False
                    why.append('指标版本不符：%s != %s' % (found, version))
            checks['expect_metric:%s' % (code or '')] = {'passed': ok, 'reasons': why}
            if not ok:
                reasons.extend(why)

    ec = exp.get('expect_citation')
    if ec:
        cits = _extract_citations(result)
        all_ok = True
        for c in (ec if isinstance(ec, list) else [ec]):
            if not isinstance(c, dict):
                continue
            fields = [k for k in ('doc_id', 'chunk_id', 'doc_name', 'heading_path')
                      if c.get(k) not in (None, '')]
            ok = any(all(str(cit.get(k)) == str(c[k]) for k in fields)
                     for cit in cits) if fields else True
            if not ok:
                all_ok = False
                reasons.append('引用未命中期望：' + ','.join('%s=%s' % (k, c[k])
                                                          for k in fields))
        checks['expect_citation'] = {'passed': all_ok, 'citations': len(cits)}
    if d.get('need_file'):
        ok = bool(result.get('artifacts'))
        checks['need_file'] = {'passed': ok}
        if not ok:
            reasons.append('未产出文件')
    if d.get('need_check'):
        ok = bool((result.get('self_check') or {}).get('ok'))
        checks['need_check'] = {'passed': ok}
        if not ok:
            reasons.append('自检未通过')

    has_machine = bool(checks)
    if judge in ('human', 'rubric'):
        if has_machine:
            passed = all(c.get('passed') for c in checks.values())
            if passed:
                reasons.append('机器检查通过，最终以人工判定为准')
        else:
            passed = False
            reasons.append('待人工判定（judge=%s）' % (judge or 'human'))
    elif has_machine:
        passed = all(c.get('passed') for c in checks.values())
    else:
        passed = bool(ans.strip())
        if not passed:
            reasons.append('回答为空')
    verdict = '通过' if passed else ('；'.join(reasons) or '不通过')
    return {'passed': passed, 'verdict': verdict[:200], 'checks': checks}


def _judge(item, result) -> bool:
    try:
        return bool(evaluate_expect(item, result).get('passed'))
    except Exception:                                       # noqa: BLE001
        return False


# ── 执行器 ──────────────────────────────────────────────────────────────

def _parse_runtime_sse(lines) -> dict:
    """把 RUN-01 /api/office/secretary/turns 的 SSE 行解析成统一结果。"""
    answer_parts: list = []
    final_answer = None
    run_id = None
    citations: list = []
    cards: list = []
    route = ''
    error = ''
    model = ''
    for line in lines or []:
        line = str(line or '').strip()
        if not line:
            continue
        if line.startswith('data:'):
            data = line[5:].strip()
        elif line.startswith('{'):
            data = line
        else:
            continue
        if not data or data == '[DONE]':
            continue
        try:
            ev = json.loads(data)
        except (ValueError, TypeError):
            continue
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get('type') or '')
        if ev_type == 'run':
            run_id = ev.get('run_id') or run_id
        elif ev_type in ('text-delta', 'text_delta', 'delta'):
            piece = ev.get('text') if ev.get('text') is not None else ev.get('delta')
            if piece:
                answer_parts.append(str(piece))
        elif ev_type == 'finish':
            if ev.get('answer') is not None:
                final_answer = str(ev.get('answer'))
            run_id = ev.get('run_id') or run_id
            if ev.get('model'):
                model = str(ev.get('model'))
        elif ev_type == 'citation':
            cit = ev.get('citation') if isinstance(ev.get('citation'), dict) else dict(ev)
            # RUN-01 的 SSE 引用给的是 ref_id；chunk 引用映射成 chunk_id 方便判据
            ctype = str(cit.get('citation_type') or '')
            if ctype == 'chunk' and cit.get('chunk_id') is None and cit.get('ref_id') is not None:
                cit['chunk_id'] = cit.get('ref_id')
            citations.append(cit)
        elif ev_type == 'route':
            route = str(ev.get('intent_code') or ev.get('route') or '')
        elif ev_type == 'card':
            card = ev.get('card')
            cards.append(card if isinstance(card, dict) else ev)
        elif ev_type == 'error':
            error = str(ev.get('message') or ev.get('error') or ev.get('code') or ev)
    answer = final_answer if final_answer is not None else ''.join(answer_parts)
    return {'answer': answer, 'run_id': run_id, 'citations': citations, 'cards': cards,
            'route': route, 'model': model, 'error': error,
            'source': 'secretary_runtime'}


def _secretary_runtime_http(question: str, actor, *, base_url: str | None = None,
                            timeout: float = 180.0) -> dict:
    """调 RUN-01 的 POST /api/office/secretary/turns（SSE），收集最终回答。

    RUN-01 尚未交付/旧服务未重启时会得到 404/405 → 抛 RuntimeError('RUN-01_NOT_READY: ...')；
    测试可 monkeypatch 本函数或直接测 `_parse_runtime_sse`。
    """
    import httpx

    base = str(base_url or os.getenv('OFFICE_EVAL_RUNTIME_URL')
               or 'http://127.0.0.1:8202').rstrip('/')
    url = base + '/api/office/secretary/turns'
    headers = {'Accept': 'text/event-stream'}
    try:
        uid = getattr(actor, 'user_id', None)
        if uid:
            from app.core.security import create_access_token
            headers['Authorization'] = 'Bearer ' + create_access_token(uid)
    except Exception:                                       # noqa: BLE001
        pass
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        with client.stream('POST', url, json={'text': question}, headers=headers) as resp:
            if resp.status_code in (404, 405):
                raise RuntimeError('RUN-01_NOT_READY: POST /api/office/secretary/turns 尚未注册')
            if resp.status_code >= 400:
                body = resp.read().decode('utf-8', 'replace')[:300]
                raise RuntimeError('secretary_runtime HTTP %s: %s'
                                   % (resp.status_code, body))
            result = _parse_runtime_sse(resp.iter_lines())
        # 补全 run 详情：引用（doc_id/chunk_id）、model、context_version
        run_id = result.get('run_id')
        if run_id:
            try:
                rr = client.get(base + '/api/office/runs/' + str(run_id),
                                headers={'Accept': 'application/json',
                                         **({'Authorization': headers['Authorization']}
                                            if headers.get('Authorization') else {})})
                if rr.status_code == 200:
                    det = rr.json() or {}
                    cits = det.get('citations') or []
                    if cits:
                        result['citations'] = cits
                    run = det.get('run') or {}
                    if not result.get('model') and run.get('model'):
                        result['model'] = str(run.get('model'))
                    cv = run.get('context_version')
                    if isinstance(cv, dict) and cv and not result.get('config_version'):
                        result['config_version'] = cv
                    ans = det.get('answer_snapshot') or run.get('answer_snapshot') or {}
                    if isinstance(ans, dict):
                        if not result.get('route') and ans.get('route'):
                            result['route'] = str(ans.get('route'))
                        if not result.get('config_version') and ans.get('config_version'):
                            result['config_version'] = ans.get('config_version')
            except Exception:                               # noqa: BLE001
                pass
    return result


def run_secretary_runtime(question: str, actor, *, base_url: str | None = None,
                          timeout: float = 180.0) -> dict:
    return _secretary_runtime_http(question, actor, base_url=base_url, timeout=timeout)


def _run_target(item: dict, actor, app=None) -> dict:
    target = str(item.get('target') or 'ask').strip().lower()
    q = str(item.get('q') or '')
    if target in ('ask', ''):
        from app.secretary import agent
        return agent.ask(q, user_id=getattr(actor, 'user_id', None),
                         user_code=getattr(actor, 'username', ''))
    if target in ('secretary_runtime', 'secretary', 'runtime'):
        return run_secretary_runtime(q, actor)
    raise RuntimeError('未知 target：%s' % target)


def _parse_item(item) -> dict:
    if isinstance(item, str):
        return {'q': item, 'cls': '', 'target': 'ask', 'expect': None,
                'case_id': None, 'raw': item}
    d = item if isinstance(item, dict) else {}
    case_id = d.get('eval_case_id') if d.get('eval_case_id') is not None else d.get('case_id')
    try:
        case_id = int(case_id) if case_id not in (None, '') else None
    except (TypeError, ValueError):
        case_id = None
    return {'q': d.get('q') or d.get('question') or '',
            'cls': d.get('cls') or d.get('class') or '',
            'target': str(d.get('target') or 'ask').lower(),
            'expect': d.get('expect'),
            'case_id': case_id,
            'need_file': d.get('need_file'),
            'need_check': d.get('need_check'),
            'raw': d}


def run_suite(suite_id: int, actor, *, limit: int = 0, tag: str | None = None,
              app=None) -> dict:
    """跑一个题集；写 qa.eval_run/qa.eval_item（含 case_id/extra）。"""
    ensure()
    rows = _q('select id, name, questions from qa.eval_suite where id=%s', (int(suite_id),))
    if not rows:
        raise EvalError(400, '没有这个题集')
    qs = rows[0]['questions'] or []
    if limit and int(limit) > 0:
        qs = qs[:int(limit)]
    tag = str(tag or time.strftime('%Y-%m-%d %H:%M'))
    run_row = _q("insert into qa.eval_run (suite_id, tag, model, total) values (%s,%s,%s,%s) "
                 'returning id', (int(suite_id), tag, '', len(qs)))
    run_id = run_row[0]['id']
    passed_cnt = 0
    by_class: dict = {}
    model_name = ''
    errors = 0
    for i, raw_item in enumerate(qs, 1):
        item = _parse_item(raw_item)
        q = item['q']
        cls = item['cls']
        t0 = time.time()
        result = None
        detail: dict = {}
        answer = ''
        passed = False
        verdict = ''
        try:
            result = _run_target(item, actor, app=app)
            answer = str((result or {}).get('answer') or '')
            if (result or {}).get('error'):
                raise RuntimeError(str(result.get('error'))[:200])
            detail = evaluate_expect(item, result)
            passed = bool(detail.get('passed'))
            verdict = str(detail.get('verdict') or ('通过' if passed else '不通过'))
            model_name = str((result or {}).get('model') or model_name)
        except Exception as exc:                            # noqa: BLE001
            errors += 1
            verdict = '异常：%s' % str(exc)[:150]
            detail = {'passed': False, 'checks': {}, 'error': str(exc)[:300]}
        passed_cnt += 1 if passed else 0
        by_class.setdefault(cls or '未分类', [0, 0])
        by_class[cls or '未分类'][0] += 1 if passed else 0
        by_class[cls or '未分类'][1] += 1
        extra = {
            'target': item['target'],
            'eval_case_id': item['case_id'],
            'checks': detail.get('checks') or {},
            'error': detail.get('error') or '',
            'runtime_run_id': ((result or {}).get('run_id') if isinstance(result, dict) else None),
            'route': ((result or {}).get('route') if isinstance(result, dict) else '') or '',
            'source': ((result or {}).get('source') if isinstance(result, dict) else '') or '',
        }
        _q("""insert into qa.eval_item (run_id, seq, cls, question, answer, passed, verdict,
                    secs, case_id, extra)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
           (run_id, i, cls, q, answer[:4000], passed, verdict[:200],
            round(time.time() - t0, 1), item['case_id'],
            json.dumps(extra, ensure_ascii=False, default=str)))
    score = round(passed_cnt * 100.0 / max(len(qs), 1), 2)
    _q('update qa.eval_run set passed=%s, score=%s, by_class=%s::jsonb, model=%s where id=%s',
       (passed_cnt, score, json.dumps(by_class, ensure_ascii=False), model_name[:80],
        run_id))
    return {'run_id': run_id, 'total': len(qs), 'passed': passed_cnt, 'score': score,
            'by_class': by_class, 'errors': errors, 'model': model_name,
            'suite_id': int(suite_id), 'tag': tag}


def create_suite(name: str, note: str = '', questions=None) -> dict:
    ensure()
    qs = questions if isinstance(questions, list) else []
    row = _q("insert into qa.eval_suite (name, note, questions) values (%s,%s,%s::jsonb) "
             'returning id', (str(name or '题集')[:80], str(note or ''), json.dumps(qs, ensure_ascii=False)))
    return {'id': row[0]['id'], 'n': len(qs)}


def list_suites() -> dict:
    ensure()
    return {'items': _q('select id, name, note, jsonb_array_length(questions) as n, '
                        'questions, created_at from qa.eval_suite order by id desc')}


def get_suite(suite_id: int) -> dict:
    ensure()
    rows = _q('select * from qa.eval_suite where id=%s', (int(suite_id),))
    if not rows:
        raise EvalError(404, '没有这个题集')
    return rows[0]


def list_runs() -> dict:
    ensure()
    return {'items': _q('select id, suite_id, tag, model, total, passed, score, by_class, '
                        'created_at from qa.eval_run order by id desc limit 100')}


def run_detail(run_id: int) -> dict:
    ensure()
    return {'run': (_q('select * from qa.eval_run where id=%s', (int(run_id),)) or [{}])[0],
            'items': _q('select seq, cls, question, answer, passed, verdict, secs, '
                        'case_id, extra from qa.eval_item where run_id=%s order by seq',
                        (int(run_id),))}


def compare_runs(a: int, b: int) -> dict:
    ensure()
    ra = (_q('select * from qa.eval_run where id=%s', (int(a),)) or [{}])[0]
    rb = (_q('select * from qa.eval_run where id=%s', (int(b),)) or [{}])[0]
    ia = {r['question']: r for r in _q(
        'select question, passed, verdict, case_id, cls from qa.eval_item '
        'where run_id=%s', (int(a),))}
    ib = {r['question']: r for r in _q(
        'select question, passed, verdict, case_id, cls from qa.eval_item '
        'where run_id=%s', (int(b),))}
    rows = []
    for q in list(ia)[:300]:
        x, y = ia.get(q) or {}, ib.get(q) or {}
        rows.append({'question': q, 'case_id': x.get('case_id') or y.get('case_id'),
                     'cls': x.get('cls') or y.get('cls') or '',
                     'a_passed': bool(x.get('passed')), 'b_passed': bool(y.get('passed')),
                     'a_verdict': x.get('verdict') or '', 'b_verdict': y.get('verdict') or '',
                     'changed': bool(x.get('passed')) != bool(y.get('passed'))})
    return {'a': ra, 'b': rb, 'rows': rows,
            'gained': len([r for r in rows if r['b_passed'] and not r['a_passed']]),
            'lost': len([r for r in rows if r['a_passed'] and not r['b_passed']]),
            'score_before': ra.get('score'), 'score_after': rb.get('score')}


# ── 路由 ────────────────────────────────────────────────────────────────

@router.get('/classes', summary='题集分类')
def classes(actor: CurrentActor = Depends(get_current_actor)):
    return _jr({'items': list(CLASSES)})


@router.get('/suites', summary='题集列表')
def suites(actor: CurrentActor = Depends(get_current_actor)):
    return _jr(list_suites())


@router.post('/suites', summary='导入题集（≥30 题，10 类）')
async def create_suite_route(request: Request,
                             actor: CurrentActor = Depends(get_current_actor)):
    body = await request.json()
    qs = body.get('questions') or []
    return _jr(create_suite(body.get('name') or '题集', body.get('note') or '', qs))


@router.post('/run', summary='跑分（同步跑，题多时用 limit 分批）')
async def run(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    body = await request.json()
    suite_id = int(body.get('suite_id') or 0)
    limit = int(body.get('limit') or 0)
    try:
        out = run_suite(suite_id, actor, limit=limit, tag=body.get('tag'), app=request.app)
    except EvalError as exc:
        return _jr({'error': exc.message}, exc.status)
    return _jr(out)


@router.get('/runs', summary='跑分历史')
def runs(actor: CurrentActor = Depends(get_current_actor)):
    return _jr(list_runs())


@router.get('/run/{run_id}', summary='一次跑分的逐题结果')
def run_detail_route(run_id: int, actor: CurrentActor = Depends(get_current_actor)):
    return _jr(run_detail(run_id))


@router.get('/compare', summary='改造前后对比（两次跑分并排）')
def compare(a: int, b: int, actor: CurrentActor = Depends(get_current_actor)):
    return _jr(compare_runs(a, b))
