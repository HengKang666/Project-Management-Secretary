# -*- coding: utf-8 -*-
"""运行配置：模型、业务库连接、步数、语句超时。

存在 PG 的 `cfg.runtime`（k/v），页面上改；代码里的 `.env` 只是默认值。
页面存了就以页面为准，下一个请求生效（换了库会自动重连）。
"""
from __future__ import annotations

import time

import psycopg
from psycopg.rows import dict_row

TTL = 5.0
_CACHE: dict = {'at': 0.0, 'rows': {}}

KEYS = {
    'model': '问数用的模型',
    # ── 模型通道（IF-MODEL-001）：网关地址 + API Key + 模型名，存当前库 ──
    'model_channel': '模型通道（local / online）',
    'llm_base_url': '模型网关地址（OpenAI 兼容 base_url）',
    'llm_api_key': '模型网关 API Key',
    'llm_model': '模型名',
    'max_steps': '单题最多几轮工具调用',
    'db_host': '业务库地址',
    'db_port': '业务库端口',
    'db_name': '业务库库名',
    'db_user': '业务库账号（只读）',
    'db_password': '业务库密码',
    'sql_timeout_ms': '单条 SQL 超时（毫秒）',
    'tool_result_chars': '单次工具结果给模型的字数上限',
    # 预警工作流读写的业务库：与问数分开，同一台 MySQL 上可以换库；留空 = 同业务库
    'alert_db_name': '预警业务库库名（留空 = 同业务库）',
}


def _conn():
    from app.secretary import pgdb
    return psycopg.connect(pgdb.DSN, autocommit=True, row_factory=dict_row)


def ensure() -> None:
    try:
        with _conn() as c:
            cur = c.cursor()
            cur.execute("""create table if not exists cfg.runtime (
                              k varchar(40) primary key,
                              v text not null default '',
                              updated_at timestamptz not null default now())""")
    except Exception as exc:                          # noqa: BLE001
        print('[runtime] 建表失败：%s: %s' % (type(exc).__name__, str(exc)[:120]), flush=True)


_ENV_MODEL = {
    'MODEL_CHANNEL': None, 'LLM_BASE': None, 'LLM_KEY': None, 'MODEL': None,
}


def capture_env_model() -> None:
    """记下 `.env` 派生的模型通道（切现场时的复位基准）。"""
    from app.secretary import config

    _ENV_MODEL.update({'MODEL_CHANNEL': config.MODEL_CHANNEL, 'LLM_BASE': config.LLM_BASE,
                       'LLM_KEY': config.LLM_KEY, 'MODEL': config.MODEL})


def reset_model() -> None:
    """恢复成 `.env` 的模型通道。

    ★ 与 reset_db 同理：refresh() 只在**新库有值**时才覆盖字段。不复位的话，
      从已配现场切到空现场，新现场会静默沿用上一个现场的网关地址与 API Key。
    基线在**模块导入时**取一次（此后 config 里的值可能已被某个现场覆盖）。
    """
    from app.secretary import config

    for k, v in _ENV_MODEL.items():
        if v is not None:
            setattr(config, k, v)


