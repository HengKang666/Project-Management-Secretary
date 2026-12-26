# -*- coding: utf-8 -*-
"""CORE-02 / B03 验收：功能码、数据范围解析、字段脱敏、doc_policy 叠加、管理接口。"""
from __future__ import annotations

import json
import time
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.core.database import SessionLocal, chat_engine
from app.office import init as office_init
from app.office import policy as office_policy
from app.office.constants import FUNCTION_CODES, USER_FUNCTION_CODES


class FakeActor:
    type = 'user'

    def __init__(self, username: str = 'core02_user', role_codes=('user',),
                 is_admin: bool = False, user_id: int = 200, permissions=()):
        self.username = username
        self.display_name = username
        self.role_codes = list(role_codes)
        self.is_admin = is_admin
        self.user_id = user_id
        self.permissions = set(permissions)
        self.role_ids = []


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _exec(sql: str, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _clean_perm():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.doc_policy WHERE updated_by IN ('core02_admin','core02-test')"))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by IN ('core02_admin','core02-test')"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'core02_admin'"))
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T-CORE02-%'"))
        conn.execute(text("DELETE FROM kb.document WHERE filename LIKE 'T-CORE02-%'"))
        conn.execute(text("DELETE FROM kb.knowledge_base WHERE name = 'T-CORE02-KB'"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE action IN ('grant.update','policy.update')"))
    # 恢复被改/被删的种子授予（先删的已删，ensure 用 ON CONFLICT DO NOTHING 补回默认值）
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def clean_perm_state():
    _clean_perm()
    yield
    _clean_perm()


def _who(monkeypatch, login: str, **overrides):
    """把 identity.who 固定成测试身份（不连 MySQL）。"""
    from app.services import identity

    base = {
        'login': login, 'name': login, 'employee_id': 1, 'dept_id': 0,
        'roles': [], 'level': -1, 'dept_chain': [], 'dept_subtree': [],
        'unit_ids': [], 'station_ids': [], 'subtree_station_ids': [],
    }
    base.update(overrides)
    monkeypatch.setattr(identity, 'who', lambda _login: dict(base))
    return base


def _who_map(monkeypatch, mapping: dict[str, dict]):
    from app.services import identity

    def fake(login):
        d = mapping.get(login) or {}
        out = {'login': login, 'name': login, 'employee_id': 1, 'dept_id': 0,
               'roles': [], 'level': -1, 'dept_chain': [], 'dept_subtree': [],
               'unit_ids': [], 'station_ids': [], 'subtree_station_ids': []}
        out.update(d)
        return out

    monkeypatch.setattr(identity, 'who', fake)


def _seed_dataset() -> dict:
    with chat_engine.begin() as conn:
        sid = int(conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, status, enabled)
            VALUES ('T-CORE02-SRC', 'CORE02 源', 'db', 'active', 1)
            RETURNING id""")).scalar())
        did = int(conn.execute(text("""
            INSERT INTO office.ds_dataset (source_id, code, name, kind, locator, status, enabled)
            VALUES (:s, 'T-CORE02-WO', 'CORE02 工单', 'db_view',
                    CAST(:loc AS jsonb), 'active', 1)
            RETURNING id"""), {'s': sid, 'loc': json.dumps({'schema': 'dlj_data',
                                                           'view_or_table': 't_power_ai_work_order'})}).scalar())
    return {'source_id': sid, 'dataset_id': did, 'code': 'T-CORE02-WO'}


def _add_data_policy(*, dataset_id: int | None, subject_type: str = 'user',
                     subject_value: str = 'sz010', metric_code: str | None = None,
                     scope_kind: str = 'all', scope_expr=None, field_masks=None,
                     row_limit: int = 2000, enabled: bool = True,
                     updated_by: str = 'core02-test') -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.data_policy
                (subject_type, subject_value, dataset_id, metric_code, scope_kind,
                 scope_expr, field_masks, row_limit, enabled, updated_by)
            VALUES (:st, :sv, :di, :mc, :sk, CAST(:expr AS jsonb), CAST(:masks AS jsonb),
                    :rl, :en, :by)
            RETURNING id"""), {
            'st': subject_type, 'sv': subject_value, 'di': dataset_id,
            'mc': metric_code, 'sk': scope_kind,
            'expr': json.dumps(scope_expr if scope_expr is not None else []),
            'masks': json.dumps(field_masks or {}), 'rl': row_limit,
            'en': 1 if enabled else 0, 'by': updated_by,
        }).scalar())


# ── 1. 功能权限 ─────────────────────────────────────────────────────────

