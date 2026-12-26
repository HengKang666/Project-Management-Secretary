# -*- coding: utf-8 -*-
"""FND-01 / B01 验收：office schema 31 表（CASE-01 加 case_def/case_run）+ 旧表扩列 +
索引/约束 + 最小种子 + 幂等 + 健康检查。"""
from __future__ import annotations

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office.constants import DEFAULT_GRANTS, FUNCTION_CODES, USER_FUNCTION_CODES

EXPECTED_TABLES = set(office_init.EXPECTED_TABLES)


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _tables(schema: str) -> set[str]:
    return {r[0] for r in _q(
        'select table_name from information_schema.tables where table_schema=:s', s=schema)}


def _columns(schema: str, table: str) -> set[str]:
    return {r[0] for r in _q(
        'select column_name from information_schema.columns '
        'where table_schema=:s and table_name=:t', s=schema, t=table)}


def _indexes(schema: str) -> dict[str, str]:
    return {r[0]: r[1] for r in _q(
        'select indexname, indexdef from pg_indexes where schemaname=:s', s=schema)}


def _constraints(schema: str) -> set[str]:
    return {r[0] for r in _q(
        'select c.conname from pg_constraint c '
        'join pg_namespace n on n.oid = c.connamespace where n.nspname = :s', s=schema)}


def test_office_ensure_idempotent_and_all_tables_present():
    first = office_init.ensure()
    assert first['ok'] is True, first
    assert first['failed'] == []
    second = office_init.ensure()
    assert second['ok'] is True, second
    assert second['failed'] == []

    assert len(office_init.EXPECTED_TABLES) == 31
    tables = _tables('office')
    assert EXPECTED_TABLES <= tables
    assert len(tables) >= 31


def test_feedback_tables_are_field_union_of_both_designs():
    office_init.ensure()
    ev = _columns('office', 'feedback_event')
    # 后端设计骨架
    assert {'run_id', 'conversation_id', 'chat_message_id', 'user_id', 'user_login',
            'source', 'type', 'content', 'answer_snapshot', 'release_batch_id',
            'route_code', 'intent_rule_id', 'metric_refs', 'model'} <= ev
    # 记忆与反馈设计补充
    assert {'signal_type', 'channel', 'actor_ref', 'dedupe_key', 'processed', 'processed_at',
            'client_token', 'query_text', 'query_hash', 'payload', 'target_type', 'target_id',
            'session_id', 'agent_item_id', 'role_code', 'message_id', 'case_id'} <= ev

    case = _columns('office', 'feedback_case')
    assert {'event_id', 'type', 'category', 'title', 'detail', 'owner_login', 'status',
            'priority', 'owner_kind', 'reporter_user_id', 'reporter_login',
            'source_event_ids', 'duplicate_count', 'merged_into', 'repeat_of', 'dedupe_key',
            'sla_hours', 'due_at', 'reopen_count', 'reject_reason', 'resolution',
            'resolution_note', 'published_release_id', 'notified_at', 'created_by',
            'verified_by', 'published_by', 'first_triaged_at', 'assigned_at', 'fixing_at',
            'verified_at', 'published_at', 'rejected_at', 'target_ref'} <= case

    corr = _columns('office', 'correction_candidate')
    assert {'case_id', 'event_id', 'kind', 'target_type', 'target_id', 'target_code',
            'base_version', 'current_value', 'proposed_value', 'before_snapshot',
            'after_snapshot', 'diff_hash', 'evidence', 'status', 'proposed_by',
            'reviewed_by', 'reviewed_at', 'review_note', 'merged_release_id',
            'config_change_id', 'publish_ref'} <= corr

    evc = _columns('office', 'eval_case')
    assert {'source_feedback_case_id', 'case_id', 'event_id', 'correction_id', 'category',
            'cls', 'question', 'expected', 'expect', 'context', 'rubric', 'difficulty',
            'enabled', 'status', 'suite_id', 'last_run_id', 'last_passed', 'owner_login',
            'note', 'created_by'} <= evc

    cfg = _columns('office', 'config_change')
    assert {'change_kind', 'target_type', 'target_code', 'from_version', 'to_version',
            'diff', 'summary', 'reason', 'case_id', 'correction_id', 'eval_run_id',
            'eval_result', 'status', 'effective', 'requested_by', 'approved_by',
            'published_by', 'approved_at', 'published_at', 'rollback_of',
            'rolled_back_by'} <= cfg


