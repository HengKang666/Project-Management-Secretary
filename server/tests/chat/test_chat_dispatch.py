# -*- coding: utf-8 -*-
"""W69 验收：预警派单写新表 + 幂等 + alert_feed 读新表。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

ME = {'login': 'a', 'name': 'A'}


@pytest.fixture(autouse=True)
def fake_scope(monkeypatch):
    from app.services import identity as scope

    monkeypatch.setattr(scope, 'who', lambda login: {'login': login, 'name': login.upper()})


def _items():
    return [
        {'matter': '报送年度总结', 'unit': '财务部', 'deadline': '12月31日前',
         'materials': ['总结正文', '附表'], 'quote': '请于年底前报送'},
        {'matter': '核对预算执行率', 'unit': '财务部', 'deadline': '本周五前',
         'materials': ['执行率明细'], 'quote': '执行率须与口径表一致'},
        {'matter': '整理资金盘子', 'unit': '财务部', 'deadline': '月底前',
         'materials': ['资金盘子说明'], 'quote': '月底前报资金盘子'},
    ]


def test_dispatch_idempotent_and_alert_feed(chat_db):
    from app.core.database import SessionLocalChat
    from app.services import alert_feed
    from app.services.dispatch_from_digest import create_tasks, plan_tasks, resolve_owners

    tasks = plan_tasks(_items())['tasks']
    resolve_owners(tasks, lambda unit: [{'login_name': 'b'}])
    assert all(t['owner_login'] == 'b' for t in tasks)

    first = create_tasks(ME, tasks, dedupe_prefix='alert:batch1', source='alert')
    assert len(first['created']) == 3 and not first['failed']
    second = create_tasks(ME, tasks, dedupe_prefix='alert:batch1', source='alert')
    assert len(second['created']) == 3

    with SessionLocalChat() as db:
        n = db.execute(text('select count(*) from ad_chat.chat_task')).scalar_one()
        keys = db.execute(text('select dedupe_key from ad_chat.chat_task order by id')
                          ).scalars().all()
        sources = db.execute(text(
            "select distinct payload->>'source' from ad_chat.chat_task_event "
            "where action = 'dispatch'")).scalars().all()
    assert n == 3, '同批重跑不应新增'
    assert keys == ['alert:batch1:0', 'alert:batch1:1', 'alert:batch1:2']
    assert 'alert' in sources

    alerts = alert_feed.daily_alerts('b')
    assert alerts['total'] == 3
    assert {a['type'] for a in alerts['alerts']} == {'task'}
    assert alerts['alerts'][0]['count'] == 1