def test_function_allowed_admin_user_and_hr_role_inherit(monkeypatch):
    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True, user_id=1)
    user = FakeActor('xgsyjb003', role_codes=('user',))
    _who_map(monkeypatch, {'xgsyjb003': {'roles': ['cto']}})

    assert office_policy.function_allowed(admin, 'office.admin.config') is True
    assert office_policy.function_allowed(admin, 'office.admin.eval') is True
    assert office_policy.function_allowed(admin, 'office.module.kb') is True
    for code in FUNCTION_CODES:
        assert office_policy.function_allowed(admin, code) is True

    # user 基础：8 个模块 + home/chat 有，管理码无
    assert office_policy.function_allowed(user, 'office.home') is True
    assert office_policy.function_allowed(user, 'office.module.data_query') is True
    assert office_policy.function_allowed(user, 'office.module.kb') is True
    assert office_policy.function_allowed(user, 'office.admin.config') is False
    # 未配置的 HR 角色 cto 继承 user
    assert office_policy.function_allowed(user, 'office.module.analysis') is True

    eff = office_policy.effective_functions(user)
    assert set(eff) == set(FUNCTION_CODES)
    assert [c for c in USER_FUNCTION_CODES if not eff[c]] == []
    assert eff['office.admin.config'] is False

    # 可配置收窄：cto 对 kb 显式 false，覆盖 user 的 true
    _exec("""INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by)
             VALUES ('cto', 'office.module.kb', false, 'core02_admin')""")
    assert office_policy.function_allowed(user, 'office.module.kb') is False
    # 可配置放开：cto 显式拿到管理审计码（user 没有）
    _exec("""INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by)
             VALUES ('cto', 'office.admin.audit', true, 'core02_admin')""")
    assert office_policy.function_allowed(user, 'office.admin.audit') is True
    # 实时生效：直接改表后立刻反映（无缓存）
    _exec("""UPDATE office.function_grant SET allowed = true
             WHERE role_code = 'cto' AND function_code = 'office.module.kb'""")
    assert office_policy.function_allowed(user, 'office.module.kb') is True


def test_require_function_dependency(monkeypatch):
    from fastapi import HTTPException

    _who_map(monkeypatch, {'xgsyjb003': {'roles': ['cto']}})
    checker = office_policy.require_function('office.admin.config')
    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True, user_id=1)
    assert checker(actor=admin) is admin
    user = FakeActor('xgsyjb003', role_codes=('user',))
    with pytest.raises(HTTPException) as exc:
        checker(actor=user)
    assert exc.value.status_code == 403
    assert exc.value.detail['code'] == 'FUNCTION_FORBIDDEN'
    assert exc.value.detail['function_code'] == 'office.admin.config'
    # 不存在的功能码一律拒绝
    assert office_policy.function_allowed(admin, 'office.no.such') is False


# ── 2. identity 的组织范围字段 ──────────────────────────────────────────

def test_identity_who_adds_scope_fields_and_helpers(monkeypatch):
    from app.services import identity

    monkeypatch.setattr(identity, 'CACHE', {})
    monkeypatch.setattr(identity, 'DEPT_PARENT', {39: 13, 13: 1, 11: 1, 35: 11, 36: 11, 1: 0})
    monkeypatch.setattr(identity, 'DEPT_NAME', {39: '关庙供电所', 13: '广水供电公司', 1: '随州市供电所'})
    monkeypatch.setattr(identity, 'COUNTIES_BY_DEPT', {
        13: [{'id': 1, 'name': '广水市供电公司', 'dept_id': 13}],
        11: [{'id': 2, 'name': '随县供电公司', 'dept_id': 11}],
    })
    monkeypatch.setattr(identity, 'STATIONS_BY_DEPT', {
        39: [{'id': 25, 'name': '关庙供电所', 'dept_id': 39}],
        35: [{'id': 21, 'name': '某供电所', 'dept_id': 35}],
    })
    monkeypatch.setattr(identity, 'ORG_AT', [time.time()])
    monkeypatch.setattr(identity, '_from_business_db', lambda login: {
        'login': login, 'name': '张三', 'employee_id': 1, 'dept_id': 39,
        'roles': ['sz'], 'level': 0,
    })
    assert identity.dept_subtree(11) == [11, 35, 36]
    assert identity.county_ids_for_depts([39, 13, 1]) == [1]
    assert identity.station_ids_for_depts([39, 35, 13]) == [25, 21]

    ident = identity.who('sz010')
    assert ident['dept_chain'] == [39, 13, 1]
    assert ident['dept_subtree'] == [39]
    assert ident['unit_ids'] == [1]
    assert ident['station_ids'] == [25]
    assert ident['subtree_station_ids'] == [25]
    # 缓存命中（同一对象）
    assert identity.who('sz010') is ident


# ── 3. 数据范围解析 ─────────────────────────────────────────────────────

