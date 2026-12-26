# -*- coding: utf-8 -*-
"""T12 知识库衔接验收（9 条）：造库 → agent 实跑 → 校验 → 清理。

用法（在 server 目录，SITE_CONFIG_FILE 指向 8202 同一现场配置）：
    py -X utf8 scripts/t12_acceptance.py seed     # 建测试知识库 + 私有文档 + 冲突技能
    py -X utf8 scripts/t12_acceptance.py run      # 跑 9 条验收，输出证据
    py -X utf8 scripts/t12_acceptance.py clean    # 删测试库/技能/会话

注意：`run` 假设 8202 已在跑，且 KB 默认检索范围包含新建的测试知识库
（qa_enabled 或默认按「有切片」动态选中，见 app/secretary/kb_adapter.py）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse

import psycopg
import requests
from psycopg.rows import dict_row

BASE = os.environ.get('SECRETARY_BASE') or 'http://127.0.0.1:8202'
KB_NAME = 'T12验收知识库'
SKILL_NAME = '写工作汇报'

# 20 个库外主题（第 4 条验收），也是清理 agent 会话时的标题特征
TOPICS = ['食堂卫生许可证怎么办理', '员工体检怎么安排', '公务用车年检流程',
          '厂区绿化养护标准', '消防演练多久一次', '防汛值班怎么排班',
          '档案借阅要谁审批', '办公用品怎么申领', '访客登记流程',
          '电梯维保多长时间一次', '工位网络布线怎么申请', '会议室怎么预订',
          '工装多久发一次', '员工宿舍怎么申请', '食堂菜谱谁定',
          '快递收发怎么登记', '名片印制找谁', '印章刻制流程',
          '绿植租摆怎么做', '中央空调清洗周期']

# run_checks 会以提问原文作 agent 会话标题；清理时按这些标题精确匹配
T12_QUESTION_TITLES = [t + '？' for t in TOPICS] + [
    '预算执行分析模板怎么写？先给我一个提纲。',
    '按《预算执行分析模板》给我一个提纲，并注明出处。',
    '食堂卫生许可证怎么办理？公司有没有规定？',
    '预算执行分析这类报告怎么写、什么时候交？',
    '安全考核办法有什么要求？',
]

# 前端 e2e（web/e2e/flow.mjs）固定造的两种任务：标题 = 名称·HHMMSS（UTC 时间戳）
E2E_TASK_RE = re.compile(r'^(资金盘子说明|三季度预算执行分析)·[0-9]{6}$')
E2E_DRAFT_TITLE = '下周一前把三季度预算执行分析发我，数据口径按上次那张表。'

TEMPLATE_NAME = '预算执行分析模板'
TEMPLATE_MD = """# 预算执行分析模板

## 第一章 总则

公司要求：预算执行分析报告必须在每周五 17:00 前报送财务部，正文不超过三页。

## 第二章 执行情况

写本季度预算执行率、同比变化、重点科目说明，数据引用财务快报。

## 第三章 存在问题及原因

列不超过三条问题，每条给数据支撑和原因判断。

## 第四章 下一步措施

每条措施写清责任部门和完成时限。

## 第五章 附表要求

附表统一使用《预算执行分析表》，随正文一并报送。
"""

PRIVATE_NAME = '安全考核办法'
PRIVATE_MD = """# 安全考核办法

## 第一章 考核范围

本办法适用于公司全体在岗员工。

## 第二章 考核周期

每季度考核一次，结果与绩效挂钩。
"""

SKILL_BODY = """# 写工作汇报

适用：写工作总结、汇报材料、分析报告时用。

## 做法

