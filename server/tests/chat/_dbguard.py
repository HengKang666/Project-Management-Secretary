# -*- coding: utf-8 -*-
"""测试库守卫：连库前硬校验库名与主机端口，防止测试踩到开发/生产库。

规则（W74）：库名**必须**以 `_test` 结尾；主机端口必须是本机 5434。
不再保留 ad_new / ad_todo 白名单 —— 测试只允许跑在独立测试库上。
"""
from __future__ import annotations

TEST_HOST = '127.0.0.1'
TEST_PORT = 5434


def check_name(name: str) -> str:
    assert name, '库名为空'
    assert name.endswith('_test'), \
        '拒绝在非测试库上跑测试：%s（库名必须以 _test 结尾）' % name
    return name


def check_engine(engine) -> str:
    url = engine.url
    assert str(url.host or '') == TEST_HOST, '测试库主机必须是 %s，当前 %s' % (TEST_HOST, url.host)
    assert int(url.port or 0) == TEST_PORT, '测试库端口必须是 %d，当前 %s' % (TEST_PORT, url.port)
    with engine.connect() as conn:
        name = conn.exec_driver_sql('select current_database()').scalar_one()
    return check_name(str(name))


def require_test_db(engine) -> str:
    """清库前的硬闸：当前库名不是 *_test 就直接抛错，绝不静默清库。"""
    with engine.connect() as conn:
        name = str(conn.exec_driver_sql('select current_database()').scalar_one())
    if not name.endswith('_test'):
        raise RuntimeError(
            '拒绝清库：当前连接的是 %s，不是 *_test 测试库。'
            '请设置 TEST_DATABASE_URL 指向独立测试库。' % name)
    return name