def test_data_scope_user_org_role_all_priority(monkeypatch):
    ds = _seed_dataset()
    did = ds['dataset_id']
    _who_map(monkeypatch, {
        'sz010': {'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
                  'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
                  'subtree_station_ids': [25]},
        'xgsyjb003': {'dept_id': 13, 'roles': ['cto'], 'dept_chain': [13, 1],
                      'dept_subtree': [13, 35, 36], 'unit_ids': [1], 'station_ids': [],
                      'subtree_station_ids': [25, 21]},
        'other_cto': {'dept_id': 11, 'roles': ['cto'], 'dept_chain': [11, 1],
                      'dept_subtree': [11, 35, 36], 'unit_ids': [2], 'station_ids': [],
                      'subtree_station_ids': [21]},
    })
    p_all = _add_data_policy(dataset_id=did, subject_type='all', subject_value='',
                             scope_kind='all')
    p_role = _add_data_policy(dataset_id=did, subject_type='role', subject_value='cto',
                              scope_kind='dept_tree')
    p_org = _add_data_policy(dataset_id=did, subject_type='org', subject_value='13',
                             scope_kind='unit')
    p_user = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                              scope_kind='org', row_limit=1500,
                              field_masks={'budget_total': 'amount_hide'})

    sz = FakeActor('sz010', role_codes=('user',))
    d = office_policy.resolve_data_scope(sz, dataset_code=ds['code'])
    assert d.allowed is True and d.policy_id == p_user
    assert d.subject_type == 'user' and d.scope_kind == 'org'
    assert d.org_ids == [25] and d.unit_ids == []
    assert d.dept_ids == [39]
    assert d.row_limit == 1500
    assert d.field_masks == {'budget_total': 'amount_hide'}
    assert d.row_filter_spec() == {
        'mode': 'org_ids', 'org_ids': [25], 'unit_ids': [], 'dept_ids': [39],
        'conditions': [], 'row_limit': 1500, 'field_masks': {'budget_total': 'amount_hide'}}

    # 县公司账号：org 13（rank 3）优先于 role cto（rank 2）与 all
    xg = FakeActor('xgsyjb003', role_codes=('user',))
    d2 = office_policy.resolve_data_scope(xg, dataset_code=ds['code'])
    assert d2.allowed and d2.policy_id == p_org and d2.subject_type == 'org'
    assert d2.scope_kind == 'unit' and d2.unit_ids == [1] and d2.org_ids == []

    # 另一个县的 cto：没有 org/user 命中 → 落到 role cto 的 dept_tree
    other = FakeActor('other_cto', role_codes=('user',))
    d3 = office_policy.resolve_data_scope(other, dataset_code=ds['code'])
    assert d3.allowed and d3.policy_id == p_role and d3.subject_type == 'role'
    assert d3.scope_kind == 'dept_tree' and d3.org_ids == [21]
    assert d3.dept_ids == [11, 35, 36]

    # 停用 user 策略后，sz010 落到 org 13 的 unit 策略
    _exec('UPDATE office.data_policy SET enabled = 0 WHERE id = :i', i=p_user)
    d4 = office_policy.resolve_data_scope(sz, dataset_code=ds['code'])
    assert d4.allowed and d4.policy_id == p_org and d4.unit_ids == [1]
    # 只剩 all 时（停用 role/org）：拿到 all
    _exec('UPDATE office.data_policy SET enabled = 0 WHERE id IN (:a, :b)',
          a=p_role, b=p_org)
    d5 = office_policy.resolve_data_scope(sz, dataset_code=ds['code'])
    assert d5.allowed and d5.policy_id == p_all and d5.all_scope is True
    assert d5.row_filter_spec()['mode'] == 'all'


def test_data_scope_metric_specific_beats_dataset_default(monkeypatch):
    ds = _seed_dataset()
    did = ds['dataset_id']
    _who_map(monkeypatch, {'sz010': {
        'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
        'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
        'subtree_station_ids': [25]}})
    p_ds = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                            scope_kind='org')
    p_metric = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                                metric_code='T-CORE02-M', scope_kind='unit')
    actor = FakeActor('sz010', role_codes=('user',))
    dm = office_policy.resolve_data_scope(actor, dataset_code=ds['code'],
                                          metric_code='T-CORE02-M')
    assert dm.allowed and dm.policy_id == p_metric and dm.metric_code == 'T-CORE02-M'
    assert dm.unit_ids == [1] and dm.org_ids == []
    assert dm.row_filter_spec()['mode'] == 'unit_ids'
    dds = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert dds.allowed and dds.policy_id == p_ds and dds.org_ids == [25]
    # 另一个指标没有专属策略 → 用数据集默认
    other = office_policy.resolve_data_scope(actor, dataset_code=ds['code'],
                                            metric_code='T-CORE02-OTHER')
    assert other.allowed and other.policy_id == p_ds


