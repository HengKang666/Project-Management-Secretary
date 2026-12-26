# -*- coding: utf-8 -*-
"""MOD-01（B08）知识问答：引用/原文接口、doc_policy 叠加、未命中明说、功能码。"""
from __future__ import annotations

import pytest
from sqlalchemy import text

import _mod01 as H
from app.core.database import chat_engine

USER = H.Actor('mod01_user', 8901)
OTHER = H.Actor('mod01_other', 8902)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    H.clean()
    H.seed()
    monkeypatch.setattr('app.agent.llm.chat_text', H.ok_llm)
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    return H.make_client(holder)


def _seed_doc(visibility='public', owner=9999, fname='MOD01验收制度.txt'):
    with chat_engine.begin() as conn:
        kb = int(conn.execute(text(
            "INSERT INTO kb.knowledge_base (name, embedding_model, embedding_dim, chunk_size, "
            "chunk_overlap, status, qa_enabled) VALUES ('MOD01-KB', 'mock', 1024, 512, 64, "
            "'active', false) RETURNING id")).scalar())
        doc = int(conn.execute(text(
            "INSERT INTO kb.document (kb_id, version_no, is_active, filename, file_ext, "
            "file_size, storage_path, content_hash, parse_status, has_conflict, chunk_count, "
            "visibility, owner_id) VALUES (:kb, 1, true, :fn, 'txt', 1, '', '', 'ready', "
            "false, 1, :vis, :own) RETURNING id"),
            {'kb': kb, 'fn': fname, 'vis': visibility, 'own': owner}).scalar())
        chunk = int(conn.execute(text(
            "INSERT INTO kb.document_chunk (doc_id, kb_id, chunk_index, content, heading_path, "
            "embedding_model, is_retrievable) VALUES (:d, :k, 0, :c, '第三章 验收', 'mock', "
            "true) RETURNING id"),
            {'d': doc, 'k': kb,
             'c': '设备验收应提交验收单、发票、合同；验收完成后归档。'}).scalar())
    return kb, doc, chunk


def _patch_hit(monkeypatch, doc_id, chunk_id, doc_name='MOD01验收制度.txt', version=2):
    def fake(actor=None, query='', top_k=6, kb_ids=None, **kw):
        return {'hit': True, 'total': 1, 'truncated': False, 'note': '',
                'citations': [{'n': 1, 'doc_id': doc_id, 'chunk_id': chunk_id,
                               'doc_name': doc_name, 'version_no': version,
                               'effective_date': '2026-01-01',
                               'heading_path': '第三章 验收',
                               'snippet': '设备验收应提交验收单、发票、合同；验收完成后归档。',
                               'has_conflict': False}]}

    monkeypatch.setattr('app.services.kb_citations.search_citations', fake)


def test_kb_ask_citation_endpoint_and_doc_policy(client, holder, monkeypatch):
    _kb, doc, chunk = _seed_doc(visibility='public', owner=9999)
    _patch_hit(monkeypatch, doc, chunk)
    r = client.post('/api/office/knowledge/ask', json={'question': '设备验收要哪些材料'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok' and body['hit'] is True
    assert '设备验收应提交验收单' in body['answer']
    assert 'MOD01验收制度.txt' in body['answer'] and '第三章 验收' in body['answer']
    cites = body['citations']
    assert len(cites) == 1 and cites[0]['doc_id'] == doc and cites[0]['chunk_id'] == chunk
    assert cites[0]['seq'] == 1 and cites[0]['title'] == 'MOD01验收制度.txt'
    assert cites[0]['version_no'] == '2'
    run_id = body['run_id']
    with chat_engine.connect() as conn:
        assert conn.execute(text(
            'SELECT count(*) FROM office.run_citation WHERE run_id = CAST(:r AS uuid)'),
            {'r': run_id}).scalar_one() == 1
        mr = conn.execute(text(
            "SELECT output FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'kb'"), {'r': run_id}).mappings().one()
        assert mr['output']['facts']['kb']['hit'] is True
        assert conn.execute(text(
            'SELECT count(*) FROM qa.agent_run WHERE id = CAST(:r AS uuid)'),
            {'r': run_id}).scalar_one() == 1
    # 引用原文（本人）
    cid = cites[0]['id']
    got = client.get('/api/office/citations/%d' % cid)
    assert got.status_code == 200, got.text
    assert got.json()['content'] == '设备验收应提交验收单、发票、合同；验收完成后归档。'
    # 非 run 本人 → 404（不泄露）
    holder['actor'] = OTHER
    assert client.get('/api/office/citations/%d' % cid).status_code == 404
    holder['actor'] = USER
    # AC-56：doc_policy deny 后同一条引用也不可见
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO office.doc_policy (doc_id, subject_type, subject_value, effect, "
            "enabled, updated_by) VALUES (:d, 'role', 'user', 'deny', 1, 'mod01_test')"),
            {'d': doc})
    hidden = client.get('/api/office/citations/%d' % cid)
    assert hidden.status_code == 404
    assert hidden.json()['detail']['code'] == 'CITATION_NOT_FOUND'


def test_kb_not_found_says_no_basis_no_filename(client, monkeypatch):
    def fake(actor=None, query='', top_k=6, kb_ids=None, **kw):
        return {'hit': False, 'total': 0, 'citations': [], 'truncated': False,
                'note': '知识库没有检索到相关资料'}

    monkeypatch.setattr('app.services.kb_citations.search_citations', fake)
    r = client.post('/api/office/knowledge/ask', json={'question': '设备验收要哪些材料'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['hit'] is False and body['status'] == 'not_found'
    assert '没查到' in body['answer'] and '通用做法，无公司依据' in body['answer']
    assert body['citations'] == []
    assert '《' not in body['answer'] and '》' not in body['answer']


def test_kb_function_permission_denied(client, holder):
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
            "VALUES ('mod01_nokb', 'office.module.kb', false, 'mod01_test') "
            "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
            "updated_by = 'mod01_test'"))
    holder['actor'] = H.Actor('mod01_nokb', 8903, role='mod01_nokb')
    r = client.post('/api/office/knowledge/ask', json={'question': '设备验收要哪些材料'})
    assert r.status_code == 403
    assert r.json()['detail']['function_code'] == 'office.module.kb'