def all(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and _CACHE['rows'] and (now - _CACHE['at']) < TTL:
        return dict(_CACHE['rows'])
    rows = {}
    try:
        with _conn() as c:
            cur = c.cursor()
            cur.execute('select k, v from cfg.runtime')
            rows = {str(r['k']): str(r['v'] or '') for r in cur.fetchall()}
    except Exception as exc:                          # noqa: BLE001
        print('[runtime] 读配置失败（用代码默认）：%s: %s' % (type(exc).__name__, str(exc)[:120]),
              flush=True)
    _CACHE['rows'] = rows
    _CACHE['at'] = now
    return dict(rows)


def save(data: dict, user: str = '') -> dict:
    """存页面传来的键（只认知名的键）；空串 = 恢复成代码默认。

    ⚠️ 先 ensure()：空库上第一次就 PUT（没先 GET 过）时 `cfg.runtime` 还不存在，
       直接 insert 会报 UndefinedTable（2026-11-18 在服务器骨架实例上踩到）。
    """
    ensure()
    clean = {k: str(v) for k, v in (data or {}).items() if k in KEYS}
    try:
        with _conn() as c:
            cur = c.cursor()
            for k, v in clean.items():
                cur.execute('insert into cfg.runtime (k, v, updated_at) values (%s,%s,now()) '
                            'on conflict (k) do update set v=excluded.v, updated_at=now()',
                            (k, v))
    except Exception as exc:                          # noqa: BLE001
        return {'error': '保存失败：%s: %s' % (type(exc).__name__, str(exc)[:160])}
    _CACHE['at'] = 0.0
    refresh()
    return {'ok': True, 'saved': len(clean), 'values': all(refresh=True)}


def refresh() -> dict:
    """把页面上的值同步到 config（含业务库连接）。"""
    from app.secretary import config
    vals = all(refresh=True)

    if vals.get('model_channel') in ('local', 'online'):
        config.MODEL_CHANNEL = vals['model_channel']
    if vals.get('llm_base_url'):
        config.LLM_BASE = vals['llm_base_url'].rstrip('/')
    if vals.get('llm_api_key'):
        config.LLM_KEY = vals['llm_api_key']
    if vals.get('llm_model'):
        config.MODEL = vals['llm_model']
    for key, attr, cast in (('max_steps', 'MAX_STEPS', int),
                            ('sql_timeout_ms', 'SQL_TIMEOUT_MS', int),
                            ('tool_result_chars', 'TOOL_RESULT_CHARS', int)):
        if vals.get(key):
            try:
                setattr(config, attr, cast(vals[key]))
            except Exception:                         # noqa: BLE001
                pass

    _apply_db(vals)
    return vals


_DB_KEYS = ('db_host', 'db_port', 'db_name', 'db_user', 'db_password')


def _apply_db(vals: dict) -> None:
    """业务库连接整组生效：页面配齐五项才用页面的，缺一项就整组回到 `.env`。

    逐项覆盖会拼出「`.env` 的库名 + 页面的密码」这种混合连接 —— 两处各生效一半，
    线上表现为「页面空着、实际在查另一个库」。
    """
    from app.secretary import config, tools_db

    # ⚠️ 本模块有个同名函数 `all()`（读配置），这里不能用内置 all：会被它顶掉。
    missing = [k for k in _DB_KEYS if not vals.get(k)]
    if missing:
        if len(missing) < len(_DB_KEYS):
            print('[runtime] 业务库只配了一部分（缺 %s），整组用环境变量'
                  % '/'.join(missing), flush=True)
        config.reset_db()
        return
    try:
        port = int(vals['db_port'])
    except (TypeError, ValueError):
        port = 3306
    new = {'host': vals['db_host'], 'port': port, 'db': vals['db_name'],
           'user': vals['db_user'], 'password': vals['db_password']}
    if new == config.DB:
        return
    config.DB = new
    config.SCHEMA = new['db']
    tools_db._drop_conn()
    print('[runtime] 业务库来自页面配置：%s/%s' % (new['host'], new['db']), flush=True)


def verify_db(t: dict) -> dict:
    """用真实取数验证一组 MySQL 连接：库名非空 + 库里有表 + 账号读得动。

    ★ 为什么不能只 `select 1`：库名留空时 pymysql 照样握手成功，`select 1` 也过，
      但会话没有默认库，之后每条业务 SQL 都报 1046（No database selected）。
      2026-12-02 内网实测：本地同参数复现，test_conn 回「连通正常」，run_sql 全 1046。
    """
    import pymysql

    t = dict(t or {})
    t.setdefault('port', 3306)
    name = str(t.get('db') or '').strip()
    if not name:
        return {'ok': False, 'db': '', 'host': t.get('host'),
                'error': '库名为空：连上服务器但没有选库，之后每条业务 SQL 都会报 1046'}
    try:
        c = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, connect_timeout=6,
                            charset='utf8mb4', **t)
    except Exception as exc:                          # noqa: BLE001 - 只是试连
        return {'ok': False, 'db': name, 'host': t.get('host'),
                'error': '%s: %s' % (type(exc).__name__, str(exc)[:200])}
    try:
        cur = c.cursor()
        cur.execute('select database() as db')
        cur_db = str((cur.fetchone() or {}).get('db') or '')
        if cur_db != name:
            return {'ok': False, 'db': name, 'host': t.get('host'), 'database': cur_db,
                    'error': '连上的是 %r，不是配置的 %r' % (cur_db, name)}
        cur.execute('select table_name as t from information_schema.tables '
                    'where table_schema=%s order by table_name limit 1', (name,))
        table = str((cur.fetchone() or {}).get('t') or '')
        if not table:
            return {'ok': False, 'db': name, 'host': t.get('host'), 'database': cur_db,
                    'error': '库 %s 里没有任何表（库名写错或空库）' % name}
        cur.execute('select 1 from `%s` limit 1' % table.replace('`', '``'))
        cur.fetchone()
        detail = '库 %s｜表 %s 可读' % (name, table)
        return {'ok': True, 'detail': detail, 'result': {'ok': 1}, 'host': t.get('host'),
                'db': name, 'database': cur_db, 'table': table}
    except Exception as exc:                          # noqa: BLE001 - 缺权限/缺表都算不可用
        return {'ok': False, 'db': name, 'host': t.get('host'),
                'error': '%s: %s' % (type(exc).__name__, str(exc)[:200])}
    finally:
        try:
            c.close()
        except Exception:                             # noqa: BLE001
            pass


def test_conn(target: dict | None = None) -> dict:
    """用页面上的（或当前的）连接做一次真实校验，不只证明端口通。

    ★ `db_name` 传空串 = 明确测「留空」，不再回落到当前库：否则页面把库名清掉点测试，
      测的还是旧库，报「连通正常」，保存时才被拒（两处结论相反）。
    """
    from app.secretary import config
    t = dict(config.DB)
    src = target or {}
    for k in ('db_host', 'db_port', 'db_name', 'db_user', 'db_password'):
        if k not in src:
            continue
        v = src.get(k)
        if k == 'db_name' and not str(v or '').strip():
            t['db'] = ''
            continue
        if v:
            t[{'db_host': 'host', 'db_port': 'port', 'db_name': 'db',
               'db_user': 'user', 'db_password': 'password'}[k]] = (
                int(v) if k == 'db_port' else v)
    t.setdefault('port', 3306)
    return verify_db(t)


# 模块导入即记下 `.env` 基线：之后 config 里的模型字段会被「当前现场」的 cfg.runtime 覆盖。
try:
    capture_env_model()
except Exception:                                     # noqa: BLE001
    pass