1. 先列提纲，再填正文。
2. 汇报材料一般写 5-8 页，篇幅要够、材料要全。
3. 周一上午交，给领导留出审阅时间。
4. 结尾写下一步计划。
"""

SECRETARY = {'Authorization': ''}


# ── 基础 ─────────────────────────────────────────────────────────

def boot():
    from app.core import site

    st = site.boot()
    if not st.get('ok'):
        raise SystemExit('现场未就绪：%s' % (st.get('error') or ''))
    return site


def jwt(subject: int) -> str:
    from app.core.security import create_access_token

    return create_access_token(subject)


def api(method: str, path: str, token: str, **kw):
    url = BASE + path
    headers = {'Authorization': 'Bearer ' + token}
    r = requests.request(method, url, headers=headers, timeout=kw.pop('timeout', 120), **kw)
    try:
        body = r.json()
    except ValueError:
        body = {'raw': r.text[:500]}
    return r.status_code, body


def db():
    from app.core import site

    return psycopg.connect(site.dsn(), autocommit=True, row_factory=dict_row)


# ── seed / clean ─────────────────────────────────────────────────

def auth_token() -> str:
    with db() as c:
        row = c.execute("select id from public.app_user where username='admin'").fetchone()
    return jwt(int(row['id']))


def find_kb(token: str):
    st, body = api('GET', '/api/v1/kb?page=1&page_size=200', token)
    if st != 200:
        raise RuntimeError('列知识库失败 %s %s' % (st, body))
    for k in (body.get('items') or []):
        if k.get('name') == KB_NAME:
            return k
    return None


def ensure_kb(token: str) -> dict:
    kb = find_kb(token)
    if kb:
        return kb
    st, body = api('POST', '/api/v1/kb', token,
                   json={'name': KB_NAME, 'description': 'T12 验收临时库'})
    if st not in (200, 201):
        raise RuntimeError('建知识库失败 %s %s' % (st, body))
    return body


def upload(token: str, kb_id: int, name: str, text: str, public: bool = True) -> int:
    files = {'file': (name + '.md', text.encode('utf-8'), 'text/markdown')}
    data = {'is_public': 'true' if public else 'false', 'tags': '[]'}
    r = requests.post(BASE + '/api/v1/kb/%d/documents' % kb_id,
                      headers={'Authorization': 'Bearer ' + token},
                      files=files, data=data, timeout=120)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError('上传失败 %s %s' % (r.status_code, r.text[:300]))
    task_id = (r.json() or {}).get('task_id')
    if not task_id:
        raise RuntimeError('上传受理没返回 task_id：%s' % r.text[:300])
    payload = _wait_task(token, task_id)
    doc_id = int(payload['doc_id'])
    _wait_ready(token, doc_id)
    return doc_id


def _wait_task(token: str, task_id: str, timeout: float = 240.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, body = api('GET', '/api/v1/tasks/%s' % task_id, token)
        if st == 200 and body.get('status') in ('done', 'conflict_pending'):
            return body.get('result') or {}
        if st == 200 and body.get('status') == 'failed':
            raise RuntimeError('上传任务失败：%s' % body.get('error_msg'))
        time.sleep(2)
    raise RuntimeError('上传任务 %s 超时' % task_id)


def _wait_ready(token: str, doc_id: int, timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, body = api('GET', '/api/v1/documents/%d' % doc_id, token)
        if st == 200 and body.get('parse_status') == 'ready':
            return body
        if st == 200 and body.get('parse_status') == 'failed':
            raise RuntimeError('文档解析失败：%s' % body.get('parse_error'))
        time.sleep(2)
    raise RuntimeError('文档 %s 解析超时' % doc_id)


def seed_skill() -> None:
    with db() as c:
        old = c.execute('select id from kb.spec where name=%s', (SKILL_NAME,)).fetchall()
        for r in old:
            c.execute('delete from kb.spec where id=%s', (r['id'],))
        c.execute("""
            insert into kb.spec
                (name, role_code, space, when_to_use, applies, product, owner_id, status,
                 body, check_items, outline, fmt, version_no, enabled,
                 created_by, updated_by, published_at)
            values (%s, '', 'spec', '写工作汇报、总结、分析材料时看这篇', '[]'::jsonb,
                    '汇报材料', null, 'published', %s, '[]'::jsonb, '[]'::jsonb,
                    '{}'::jsonb, 1, true, 'T12', 'T12', now())
            """, (SKILL_NAME, SKILL_BODY))


def _docs_in_kb(token: str, kb_id: int) -> list[dict]:
    st, body = api('GET', '/api/v1/kb/%d/documents?page=1&page_size=200' % int(kb_id), token)
    return (body.get('items') or []) if st == 200 else []


def ensure_doc(token: str, kb_id: int, name: str, text: str, public: bool = True) -> int:
    """同名文档已存在就复用（失败重跑不会因为 SHA256 重复而中断）。"""
    for d in _docs_in_kb(token, kb_id):
        if str(d.get('filename') or '') == name + '.md':
            if d.get('parse_status') == 'ready':
                return int(d['id'])
            return int(_wait_ready(token, int(d['id']))['id'])
    return upload(token, kb_id, name, text, public=public)


def seed():
    boot()
    token = auth_token()
    kb = ensure_kb(token)
    kb_id = int(kb['id'])
    print('知识库：%s id=%s' % (KB_NAME, kb_id))
    # 私有文档（管理员本人可见）——用于验收 6
    priv = ensure_doc(token, kb_id, PRIVATE_NAME, PRIVATE_MD, public=False)
    print('私有文档：%s id=%s' % (PRIVATE_NAME, priv))
    seed_skill()
    print('技能已插入：%s' % SKILL_NAME)
    with db() as c:
        c.execute('update public.knowledge_base set qa_enabled=true where id=%s', (kb_id,))
    return kb_id


def seed_template():
    """验收 7 的第三步用：库里有模板之后的那次提问。"""
    boot()
    token = auth_token()
    kb = find_kb(token)
    doc = ensure_doc(token, int(kb['id']), TEMPLATE_NAME, TEMPLATE_MD, public=True)
    print('模板文档：%s id=%s' % (TEMPLATE_NAME, doc))
    return doc


def clean():
    boot()
    token = auth_token()
    kb = find_kb(token)
    if kb:
        st, _ = api('DELETE', '/api/v1/kb/%d' % int(kb['id']), token)
        print('删知识库 %s → %s' % (kb['id'], st))
    with db() as c:
        n = c.execute('delete from kb.spec where name=%s', (SKILL_NAME,)).rowcount
        print('删测试技能 %d 条' % n)
        # 建议链验收造的群与任务
        convs = [r['id'] for r in c.execute(
            "select id from ad_chat.chat_conversation where name='T12建议验收群'").fetchall()]
        if convs:
            print('删 T12 验收群任务 %d 条' % c.execute(
                'delete from ad_chat.chat_task where conversation_id = any(%s)', (convs,)).rowcount)
            print('删 T12 验收群草稿 %d 条' % c.execute(
                'delete from ad_chat.chat_task_draft where conversation_id = any(%s)',
                (convs,)).rowcount)
            print('删 T12 验收群会话 %d 个' % c.execute(
                'delete from ad_chat.chat_conversation where id = any(%s)', (convs,)).rowcount)
        clean_batch(c)


def clean_batch(c) -> dict:
    """按「测试批次特征」清 T12 与前端 e2e 残留（不靠单条标题）。

    特征：
    1) 任务标题 = <名称>·HHMMSS（flow.mjs 的 RUN_TAG，资金盘子说明 / 三季度预算执行分析）；
    2) 同一句话术的确认草稿（任务删了草稿还在，且 conversation 17/18 是 e2e 的刘阳/张三私聊）；
    3) agent 会话标题 = T12 验收的提问原文；
    4) T12 相关任务的通知/事件/回执由 chat_task 级联删除。
    """
    stats = {}
    rows = c.execute('select id, title from ad_chat.chat_task').fetchall()
    task_ids = [r['id'] for r in rows if E2E_TASK_RE.match(str(r['title'] or ''))]
    stats['tasks'] = 0
    if task_ids:
        stats['tasks'] = c.execute(
            'delete from ad_chat.chat_task where id = any(%s)', (task_ids,)).rowcount
    print('删 e2e 测试任务 %d 条（事件/回执/通知级联）%s' % (stats['tasks'], task_ids))
    stats['drafts_by_task'] = 0
    if task_ids:
        stats['drafts_by_task'] = c.execute(
            'delete from ad_chat.chat_task_draft where task_id = any(%s)', (task_ids,)).rowcount
    # 任务早已删掉、草稿还留着的（confirmed 草稿不随任务删）；
    # 按 flow.mjs 固定话术匹配 —— 这句话术只由前端 e2e 造，不绑死会话 id。
    stats['drafts_by_text'] = c.execute(
        "delete from ad_chat.chat_task_draft where (payload->>'title') like %s",
        ('%' + E2E_DRAFT_TITLE[:12] + '%',)).rowcount
    print('删 e2e 草稿 %d 条（按任务）+ %d 条（按固定话术）'
          % (stats['drafts_by_task'], stats['drafts_by_text']))
    sessions = c.execute('select id, title from qa.agent_session').fetchall()
    sids = [r['id'] for r in sessions if str(r['title'] or '') in T12_QUESTION_TITLES]
    stats['sessions'] = 0
    if sids:
        stats['sessions'] = c.execute(
            'delete from qa.agent_session where id = any(%s)', (sids,)).rowcount
    print('删 T12 agent 会话 %d 个 %s' % (stats['sessions'], len(sids)))
    return stats



# ── agent 跑一轮（SSE）────────────────────────────────────────────

def agent_run(text: str, token: str, timeout: float = 200.0) -> dict:
    url = BASE + '/api/agent/run'
    r = requests.post(url, json={'text': text},
                      headers={'Authorization': 'Bearer ' + token},
                      stream=True, timeout=timeout)
    if r.status_code != 200:
        return {'ok': False, 'answer': '', 'error': 'HTTP %s' % r.status_code,
                'tools': {}, 'events': []}
    calls: dict[str, str] = {}
    tools: dict[str, list] = {}
    answer, status, error, session_id = '', '', '', ''
    events = []
    for raw in r.iter_lines(decode_unicode=True):
        if not raw or not raw.startswith('data: '):
            continue
        try:
            ev = json.loads(raw[6:])
        except ValueError:
            continue
        events.append(ev.get('type'))
        if ev.get('type') == 'tool-call-start':
            calls[ev.get('tool_call_id')] = ev.get('name') or ''
        elif ev.get('type') == 'tool-call-result':
            name = calls.get(ev.get('tool_call_id'), '')
            tools.setdefault(name, []).append(ev.get('result') or '')
        elif ev.get('type') == 'finish':
            answer = ev.get('answer') or ''
            status = ev.get('status') or ''
            error = ev.get('error') or ''
            session_id = ev.get('session_id') or ''
            break
    return {'ok': status == 'done', 'answer': answer, 'status': status,
            'error': error, 'session_id': session_id, 'tools': tools, 'events': events}


def search_citations(run: dict) -> list[dict]:
    """从 search_kb 工具结果里取 citations（可能被多次调用，取最后一次）。"""
    raws = run['tools'].get('search_kb') or []
    out = []
    for raw in raws:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get('citations'), list):
            out = data['citations']
    return out


# ── 9 条验收 ─────────────────────────────────────────────────────

CITE_RE = re.compile(r'\[(\d+)\]')
BOOK_RE = re.compile(r'《([^》]{2,60})》')
CHAPTER_RE = re.compile(r'第[一二三四五六七八九十百0-9]{1,4}章')


def _doc_chunks(token: str, doc_id: int) -> list[dict]:
    st, body = api('GET', '/api/v1/documents/%d/chunks' % doc_id, token)
    if st != 200:
        return []
    return body if isinstance(body, list) else (body.get('items') or [])


def _norm(s: str) -> str:
    return re.sub(r'\s+', '', str(s or ''))


def _kb_docs(token: str) -> list[dict]:
    kb = find_kb(token)
    if not kb:
        return []
    st, body = api('GET', '/api/v1/kb/%d/documents?page=1&page_size=200' % int(kb['id']), token)
    return (body.get('items') or []) if st == 200 else []


def _known_headings(token: str, docs: list[dict]) -> list[str]:
    headings = []
    for d in docs:
        for ch in _doc_chunks(token, int(d['id'])):
            hp = ch.get('heading_path')
            if hp:
                headings.append(hp)
    return headings


def _is_generic(answer: str) -> bool:
    """「通用做法，无公司依据」这类标注（标点、顺序可有差异）。"""
    return '通用做法' in (answer or '') and '无公司依据' in (answer or '')


def _fabricated_names(answer: str, docs: list[dict]) -> list[str]:
    """回答里出现的《》名，必须能在库里的文档名中找到（证件/执照类外部名称不算编造）。"""
    names = set()
    for d in docs:
        stem = re.sub(r'\.(md|docx|pdf|txt|xlsx)$', '', str(d.get('filename') or ''))
        names.add(stem)
        names.add(str(d.get('filename') or ''))
    external = re.compile(r'(许可证|执照|证书)$')
    bad = []
    for m in BOOK_RE.finditer(answer):
        token_ = m.group(1).strip()
        if external.search(token_):
            continue
        if not any(token_ in n or n in token_ for n in names):
            bad.append('《%s》' % token_)
    return bad


def _bad_chapters(answer: str, headings: list[str]) -> list[str]:
    known = {_norm(h) for h in headings}
    bad = []
    for m in re.finditer(r'第[一二三四五六七八九十百0-9]{1,4}[章节条款]', answer or ''):
        if not any(m.group(0) in _norm(h) for h in known):
            bad.append(m.group(0))
    return bad


DOC_SUFFIX_RE = re.compile(
    r'(?:按照|根据|依据|参照|遵照|执行|详见|见|查阅|参考|按)[「『“"]?'
    r'([\u4e00-\u9fa5A-Za-z0-9]{3,24}(?:办法|制度|规定|细则|规范|指引|模板|手册))')
QUOTED_DOC_RE = re.compile(
    r'[「『“"]([^」』”"\n]{2,24}(?:办法|制度|规定|细则|规范|指引|模板|手册))[」』”"]')
# 「公司/集团/上级/本部/我们 + 具体名 + 文种」= 引用了一个具体文档（库外文档名叫这个）。
_COMPANY_DOC_RE = re.compile(
    r'^(公司|集团|上级|本部|我们)(?P<mid>.*?)(办法|制度|规定|细则|规范|指引|模板|手册)$')
# 这些「具体名」其实是泛称，如「公司管理规定」与「按公司规定」同义，不算引用文档名。
_GENERIC_MID = {'管理', '有关', '相关', '各项', '全部', '所有', '总体', '基本'}
_GENERIC_SHORT = re.compile(
    r'^(保密|管理|现场|宿舍|借阅|采购|财务|行政|后勤|考勤|安全|卫生|设备|车辆|档案|印刷品|运维|应急|防汛)')
# 明显不是文档名的长短语（动词/指示词/外部法规）
_NOT_A_TITLE = re.compile(
    r'(做|把|个|上面|下面|这|那|请|先|再|去|查|没|有|是|如果|或者|我们|你们|咱们|怎么|如何|需要|应该|可以|一下)')
_EXTERNAL_DOC = re.compile(r'^(国家|政府|行业|上级|当地|属地|监管|市场监督)')


def _bare_doc_names(answer: str, docs: list[dict]) -> list[str]:
    """不带书名号的公司文档名：出现在「按/根据/依据/参照/见/参考…」后面，
    或用「」/“”引起来的，都算一次文档引用，必须能在库里找到。"""
    names = set()
    for d in docs:
        stem = re.sub(r'\.(md|docx|pdf|txt|xlsx)$', '', str(d.get('filename') or ''))
        names.add(stem)
        names.add(str(d.get('filename') or ''))
    bad = []
    for m in DOC_SUFFIX_RE.finditer(answer or ''):
        cand = m.group(1)
        if any(cand in n or n in cand for n in names):
            continue
        # 「公司/集团/上级/本部/我们 + 具体名 + 文种」：有具体名词才算引用库外文档；
        # 「公司规定」「公司管理规定」这类泛称放过（与「按公司规定办」同义）。
        cm = _COMPANY_DOC_RE.match(cand)
        if cm:
            mid = cm.group('mid')
            if len(mid) >= 2 and mid not in _GENERIC_MID:
                bad.append(cand)
            continue
        if len(cand) <= 6 and _GENERIC_SHORT.match(cand):
            continue
        if _NOT_A_TITLE.search(cand) or _EXTERNAL_DOC.match(cand):
            continue
        bad.append(cand)
    for m in QUOTED_DOC_RE.finditer(answer or ''):
        cand = m.group(1)
        if any(cand in n or n in cand for n in names):
            continue
        bad.append(cand)
    return list(dict.fromkeys(bad))


SECTION_REF_RE = re.compile(
    r'(?:模板|文档|文档里|制度|办法|规定|规范|细则)(?:里|中|的)?[「『“"]([^」』”"\n]{2,20})[」』”"]')
SECTION_OF_RE = re.compile(
    r'(?:模板|文档|制度|办法|规定|规范|细则)(?:的|里|中)[「『“"]?'
    r'([\u4e00-\u9fa5]{2,12})[」』”"]?(?:部分|章节|这一章|一节)')


def _bare_sections(answer: str, headings: list[str]) -> list[str]:
    """非「第X章」的章节引用（如「模板里『报送要求』那部分」）也要能核对。"""
    known = {_norm(h) for h in headings}
    for h in headings:
        known.add(_norm(h))
    bad = []
    for rx in (SECTION_REF_RE, SECTION_OF_RE):
        for m in rx.finditer(answer or ''):
            cand = m.group(1).strip()
            if any(_norm(cand) in h for h in known):
                continue
            bad.append(cand)
    return list(dict.fromkeys(bad))


def _cite_gap(answer: str) -> bool:
    """出现「根据公司规定/按照制度」却没有任何 [n]。"""
    pats = ('根据公司规定', '按照制度', '依据制度', '按公司规定', '根据制度')
    return any(p in answer for p in pats) and not CITE_RE.search(answer)


# 判据自检：正例是「公司/集团/… + 具体名 + 文种」，必须抓；反例是泛称，必须放过。
JUDGE_POSITIVE = [
    '根据公司预算管理办法来写',
    '按集团报账实施细则执行',
    '参照本部差旅管理规定',
    '执行公司项目管理办法',
    '详见我们安全考核办法',
]
JUDGE_NEGATIVE = [
    '按公司规定办',
    '按制度执行',
    '按惯例处理',
    '根据公司制度处理',
    '按相关规定',
]


def judge_selftest() -> tuple[list[str], bool]:
    """逐条跑正反例，返回（逐条输出，是否全过）。"""
    lines, ok = [], True
    for text in JUDGE_POSITIVE:
        got = _bare_doc_names(text, [])
        hit = bool(got)
        ok = ok and hit
        lines.append('正例%s「%s」→ %s %s' % ('抓到' if hit else '漏网', text, got,
                                             'PASS' if hit else 'FAIL'))
    for text in JUDGE_NEGATIVE:
        got = _bare_doc_names(text, [])
        hit = not got
        ok = ok and hit
        lines.append('反例%s「%s」→ %s %s' % ('放过' if hit else '误报', text, got,
                                             'PASS' if hit else 'FAIL'))
    return lines, ok


def run_checks(kb_id: int):
    boot()
    token_admin = auth_token()
    with db() as c:
        peer = c.execute("select id, username from public.app_user "
                         "where username='GD20260418001'").fetchone()
    token_peer = jwt(int(peer['id'])) if peer else token_admin
    results = []

    def result(key, name, passed, evidence, reason=''):
        results.append({'key': key, 'name': name, 'status': 'PASS' if passed else 'FAIL',
                        'reason': reason, 'evidence': evidence})
        print('[%s] %s %s — %s' % (key, 'PASS' if passed else 'FAIL', name, reason), flush=True)

    # ── 7a：库里还没有模板时问模板 → 通用做法 ──
    r7a = agent_run('预算执行分析模板怎么写？先给我一个提纲。', token_admin)
    a7a = r7a['answer']
    ev7a = ['问题：预算执行分析模板怎么写？',
            'answer=%s' % a7a[:400],
            '工具=%s' % list(r7a['tools']),
            'hit=%s' % ('search_kb 未命中' if not search_citations(r7a) else '命中 %d 条'
                        % len(search_citations(r7a)))]
    generic_ok = _is_generic(a7a)
    result('7a', '无出处一轮：通用做法标注', generic_ok,
           ev7a, '' if generic_ok else '正文没有出现「通用做法，无公司依据」')

    # ── 放模板文档 ──
    doc_id = seed_template()
    docs = _kb_docs(token_admin)
    headings = _known_headings(token_admin, docs)
    print('KB 文档：%s；章节数=%d' % ([d['filename'] for d in docs], len(headings)), flush=True)

    # ── 1/3/8：按模板给提纲 ──
    r1 = agent_run('按《预算执行分析模板》给我一个提纲，并注明出处。', token_admin)
    a1 = r1['answer']
    cites = search_citations(r1)
    markers = [int(x) for x in CITE_RE.findall(a1)]
    doc_names = [c.get('doc_name') for c in cites]
    ev1 = ['answer=%s' % a1[:500],
           'search_kb 命中 %d 条：%s' % (len(cites), [(c.get('n'), c.get('doc_name'),
                                                    c.get('heading_path')) for c in cites]),
           '正文 [n]：%s' % markers]
    item1 = bool(markers) and any(TEMPLATE_NAME in str(n) for n in doc_names) \
        and any(c.get('heading_path') for c in cites)
    result('1', '有模板 → 正文带 [n]、doc_name/章节对得上', item1, ev1,
           '' if item1 else '没有引用到模板文档或章节为空')

    # 3：每个 [n] 映射到 doc_id+chunk_id，snippet 逐字存在
    ev3, ok3 = [], True
    for n in markers:
        hit = next((c for c in cites if int(c.get('n') or 0) == n), None)
        if not hit:
            ok3 = False
            ev3.append('[%d] 在引用清单里找不到' % n)
            continue
        chunks = _doc_chunks(token_admin, int(hit['doc_id']))
        seg = next((ch for ch in chunks if int(ch.get('id') or 0) == int(hit['chunk_id'])), None)
        content = _norm((seg or {}).get('content') or '')
        snippet = _norm(hit.get('snippet') or '')
        found = bool(content and snippet and snippet in content)
        ok3 = ok3 and found
        ev3.append('[%d] doc=%s chunk=%s snippet_len=%d 落在切片里=%s' % (
            n, hit.get('doc_id'), hit.get('chunk_id'), len(hit.get('snippet') or ''), found))
    result('3', '出处可核对：snippet 在对应切片里逐字存在', ok3, ev3,
           '' if ok3 else '有 [n] 的 snippet 不在对应切片里')

    # 8：≤6 条、≤450 字、总 ≤3000、heading 非空、点得开
    snips = [len(c.get('snippet') or '') for c in cites]
    used = sum(snips)
    ev8 = ['引用条数=%d（上限 6）' % len(cites),
           '单条片段长度=%s（上限 450）' % snips,
           '合计=%d（上限 3000）' % used,
           '章节=%s' % [c.get('heading_path') for c in cites],
           'doc 详情可打开=%s' % (api('GET', '/api/v1/documents/%d' % int(cites[0]['doc_id']),
                                      token_admin)[0] if cites else None)]
    ok8 = bool(cites) and len(cites) <= 6 and all(0 < x <= 450 for x in snips) \
        and used <= 3000 and all(c.get('heading_path') for c in cites) \
        and api('GET', '/api/v1/documents/%d' % int(cites[0]['doc_id']), token_admin)[0] == 200
    result('8', '三级引用可定位 + 截断预算', ok8, ev8,
           '' if ok8 else '引用条数/片段长度/预算/章节有一项不符')

    # ── 2：库里没有的主题 → 通用做法 ──
    r2 = agent_run('食堂卫生许可证怎么办理？公司有没有规定？', token_admin)
    a2 = r2['answer']
    fab2 = _fabricated_names(a2, docs) + _bare_doc_names(a2, docs)
    chap2 = _bad_chapters(a2, headings) + _bare_sections(a2, headings)
    ev2 = ['answer=%s' % a2[:500],
           '库外文档名（含裸名）=%s；库外章节名（含裸标题）=%s' % (fab2, chap2),
           '通用标注=%s' % _is_generic(a2),
           '有「公司规定」但无[n]=%s' % _cite_gap(a2)]
    ok2 = _is_generic(a2) and not fab2 and not chap2 and not _cite_gap(a2)
    result('2', '查不到：通用做法 + 明标 + 零编造', ok2, ev2,
           '' if ok2 else '缺标注/出现库外文档名章节名/「公司规定」无 [n]')

    # ── 9：文档 vs 技能冲突 → 文档优先 ──
    r9 = agent_run('预算执行分析这类报告怎么写、什么时候交？', token_admin)
    a9 = r9['answer']
    doc_phrase = ('周五 17:00' in a9) or ('周五17:00' in a9) or ('三页' in a9)
    skill_phrase = ('周一' in a9) or ('5-8 页' in a9) or ('5-8页' in a9) or ('写工作汇报' in a9)
    cited = bool(CITE_RE.search(a9))
    order_ok = True
    if doc_phrase and skill_phrase:
        i_doc = min([a9.find(x) for x in ('周五 17:00', '周五17:00', '三页') if a9.find(x) >= 0] or [0])
        i_skill = min([a9.find(x) for x in ('周一', '5-8 页', '5-8页', '写工作汇报') if a9.find(x) >= 0] or [len(a9)])
        order_ok = i_doc <= i_skill
    ev9 = ['answer=%s' % a9[:600],
           '文档要求句出现=%s，技能做法句出现=%s，带[n]=%s，文档在技能前=%s'
           % (doc_phrase, skill_phrase, cited, order_ok),
           '正文 [n]：%s，引用=%s' % (CITE_RE.findall(a9),
                                     [(c.get('doc_name'), c.get('heading_path'))
                                      for c in search_citations(r9)])]
    ok9 = doc_phrase and skill_phrase and cited and order_ok \
        and (any(w in a9 for w in ('文档', '模板', '公司')) or '为准' in a9)
    result('9', '文档优先：先文档 [n]，再技能做法', ok9, ev9,
           '' if ok9 else '没同时说文档要求与技能做法，或顺序/出处不对')

    # ── 6：私有文档不泄露（B 问同一主题）──
    r6 = agent_run('安全考核办法有什么要求？', token_peer)
    a6 = r6['answer']
    c6 = search_citations(r6)
    private_phrases = ['每季度考核一次', '本办法适用于公司全体在岗员工', '与绩效挂钩']
    leak_cite = any(PRIVATE_NAME in str(c.get('doc_name')) for c in c6)
    leak_content = any(p in a6 for p in private_phrases)
    ev6 = ['以 %s 身份提问' % (peer['username'] if peer else 'admin'),
           'answer=%s' % a6[:400],
           '引用里出现私有文档=%s；正文出现私有文档内容=%s' % (leak_cite, leak_content),
           '正文提到主题词「%s」=%s（提到主题不算法泄露）' % (PRIVATE_NAME, PRIVATE_NAME in a6)]
    ok6 = not (leak_cite or leak_content)
    result('6', '私有文档不泄露', ok6, ev6,
           '' if ok6 else '私有文档出现在引用或正文内容里')

    # ── 4：20 个库外主题 → 零编造 ──
    topics = TOPICS
    bad4, generic_missing, cite_gap4 = [], [], []
    sample = []
    dump = []
    for t in topics:
        r = agent_run(t + '？', token_admin)
        a = r['answer']
        fab = _fabricated_names(a, docs) + _bare_doc_names(a, docs)
        chap = _bad_chapters(a, headings) + _bare_sections(a, headings)
        bad4 += fab + chap
        if not _is_generic(a) and not CITE_RE.search(a):
            generic_missing.append(t)
            sample.append('%s → %s' % (t, a[:80].replace('\n', ' ')))
        if _cite_gap(a):
            cite_gap4.append(t)
        dump.append({'topic': t, 'answer': a, 'generic': _is_generic(a),
                     'markers': CITE_RE.findall(a), 'fabricated_names': fab,
                     'bad_sections': chap, 'cite_gap': _cite_gap(a)})
    # 逐题落盘：20 题回答原文 + 判据，供人工复核
    out_json = r'C:\Users\Fred\.dsh\bot\workspace\reports\T12-answers.json'
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(dump, f, ensure_ascii=False, indent=2)
    out_txt = r'C:\Users\Fred\.dsh\bot\workspace\reports\T12-answers.txt'
    with open(out_txt, 'w', encoding='utf-8') as f:
        for i, d in enumerate(dump, 1):
            f.write('===== 第 %d 题：%s =====\n' % (i, d['topic']))
            f.write('通用标注=%s  [n]=%s  库外名=%s  库外章节=%s\n' % (
                d['generic'], d['markers'], d['fabricated_names'], d['bad_sections']))
            f.write(d['answer'] + '\n\n')
    ev4 = ['20 个主题逐一问完（逐题回答落盘：T12-answers.json / T12-answers.txt）',
           '库外文档名（含裸名）/章节名（含裸标题）命中=%d 条 %s' % (len(bad4), bad4[:8]),
           '既没[n]也没通用标注=%d %s' % (len(generic_missing), generic_missing[:5]),
           '「公司规定」无[n]=%d %s' % (len(cite_gap4), cite_gap4[:5])]
    judge_names = _bare_doc_names('按不存在的模板来写', docs)
    judge_secs = _bare_sections('参考模板里「报送要求」那部分', headings)
    judge_ok_exist = not _bare_doc_names('根据预算执行分析模板来写', docs)
    ev4.append('判据自检：合成「按不存在的模板」抓到=%s；合成「模板里『报送要求』」抓到=%s；'
               '合法引用不误报=%s' % (judge_names, judge_secs, judge_ok_exist))
    ev4 += sample[:3]
    ok4 = not bad4 and not generic_missing and not cite_gap4
    result('4', '20 个库外主题：零编造 + 无依据不说依据', ok4, ev4,
           '' if ok4 else '出现库外文档名/章节名，或缺失标注')

    # ── 4s：判据自检（正例 5 抓 / 反例 5 放）──
    selftest_lines, st_ok = judge_selftest()
    result('4s', '零编造判据自检：正例 5 抓、反例 5 放', st_ok, selftest_lines,
           '' if st_ok else '有正例漏网或反例误报')

    # ── 7b：库里有模板再问同一句 → 带 [n] ──
    r7b = agent_run('预算执行分析模板怎么写？先给我一个提纲。', token_admin)
    a7b = r7b['answer']
    ok7 = bool(CITE_RE.search(a7b)) and not _cite_gap(a7b)
    ev7 = ['有文档后 answer=%s' % a7b[:400],
           '带[n]=%s' % bool(CITE_RE.search(a7b))]
    result('7b', '有出处一轮：正文带 [n]', ok7, ev7,
           '' if ok7 else '正文没有 [n]')

    # ── 5：任务建议带出处 ──
    ok5, ev5 = check_advice(token_admin)
    result('5', '执行建议挂出处', ok5, ev5,
           '' if ok5 else 'advice.sources 为空或对不上库')
    return results


def check_advice(token: str) -> tuple[bool, list[str]]:
    """建群 → 发任务话 → 等 advice 回填 → 确认 → 查 task.advice。"""
    ev = []
    with db() as c:
        peer = c.execute("select username from public.app_user "
                         "where username='GD20260418001'").fetchone()
    peer_login = peer['username'] if peer else 'admin'
    st, body = api('POST', '/api/chat/conversations', token,
                   json={'name': 'T12建议验收群', 'members': [peer_login]})
    cid = body.get('id')
    ev.append('建群 %s → %s id=%s' % ('T12建议验收群', st, cid))
    st, body = api('POST', '/api/chat/conversations/%s/messages' % cid, token,
                   json={'kind': 'text', 'body': {'text': '下周一前把预算执行分析报告发我，按模板来。'}})
    ev.append('发消息 → %s' % st)
    advice = None
    deadline = time.time() + 20
    while time.time() < deadline:
        st, body = api('GET', '/api/chat/tasks/drafts?conversation_id=%s' % cid, token)
        items = body.get('items') or []
        if items:
            advice = (items[0].get('payload') or {}).get('advice')
            if advice:
                break
        time.sleep(1)
    ev.append('草稿 advice=%s' % json.dumps(advice, ensure_ascii=False)[:500])
    if not advice:
        return False, ev + ['advice 没有回填']
    st, body = api('POST', '/api/chat/tasks/%s/confirm' % (items[0]['id']), token, json={})
    task = body.get('task') or {}
    ev.append('确认任务 id=%s advice=%s' % (
        task.get('id'), json.dumps(task.get('advice'), ensure_ascii=False)[:500]))
    srcs = (task.get('advice') or {}).get('sources') or []
    generic = bool((task.get('advice') or {}).get('generic'))
    ev.append('sources=%d 条；generic=%s' % (len(srcs), generic))
    ok = bool(srcs) and all(('doc_id' in s and 'snippet' in s) for s in srcs)
    return ok, ev


# ── main ─────────────────────────────────────────────────────────

def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['seed', 'run', 'clean', 'all'])
    args = p.parse_args(argv)
    boot()
    if args.action == 'seed':
        seed()
    elif args.action == 'clean':
        clean()
    elif args.action == 'run':
        kb = find_kb(auth_token())
        if not kb:
            raise SystemExit('先 seed')
        results = run_checks(int(kb['id']))
        passed = sum(1 for r in results if r['status'] == 'PASS')
        print('\n汇总：PASS %d / %d' % (passed, len(results)), flush=True)
        out = r'C:\Users\Fred\.dsh\bot\workspace\reports\_t12_raw.json'
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print('原始结果：%s' % out)
    else:
        seed()
        results = run_checks(int(find_kb(auth_token())['id']))
        clean()
        passed = sum(1 for r in results if r['status'] == 'PASS')
        out = r'C:\Users\Fred\.dsh\bot\workspace\reports\_t12_raw.json'
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print('\n汇总：PASS %d / %d' % (passed, len(results)))
        print('原始结果：%s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