def test_data_scope_no_policy_disabled_self_empty_and_bad_dataset(monkeypatch):
    ds = _seed_dataset()
    did = ds['dataset_id']
    _who_map(monkeypatch, {
        'sz010': {'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
                  'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
                  'subtree_station_ids': [25]},
        'city': {'dept_id': 1, 'roles': [], 'dept_chain': [1], 'dept_subtree': [1],
                 'unit_ids': [], 'station_ids': [], 'subtree_station_ids': []},
    })
    actor = FakeActor('sz010', role_codes=('user',))
    d = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert d.allowed is False and d.status == 403
    assert d.code == 'DATA_SCOPE_FORBIDDEN' and d.reason == 'NO_POLICY'
    with pytest.raises(office_policy.PolicyError) as exc:
        office_policy.require_data_scope(actor, dataset_code=ds['code'])
    assert exc.value.status == 403 and exc.value.code == 'DATA_SCOPE_FORBIDDEN'
    assert exc.value.detail['reason'] == 'NO_POLICY'

    # 停用的策略不算命中
    _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                     scope_kind='all', enabled=False)
    assert office_policy.resolve_data_scope(actor, dataset_code=ds['code']).reason == 'NO_POLICY'

    # self：业务表不可用 → 拒绝
    p_self = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                              scope_kind='self')
    d_self = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert d_self.allowed is False and d_self.policy_id == p_self
    assert d_self.reason == 'SELF_SCOPE_UNSUPPORTED'
    _exec('DELETE FROM office.data_policy WHERE id = :i', i=p_self)

    # 市级账号没有 unit / station 映射：策略命中但解析为空 → 拒绝
    p_unit = _add_data_policy(dataset_id=did, subject_type='user', subject_value='city',
                              scope_kind='unit')
    city = FakeActor('city', role_codes=('user',))
    d_city = office_policy.resolve_data_scope(city, dataset_code=ds['code'])
    assert d_city.allowed is False and d_city.reason == 'EMPTY_SCOPE'
    _exec('DELETE FROM office.data_policy WHERE id = :i', i=p_unit)

    # 数据集未登记
    d_bad = office_policy.resolve_data_scope(actor, dataset_code='T-CORE02-NOT-EXIST')
    assert d_bad.allowed is False and d_bad.reason == 'DATASET_NOT_FOUND'
    # 不接受调用方（前端）传范围参数
    with pytest.raises(TypeError):
        office_policy.resolve_data_scope(actor, dataset_code=ds['code'], scope_kind='all')


def test_data_scope_custom_and_expr_validation(monkeypatch):
    ds = _seed_dataset()
    did = ds['dataset_id']
    _who_map(monkeypatch, {'sz010': {
        'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
        'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
        'subtree_station_ids': [25]}})
    expr = [
        {'field': 'power_station_id', 'op': 'in', 'value_from': 'user.station_ids'},
        {'field': 'county_company_id', 'op': 'in', 'value_from': 'user.unit_ids'},
        {'field': 'year', 'op': '>=', 'value_from': 'literal', 'value': '2024'},
        {'field': 'dept_path', 'op': 'in', 'value_from': 'user.dept_chain'},
        {'field': 'deleted_at', 'op': 'is_null'},
    ]
    p = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                         scope_kind='custom', scope_expr=expr)
    actor = FakeActor('sz010', role_codes=('user',))
    d = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert d.allowed and d.policy_id == p and d.scope_kind == 'custom'
    assert d.org_ids == [] and d.unit_ids == []
    assert d.conditions == [
        {'field': 'power_station_id', 'op': 'in', 'value': [25]},
        {'field': 'county_company_id', 'op': 'in', 'value': [1]},
        {'field': 'year', 'op': '>=', 'value': '2024'},
        {'field': 'dept_path', 'op': 'in', 'value': [39, 13, 1]},
        {'field': 'deleted_at', 'op': 'is_null', 'value': None},
    ]
    assert d.row_filter_spec()['mode'] == 'custom'
    assert d.row_filter_spec()['conditions'] == d.conditions
    _exec('DELETE FROM office.data_policy WHERE id = :i', i=p)

    # between 字面量
    p_btw = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                             scope_kind='custom', scope_expr=[
                                 {'field': 'year', 'op': 'between', 'value_from': 'literal',
                                  'value': ['2024', '2026']}])
    d2 = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert d2.allowed and d2.conditions == [
        {'field': 'year', 'op': 'between', 'value': ['2024', '2026']}]
    _exec('DELETE FROM office.data_policy WHERE id = :i', i=p_btw)

    # 空 custom → 拒绝
    p_empty = _add_data_policy(dataset_id=did, subject_type='user', subject_value='sz010',
                               scope_kind='custom', scope_expr=[])
    d3 = office_policy.resolve_data_scope(actor, dataset_code=ds['code'])
    assert d3.allowed is False and d3.reason == 'BAD_SCOPE_EXPR'
    _exec('DELETE FROM office.data_policy WHERE id = :i', i=p_empty)

    # 非法 op / value_from 在 validate_scope_expr 就拒绝
    with pytest.raises(office_policy.PolicyError) as e1:
        office_policy.validate_scope_expr([{'field': 'x', 'op': 'drop', 'value_from': 'literal',
                                            'value': 1}])
    assert e1.value.code == 'BAD_SCOPE_EXPR'
    with pytest.raises(office_policy.PolicyError) as e2:
        office_policy.validate_scope_expr([{'field': 'x', 'op': '=', 'value_from': 'user.raw_sql',
                                            'value': 1}])
    assert e2.value.code == 'BAD_SCOPE_EXPR'
    with pytest.raises(office_policy.PolicyError):
        office_policy.validate_scope_expr([{'field': '', 'op': '=', 'value': 1}])