def test_old_tables_extended():
    office_init.ensure()
    assert {'conversation_id', 'chat_message_id', 'intent_code', 'intent_rule_id',
            'confidence', 'route_trace', 'release_batch_id', 'answer_snapshot',
            'finished_at', 'context_version'} <= _columns('qa', 'agent_run')
    assert {'tool_def_id', 'action_run_id'} <= _columns('qa', 'agent_span')
    if 'eval_item' in _tables('qa'):
        assert 'case_id' in _columns('qa', 'eval_item')
    assert {'run_id', 'object_type', 'object_id', 'state_hash', 'risk_level',
            'need_second_confirm', 'second_confirmed_at', 'undo_tool'} <= _columns(
        'ad_chat', 'chat_action_draft')
    assert {'draft_id', 'run_id', 'token_id', 'object_type', 'object_id',
            'before_snapshot', 'after_snapshot', 'batch_id'} <= _columns('ad_chat', 'action_run')
    assert 'source_run_id' in _columns('ad_chat', 'chat_task')
    assert {'source', 'source_ref'} <= _columns('qa', 'agent_memory')


def test_indexes_and_constraints_present():
    office_init.ensure()
    idx = _indexes('office')
    for name in (
        'idx_ds_dataset_source', 'idx_ds_field_dataset', 'uk_ds_field_dataset_name',
        'uk_ds_object_map_active', 'idx_data_policy_dataset', 'idx_doc_policy',
        'uk_function_grant', 'idx_metric_version_status', 'idx_rule_version_status',
        'idx_intent_rule_enabled', 'idx_tool_def_kind', 'uk_tool_policy_subject',
        'uk_cfg_release_domain_ver', 'idx_cfg_release_batch', 'idx_config_gap_status',
        'uk_run_citation', 'idx_module_run_id', 'idx_action_token_expires',
        'uk_action_gate_run_gate', 'uk_feedback_event_token', 'idx_feedback_event_signal',
        'uk_feedback_case_dedupe', 'idx_correction_case', 'idx_eval_case_status',
        'idx_config_change_target',
    ):
        assert name in idx, '缺索引：%s' % name

    # 关键“部分唯一索引”的 WHERE 语义
    assert 'WHERE (client_token' in idx['uk_feedback_event_token']
    assert "status <> ALL" in idx['uk_feedback_case_dedupe'] or 'status NOT IN' in idx['uk_feedback_case_dedupe']
    assert 'effective_to IS NULL' in idx['uk_tool_policy_subject']
    assert 'effective_to IS NULL' in idx['uk_ds_object_map_active']
    assert "WHERE" in idx['idx_action_token_expires']
    assert "'active'::text" in idx['idx_action_token_expires']

    cons = _constraints('office')
    for name in (
        'uk_function_grant', 'uk_metric_version', 'uk_rule_version', 'uk_run_citation',
        'uk_action_gate_run_gate', 'uk_cfg_release_domain_ver',
        'ck_feedback_event_source', 'ck_feedback_event_channel', 'ck_feedback_event_signal',
        'ck_feedback_event_processed', 'ck_feedback_case_category', 'ck_feedback_case_status',
        'ck_feedback_case_priority', 'ck_feedback_case_merged',
        'ck_correction_status', 'ck_correction_target', 'ck_eval_case_status',
        'ck_config_change_kind', 'ck_config_change_status', 'ck_config_change_effective',
    ):
        assert name in cons, '缺约束：%s' % name


def test_seed_function_grants_and_idempotent():
    office_init.ensure()
    rows = {(r[0], r[1]): bool(r[2]) for r in _q(
        'select role_code, function_code, allowed from office.function_grant')}
    assert set(FUNCTION_CODES) == {c for (r, c), ok in rows.items() if r == 'admin' and ok}
    assert set(USER_FUNCTION_CODES) == {c for (r, c), ok in rows.items() if r == 'user' and ok}
    assert 'office.admin.config' not in USER_FUNCTION_CODES
    assert len(rows) == len(DEFAULT_GRANTS)

    office_init.ensure()
    n = int(_q('select count(*) from office.function_grant')[0][0])
    assert n == len(DEFAULT_GRANTS), '重复 ensure 不应产生重复授予'


def test_health_reports_office_ready():
    office_init.ensure()
    h = office_init.health()
    assert h['ok'] is True, h
    assert h['schema'] == 'office'
    assert h['expected'] == 31
    assert h['missing'] == []
    assert h['tables'] >= 31
    assert h['function_grants'] == len(DEFAULT_GRANTS)
