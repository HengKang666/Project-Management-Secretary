# -*- coding: utf-8 -*-
"""T5 / W83 验收：任务问答只读 `chat_task`，数字与库里一致。

覆盖：
1. 造 5 条已完成 + 3 条进行中 + 1 条逾期 → my_tasks 只给本人的未完成，逾期带标记
2. task_digest 月统计：完成 5 条，标题与库里一致；进行中 3 条
3. 无数据 → 0 条，不编
4. 期外的旧任务不算本月
5. 工具只读：调用后行数与 updated_at 不变
6. my_tasks / task_digest 已注册为模型工具

跑法： cd server; $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_test';
      py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

OWNER = 'qa_owner'
OTHER = 'qa_other'
_SEQ = itertools.count(1)


@pytest.fixture(autouse=True)
def seed_tasks(chat_db):
    """每个用例前清空 chat_task（由 chat_db 完成），用例里自己造数据。"""
    yield


def _insert(db, title: str, status: str = 'pending', owner: str = OWNER,
            due=None, closed=None, created=None) -> int:
    no = 'T-QA-%04d' % next(_SEQ)
    tid = int(db.execute(text(
        'INSERT INTO ad_chat.chat_task '
        '(task_no, title, status, priority, creator_login, creator_name, '
        ' owner_login, owner_name, due_at, closed_at, created_at) '
        'VALUES (:no, :t, :s, :p, :c, :cn, :o, :on, :d, :cl, '
        '        COALESCE(CAST(:ca AS timestamptz), now())) RETURNING id'),
        {'no': no, 't': title, 's': status, 'p': 'mid', 'c': 'boss', 'cn': '老板',
         'o': owner, 'on': owner.upper(), 'd': due, 'cl': closed,
         'ca': created}).scalar())
    db.commit()              # task_qa 用自己的连接读，必须先提交
    return tid


def _now():
    return datetime.now().astimezone()


@pytest.fixture()
def db():
    from app.core.database import SessionLocalChat

    s = SessionLocalChat()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def _open_setup(db):
    """5 已完成 + 3 进行中 + 1 逾期未完成（本人）。"""
    now = _now()
    done_titles = ['完成-资金盘子', '完成-调度会材料', '完成-季度预算', '完成-台账', '完成-报表']
    doing_titles = ['在做-报价表', '在做-汇报材料', '在做-数据核对']
    for t in done_titles:
        _insert(db, t, 'closed', closed=now)
    for t in doing_titles:
        _insert(db, t, 'doing')
    _insert(db, '逾期-年度总结', 'pending', due=now - timedelta(days=2))
    _insert(db, '别人的活', 'doing', owner=OTHER)
    return done_titles, doing_titles


def test_my_tasks_returns_open_only_and_flags_overdue(db):
    from app.chat import task_qa

    done_titles, doing_titles = _open_setup(db)
    doing = task_qa.my_tasks(OWNER, 'doing')
    assert doing['counts']['doing'] == 3
    assert doing['total'] == 3
    assert {x['title'] for x in doing['items']} == set(doing_titles)
    assert all(x['status'] == 'doing' and not x['overdue'] for x in doing['items'])
    assert doing['counts']['closed'] == 5 and doing['counts']['total'] == 9

    default = task_qa.my_tasks(OWNER)
    assert default['total'] == 4          # 3 进行中 + 1 逾期未完成
    overdue = [x for x in default['items'] if x['overdue']]
    assert [x['title'] for x in overdue] == ['逾期-年度总结']
    assert overdue[0]['overdue_days'] >= 1

    # 本人 ≠ 别人：别人那条不出现
    assert '别人的活' not in [x['title'] for x in default['items']]


def test_my_tasks_excludes_other_owner(db):
    from app.chat import task_qa

    _insert(db, '别人的活', 'doing', owner=OTHER)
    assert task_qa.my_tasks(OWNER, 'all')['total'] == 0


def test_task_digest_month_counts_and_titles(db):
    from app.chat import task_qa

    done_titles, doing_titles = _open_setup(db)
    digest = task_qa.task_digest(OWNER, 'month')
    assert digest['period'] == 'month'
    assert digest['counts'] == {'done': 5, 'doing': 3, 'overdue': 1}
    assert digest['done']['count'] == 5
    assert set(digest['done']['titles']) == set(done_titles)
    assert set(digest['doing']['titles']) == set(doing_titles)
    assert digest['overdue']['titles'] == ['逾期-年度总结']


def test_task_digest_empty_is_zero_not_invented(db):
    from app.chat import task_qa

    digest = task_qa.task_digest(OWNER, 'month')
    assert digest['counts'] == {'done': 0, 'doing': 0, 'overdue': 0}
    assert digest['done'] == {'count': 0, 'titles': []}
    assert digest['doing'] == {'count': 0, 'titles': []}
    assert digest['answer'] == '这个月还没有完成的任务。'


def test_task_digest_skips_out_of_period(db):
    from app.chat import task_qa

    old = _now() - timedelta(days=60)
    _insert(db, '两个月前完成的', 'closed', closed=old)
    _insert(db, '上个月建的在做', 'doing')
    # 已完成按 closed_at 落在本期：60 天前完成的不算；进行中按当前 status 算，这条算
    digest = task_qa.task_digest(OWNER, 'month')
    assert digest['done']['count'] == 0
    assert digest['doing']['count'] == 1


def test_digest_counts_doing_from_previous_month(db):
    """口径修正：进行中不看 created_at，上月建、本月还在做的要计进来。"""
    from app.chat import task_qa

    last_month = _now().replace(day=1) - timedelta(days=1)
    _insert(db, '上月建的还在做', 'doing', created=last_month)
    digest = task_qa.task_digest(OWNER, 'month')
    assert digest['doing']['count'] == 1
    assert digest['doing']['titles'] == ['上月建的还在做']
    assert digest['done']['count'] == 0


def test_empty_month_answer_never_invents_titles(db):
    """用户视角自检：本月 0 条完成时，答案要说「还没有完成的任务」，且不出现任何标题。"""
    from app.chat import task_qa

    _insert(db, '在做-报价表', 'doing')
    _insert(db, '在做-数据核对', 'doing')
    digest = task_qa.task_digest(OWNER, 'month')
    assert digest['counts']['done'] == 0
    assert digest['answer'].startswith('这个月还没有完成的任务。')
    assert '在做-报价表' not in digest['answer']
    assert '在做-数据核对' not in digest['answer']
    assert digest['done']['titles'] == []

    # 一条任务都没有时，也只能说这句话
    empty = task_qa.task_digest('qa_nobody', 'month')
    assert empty['answer'] == '这个月还没有完成的任务。'
    assert empty['done'] == {'count': 0, 'titles': []}


def test_task_qa_is_read_only(db):
    from app.chat import task_qa

    _open_setup(db)
    before = db.execute(text(
        'SELECT count(*) AS n, max(updated_at) AS u, max(created_at) AS c '
        'FROM ad_chat.chat_task')).mappings().one()
    task_qa.my_tasks(OWNER, 'all')
    task_qa.task_digest(OWNER, 'week')
    after = db.execute(text(
        'SELECT count(*) AS n, max(updated_at) AS u, max(created_at) AS c '
        'FROM ad_chat.chat_task')).mappings().one()
    assert after['n'] == before['n']
    assert after['u'] == before['u']
    assert after['c'] == before['c']


def test_task_qa_tools_registered():
    from app.agent import tools as agent_tools

    names = [getattr(t, 'name', '') for t in agent_tools.TOOLS]
    assert 'my_tasks' in names and 'task_digest' in names