# ── 4. 字段脱敏 ─────────────────────────────────────────────────────────

def test_mask_fields_rules_and_secret_default_hidden():
    rows = [{
        'name': '张三',
        'phone': '13812345678',
        'id_no': '420123199001011234',
        'secret_note': '绝密内容',
        'amount': Decimal('12345.67'),
        'card': '6222021234567890',
        'email': 'a@b.c',
    }]
    fields = [
        {'source_name': 'phone', 'sensitive_level': 'sensitive', 'mask_rule': 'mask_middle'},
        {'source_name': 'id_no', 'sensitive_level': 'secret', 'mask_rule': 'none'},
        {'source_name': 'secret_note', 'sensitive_level': 'secret', 'mask_rule': 'none'},
        {'source_name': 'amount', 'sensitive_level': 'internal', 'mask_rule': 'none'},
        {'source_name': 'card', 'sensitive_level': 'internal', 'mask_rule': 'last4'},
        {'source_name': 'email', 'sensitive_level': 'sensitive', 'mask_rule': 'none'},
        {'source_name': 'name', 'sensitive_level': 'internal', 'mask_rule': 'none'},
    ]
    out = office_policy.mask_fields(
        rows, masks={'amount': 'round_100', 'phone': 'mask_middle'}, fields=fields)
    r = out[0]
    assert r['name'] == '张三'
    assert r['phone'] == '138****5678'
    assert r['id_no'] is None                      # secret 默认不出
    assert r['secret_note'] is None
    assert r['amount'] == '12300'                  # round_100
    assert r['card'] == '************7890'         # last4
    assert r['email'] == '***'                     # sensitive 且未配规则默认 asterisk
    assert rows[0]['phone'] == '13812345678'       # 不改原对象

    # 策略 masks 覆盖 ds_field 规则；secret 不能被 masks 解除
    out2 = office_policy.mask_fields(
        rows, masks={'phone': 'hide', 'id_no': 'none', 'amount': 'amount_hide'}, fields=fields)
    assert out2[0]['phone'] is None
    assert out2[0]['id_no'] is None
    assert out2[0]['amount'] is None
    # 单靠 masks（无 fields）也能脱敏
    out3 = office_policy.mask_fields(rows, masks={'card': 'asterisk', 'name': 'hide'})
    assert out3[0]['card'] == '***' and out3[0]['name'] is None
    # 手机号太短/证件号 last4 短串保守打码
    assert office_policy.mask_fields([{'p': '123'}], masks={'p': 'last4'})[0]['p'] == '***'
    assert office_policy.mask_fields([{'p': '12345'}], masks={'p': 'mask_middle'})[0]['p'] == '1**5'
    assert office_policy.mask_fields([{'p': '12'}], masks={'p': 'mask_middle'})[0]['p'] == '***'


# ── 5. doc_policy 叠加现有可见性 ────────────────────────────────────────

def _seed_docs() -> tuple[int, dict]:
    with chat_engine.begin() as conn:
        kb = int(conn.execute(text("""
            INSERT INTO kb.knowledge_base
                (name, embedding_model, embedding_dim, chunk_size, chunk_overlap, status, qa_enabled)
            VALUES ('T-CORE02-KB', 'mock', 1024, 512, 64, 'active', false)
            RETURNING id""")).scalar())
        ids = {}
        for key, vis, owner, fname in (
            ('pub', 'public', 100, 'T-CORE02-PUBLIC.txt'),
            ('other', 'private', 100, 'T-CORE02-OTHER.txt'),
            ('mine', 'private', 200, 'T-CORE02-MINE.txt'),
        ):
            ids[key] = int(conn.execute(text("""
                INSERT INTO kb.document
                    (kb_id, version_no, is_active, filename, file_ext, file_size,
                     storage_path, content_hash, parse_status, has_conflict, chunk_count,
                     visibility, owner_id)
                VALUES (:kb, 1, true, :fn, 'txt', 1, '', '', 'ready', false, 0, :vis, :own)
                RETURNING id"""), {'kb': kb, 'fn': fname, 'vis': vis, 'own': owner}).scalar())
    return kb, ids


