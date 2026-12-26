# -*- coding: utf-8 -*-
"""写操作规则关（QA-FIX-03 / P1-1）：草稿预览与执行器第 3 关共用。

用真实改前/改后 facts 调 `office.rules.evaluate(kind='prescreen', object_type=...)`：
命中任一条 prescreen 规则 => blocked=True（规则本身即阻断级预审）；
无规则/未命中 => blocked=False；规则求值异常记 errors，不隐藏。
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)


def merge_facts(before, after) -> dict:
    """改前 + 改后合并成规则事实（after 覆盖 before；另保留 before/after 子对象）。"""
    facts: dict = {}
    if isinstance(before, dict):
        facts.update(before)
    if isinstance(after, dict):
        facts.update(after)
    if isinstance(before, dict):
        facts.setdefault('before', before)
    if isinstance(after, dict):
        facts.setdefault('after', after)
    return facts


def _basis_text(f: dict) -> str:
    code = str(f.get('rule_code') or '')
    ver = f.get('rule_version')
    sev = str(f.get('severity') or '')
    bits = [code + (' v%s' % ver if ver is not None else '') + ('（%s）' % sev if sev else '')]
    msg = str(f.get('message') or '').strip()
    if msg:
        bits.append('：' + msg)
    thr = f.get('threshold')
    if thr is not None and thr != {}:
        text = thr if isinstance(thr, str) else json.dumps(thr, ensure_ascii=False)
        bits.append('；阈值 ' + text)
    basis = f.get('basis') or {}
    clause = str(basis.get('clause') or '').strip()
    doc = str(basis.get('doc_name') or '').strip()
    if clause or doc:
        bits.append('；条款：' + ' '.join(x for x in (doc, clause) if x))
    return ''.join(bits)


def _basis(findings: list[dict]) -> dict:
    rules, docs = [], []
    for f in findings:
        rules.append(_basis_text(f))
        b = f.get('basis') or {}
        doc = str(b.get('doc_name') or '').strip()
        clause = str(b.get('clause') or '').strip()
        if doc or clause:
            text = ' '.join(x for x in (doc, clause) if x)
            if text not in docs:
                docs.append(text)
    return {'rules': rules, 'docs': docs}


def evaluate(actor, facts: dict | None, object_type: str = '') -> dict:
    """返回 {status, blocked, findings, errors, checked_rules, basis}。"""
    try:
        from app.office import rules as office_rules

        res = office_rules.evaluate('prescreen', actor, facts=facts or {},
                                    object_type=(object_type or None))
    except Exception as exc:                            # noqa: BLE001 - 规则引擎异常不隐藏
        logger.warning('write rule gate evaluate failed: %s', exc)
        return {'status': 'error', 'blocked': False, 'findings': [], 'checked_rules': [],
                'errors': [{'code': 'RULE_EVAL_FAILED',
                            'message': '%s: %s' % (type(exc).__name__, str(exc)[:200])}],
                'basis': {'rules': [], 'docs': []}}
    findings = list(res.get('findings') or [])
    errors = list(res.get('errors') or [])
    checked = list(res.get('checked_rules') or [])
    return {'status': res.get('status') or 'ok', 'blocked': bool(findings),
            'findings': findings, 'errors': errors, 'checked_rules': checked,
            'basis': _basis(findings)}


def gate_status(result: dict) -> str:
    if result.get('blocked'):
        return 'failed'
    if result.get('errors'):
        return 'warned'
    return 'passed'