def _visible_doc_ids(actor, scope, kb_id: int) -> set[int]:
    from app.models import Document
    from app.services.permission import visible_document_filter

    with SessionLocal() as db:
        rows = db.execute(select(Document.id).where(
            Document.kb_id == kb_id,
            visible_document_filter(actor, scope))).scalars().all()
    return {int(x) for x in rows}


def _add_doc_policy(*, doc_id=None, kb_id=None, subject_type='role', subject_value='user',
                    effect='allow', enabled=True, updated_by='core02-test') -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.doc_policy
                (doc_id, kb_id, subject_type, subject_value, effect, enabled, updated_by)
            VALUES (:di, :ki, :st, :sv, :ef, :en, :by) RETURNING id"""), {
            'di': doc_id, 'ki': kb_id, 'st': subject_type, 'sv': subject_value,
            'ef': effect, 'en': 1 if enabled else 0, 'by': updated_by}).scalar())


def test_doc_policy_overlay_allow_deny_and_old_default(monkeypatch):
    from app.services.permission import SCOPE_MANAGE, SCOPE_SEARCH

    kb, ids = _seed_docs()
    _who_map(monkeypatch, {'core02_u': {'dept_chain': [39, 13, 1], 'dept_id': 39}})
    user = FakeActor('core02_u', role_codes=('user',), user_id=200)
    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True, user_id=1)

    # 无 doc_policy：旧口径完全不变
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['pub'], ids['mine']}
    assert _visible_doc_ids(admin, SCOPE_MANAGE, kb) == {ids['pub'], ids['other'], ids['mine']}
    assert _visible_doc_ids(admin, SCOPE_SEARCH, kb) == {ids['pub']}
    # 服务端按 actor：另一个 user_id 看不到 mine；传什么参数都改不了
    other_user = FakeActor('core02_other', role_codes=('user',), user_id=300)
    assert _visible_doc_ids(other_user, SCOPE_SEARCH, kb) == {ids['pub']}

    # allow（user）→ 私有他人文档额外放行
    p_allow = _add_doc_policy(doc_id=ids['other'], subject_type='user',
                              subject_value='core02_u', effect='allow')
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['pub'], ids['other'], ids['mine']}
    assert _visible_doc_ids(other_user, SCOPE_SEARCH, kb) == {ids['pub']}

    # deny 优先（user 对公开文档也拒；即使同文档还有 allow）
    _add_doc_policy(doc_id=ids['pub'], subject_type='user', subject_value='core02_u',
                    effect='allow')
    _add_doc_policy(doc_id=ids['pub'], subject_type='user', subject_value='core02_u',
                    effect='deny')
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['other'], ids['mine']}

    # allow 按角色（平台 user 角色）
    p_role_allow = _add_doc_policy(doc_id=ids['other'], subject_type='role',
                                   subject_value='user', effect='allow')
    other2 = FakeActor('core02_other2', role_codes=('user',), user_id=301)
    _who_map(monkeypatch, {'core02_other2': {}})
    assert _visible_doc_ids(other2, SCOPE_SEARCH, kb) == {ids['pub'], ids['other']}
    _exec('DELETE FROM office.doc_policy WHERE id = :i', i=p_role_allow)

    # allow 按组织（部门链匹配）
    p_org_allow = _add_doc_policy(doc_id=ids['other'], subject_type='org',
                                  subject_value='13', effect='allow')
    _who_map(monkeypatch, {'core02_u': {'dept_id': 39, 'dept_chain': [39, 13, 1]}})
    assert ids['other'] in _visible_doc_ids(user, SCOPE_SEARCH, kb)
    _exec('DELETE FROM office.doc_policy WHERE id = :i', i=p_org_allow)

    # kb 级 deny：整个库对 user 角色拒
    p_kb_deny = _add_doc_policy(kb_id=kb, subject_type='role', subject_value='user',
                                effect='deny')
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == set()
    assert _visible_doc_ids(other_user, SCOPE_SEARCH, kb) == set()
    # 管理员管理视图也受 deny 约束（deny 优先）
    _add_doc_policy(doc_id=ids['pub'], subject_type='role', subject_value='admin',
                    effect='deny')
    assert ids['pub'] not in _visible_doc_ids(admin, SCOPE_MANAGE, kb)
    _exec('DELETE FROM office.doc_policy WHERE id = :i', i=p_kb_deny)

    # 停用的规则不生效
    _exec('UPDATE office.doc_policy SET enabled = 0 WHERE updated_by = :u',
          u='core02-test')
    _who_map(monkeypatch, {'core02_u': {'dept_id': 39, 'dept_chain': [39, 13, 1]}})
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['pub'], ids['mine']}


def test_doc_policy_read_error_fails_closed(monkeypatch):
    """QA-FIX-01：doc_policy 查询异常时 fail-closed（本轮全部不可见），不能退回 base。"""
    from app.office import policy as office_policy
    from app.services.permission import SCOPE_MANAGE, SCOPE_SEARCH

    kb, ids = _seed_docs()
    _who_map(monkeypatch, {'core02_u': {'dept_chain': [39, 13, 1], 'dept_id': 39}})
    user = FakeActor('core02_u', role_codes=('user',), user_id=200)
    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True, user_id=1)
    _add_doc_policy(doc_id=ids['pub'], subject_type='user', subject_value='core02_u',
                    effect='deny')
    # 正常：pub 被 deny，只剩自己的私有文档
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['mine']}

    def boom():
        raise RuntimeError('simulated office.doc_policy query failure')

    monkeypatch.setattr(office_policy, '_doc_policy_rows', boom)
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == set()
    assert _visible_doc_ids(admin, SCOPE_MANAGE, kb) == set()
    assert _visible_doc_ids(admin, SCOPE_SEARCH, kb) == set()


def test_doc_policy_overlay_error_fails_closed(monkeypatch):
    """QA-FIX-01：permission 层叠加策略自身抛错时也 fail-closed（返回空集）。"""
    from app.office import policy as office_policy
    from app.services.permission import SCOPE_MANAGE, SCOPE_SEARCH

    kb, ids = _seed_docs()
    _who_map(monkeypatch, {'core02_u': {'dept_chain': [39, 13, 1], 'dept_id': 39}})
    user = FakeActor('core02_u', role_codes=('user',), user_id=200)
    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True, user_id=1)
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == {ids['pub'], ids['mine']}

    def boom(actor, doc_cls, base):
        raise RuntimeError('simulated overlay failure')

    monkeypatch.setattr(office_policy, 'overlay_doc_visibility', boom)
    assert _visible_doc_ids(user, SCOPE_SEARCH, kb) == set()
    assert _visible_doc_ids(admin, SCOPE_MANAGE, kb) == set()


# ── 6. 管理接口：守卫 / 功能码 / 策略 / 审计 ────────────────────────────

def test_admin_api_guards_crud_and_audit(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_system_api

    ds = _seed_dataset()
    _who_map(monkeypatch, {
        'core02_admin': {'dept_id': 1},
        'core02_user': {},
        'sz010': {'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
                  'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
                  'subtree_station_ids': [25]},
        'xgsyjb003': {'dept_id': 13, 'roles': ['cto'], 'dept_chain': [13, 1],
                      'dept_subtree': [13, 35, 36], 'unit_ids': [1], 'station_ids': [],
                      'subtree_station_ids': [25, 21]},
    })
    app = FastAPI()
    app.include_router(admin_system_api.router, prefix='/api')
    holder = {'actor': FakeActor('core02_user', role_codes=('user',),
                                permissions=('system:config',))}
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    client = TestClient(app)

    # 旧的 system:config 权限码已不够：必须 office.admin.config 功能码
    assert client.get('/api/office/admin/function-grants').status_code == 403
    assert client.get('/api/office/admin/data-policies').status_code == 403
    assert client.get('/api/office/admin/releases/active').status_code == 403

    admin = FakeActor('core02_admin', role_codes=('admin',), is_admin=True,
                      user_id=1, permissions=('system:config',))
    holder['actor'] = admin

    gl = client.get('/api/office/admin/function-grants')
    assert gl.status_code == 200, gl.text
    gb = gl.json()
    assert gb['total'] == 25 and len(gb['codes']) == len(FUNCTION_CODES)

    # PUT 批量保存：cto 收窄 kb、放开 audit
    put = client.put('/api/office/admin/function-grants', json={
        'items': [
            {'role_code': 'cto', 'function_code': 'office.module.kb', 'allowed': False},
            {'role_code': 'cto', 'function_code': 'office.admin.audit', 'allowed': True},
        ], 'note': 'unit test'})
    assert put.status_code == 200, put.text
    assert put.json()['updated'] == 2
    cto = FakeActor('xgsyjb003', role_codes=('user',))
    assert office_policy.function_allowed(cto, 'office.module.kb') is False
    assert office_policy.function_allowed(cto, 'office.admin.audit') is True
    kid = int(_q("SELECT id FROM office.function_grant WHERE role_code='cto' "
                 "AND function_code='office.module.kb'")[0][0])
    pat = client.patch('/api/office/admin/function-grants/%d' % kid, json={'allowed': True})
    assert pat.status_code == 200 and pat.json()['allowed'] is True
    assert office_policy.function_allowed(cto, 'office.module.kb') is True

    # data-policies CRUD
    body = {'subject_type': 'user', 'subject_value': 'sz010', 'dataset_id': ds['dataset_id'],
            'scope_kind': 'org', 'field_masks': {'budget_total': 'amount_hide'},
            'row_limit': 500}
    r = client.post('/api/office/admin/data-policies', json=body)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p['id'] and p['scope_kind'] == 'org' and p['enabled'] == 1
    assert p['field_masks'] == {'budget_total': 'amount_hide'}
    assert p['updated_by'] == 'core02_admin'
    lst = client.get('/api/office/admin/data-policies', params={'subject_value': 'sz010'})
    assert lst.status_code == 200 and lst.json()['total'] == 1
    pat2 = client.patch('/api/office/admin/data-policies/%d' % p['id'],
                        json={'row_limit': 800, 'scope_kind': 'unit'})
    assert pat2.status_code == 200 and pat2.json()['row_limit'] == 800
    assert pat2.json()['scope_kind'] == 'unit'
    dis = client.post('/api/office/admin/data-policies/%d/disable' % p['id'])
    assert dis.status_code == 200 and dis.json()['enabled'] == 0
    sz = FakeActor('sz010', role_codes=('user',))
    assert office_policy.resolve_data_scope(sz, dataset_code=ds['code']).reason == 'NO_POLICY'
    ena = client.post('/api/office/admin/data-policies/%d/enable' % p['id'])
    assert ena.status_code == 200 and ena.json()['enabled'] == 1
    dec = office_policy.resolve_data_scope(sz, dataset_code=ds['code'])
    assert dec.allowed and dec.scope_kind == 'unit' and dec.unit_ids == [1]

    # 参数校验
    assert client.post('/api/office/admin/data-policies', json={
        'subject_type': 'user', 'subject_value': 'sz010', 'dataset_id': ds['dataset_id'],
        'scope_kind': 'self'}).status_code == 400
    assert client.post('/api/office/admin/data-policies', json={
        'subject_type': 'user', 'subject_value': 'sz010', 'dataset_id': ds['dataset_id'],
        'scope_kind': 'custom', 'scope_expr': []}).status_code == 400
    assert client.post('/api/office/admin/data-policies', json={
        'subject_type': 'user', 'subject_value': 'sz010', 'dataset_id': 999999,
        'scope_kind': 'all'}).status_code == 400
    assert client.post('/api/office/admin/data-policies', json={
        'subject_type': 'all', 'dataset_id': ds['dataset_id'], 'scope_kind': 'all',
        'row_limit': 9999}).status_code == 400

    # doc-policies CRUD
    dr = client.post('/api/office/admin/doc-policies', json={
        'doc_id': 123, 'subject_type': 'role', 'subject_value': 'user', 'effect': 'allow'})
    assert dr.status_code == 200, dr.text
    dp = dr.json()
    assert dp['id'] and dp['enabled'] == 1
    dl = client.get('/api/office/admin/doc-policies', params={'doc_id': 123})
    assert dl.status_code == 200 and dl.json()['total'] == 1
    dpatch = client.patch('/api/office/admin/doc-policies/%d' % dp['id'],
                          json={'effect': 'deny'})
    assert dpatch.status_code == 200 and dpatch.json()['effect'] == 'deny'
    assert client.post('/api/office/admin/doc-policies/%d/disable' % dp['id']).json()['enabled'] == 0
    assert client.post('/api/office/admin/doc-policies/%d/enable' % dp['id']).json()['enabled'] == 1
    assert client.post('/api/office/admin/doc-policies', json={
        'subject_type': 'role', 'subject_value': 'user'}).status_code == 400
    assert client.post('/api/office/admin/doc-policies', json={
        'doc_id': 123, 'subject_type': 'dept', 'subject_value': 'x'}).status_code == 400

    # 审计：grant.update 2 条（PUT + PATCH）；policy.update 8 条（data 4 + doc 4）
    assert int(_q("SELECT count(*) FROM base.audit_log WHERE action = 'grant.update'")[0][0]) == 2
    assert int(_q("SELECT count(*) FROM base.audit_log WHERE action = 'policy.update'")[0][0]) == 8
    kinds = {r[0] for r in _q(
        "SELECT DISTINCT resource_type FROM base.audit_log WHERE action = 'policy.update'")}
    assert kinds == {'office_data_policy', 'office_doc_policy'}

    # 权限被收窄后立刻生效：把 admin 的 office.admin.config 关掉，下一次请求 403
    aid = int(_q("SELECT id FROM office.function_grant WHERE role_code='admin' "
                 "AND function_code='office.admin.config'")[0][0])
    _exec("UPDATE office.function_grant SET allowed = false, updated_by = 'core02_admin' "
          "WHERE id = :i", i=aid)
    assert client.get('/api/office/admin/function-grants').status_code == 403
