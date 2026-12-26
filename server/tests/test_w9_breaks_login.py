# -*- coding: utf-8 -*-
"""W9 断链修复 + 登录切随州：可离线运行的判据（不连 PG / MySQL）。

覆盖（对应 Work #W9 三项）：
  1. 两处断链不再引用已删模块；改后的适配层能完成「拟办 → 建任务」转换。
  2. 登录只认随州返回值；「工号拼密码」的本地校验已删；sso 入口保留。
  3. 今日待办 5 张表与 wf 表由切库流程补建（源码断言 + 模块可导入）。

跑法： cd server && py -X utf8 -m pytest tests/test_w9_breaks_login.py -q
"""
from __future__ import annotations

import ast
import base64
import json
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
APP = SERVER / "app"


# ── 1. 断链：已删模块不再被引用 ──────────────────────────────────────
def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names += ([node.module or ""] + [a.name for a in node.names])
    return names


def test_doc_jobs_uses_todo_adapter():
    mods = _imports(APP / "api/v1/doc_jobs.py")
    assert not any("dispatch_service" in m for m in mods)
    assert not any("app.secretary.dispatch_from_digest" in m for m in mods)
    assert any("dispatch_from_digest" in m for m in mods)


def test_doc_jobs_imports_without_db():
    import app.api.v1.doc_jobs as mod

    paths = {getattr(r, "path", "") for r in mod.router.routes}
    assert "/docs/jobs/{job_id}/dispatch" in paths


def test_alerts_reads_chat_tasks():
    mods = _imports(APP / "secretary/alerts.py")
    assert not any(m == "app.workflow" or m.startswith("app.workflow.") for m in mods)
    assert any("alert_feed" in m for m in mods)
    src = (APP / "secretary/alerts.py").read_text(encoding="utf-8")
    assert "daily_alerts" in src


def test_site_ensures_wf_tables_only():
    src = (APP / "core/site.py").read_text(encoding="utf-8")
    assert "from app.workflow" not in src
    assert "_todo_init" not in src
    assert "_wf_models.ensure_tables()" in src


# ── 2. 拟办适配层：形状 + 不猜人 + 不拖累 ─────────────────────────────
def _item(**kw):
    base = {"matter": "报送年度总结", "unit": "财务部", "deadline": "12月31日前",
            "materials": ["总结正文", "附表"], "quote": "请于年底前报送"}
    base.update(kw)
    return base


def test_plan_tasks_carries_deadline_and_quote():
    from app.services.dispatch_from_digest import plan_tasks

    task = plan_tasks([_item()])["tasks"][0]
    assert task["title"] == "报送年度总结"
    assert "时限：12月31日前" in task["requirement"]
    assert "需上报材料：总结正文、附表" in task["requirement"]
    assert "原文依据：请于年底前报送" in task["requirement"]


def test_plan_tasks_skips_empty_matter():
    from app.services.dispatch_from_digest import plan_tasks

    plan = plan_tasks([{"matter": "  "}])
    assert plan["tasks"] == []
    assert plan["warnings"]


def test_resolve_owners_single_hit_fills_owner():
    from app.services.dispatch_from_digest import plan_tasks, resolve_owners

    tasks = plan_tasks([_item()])["tasks"]
    warns = resolve_owners(tasks, lambda unit: [{"login_name": "zhangsan"}])
    assert tasks[0]["owner_login"] == "zhangsan"
    assert warns == []


def test_resolve_owners_multiple_hits_does_not_guess():
    from app.services.dispatch_from_digest import plan_tasks, resolve_owners

    tasks = plan_tasks([_item()])["tasks"]
    warns = resolve_owners(tasks, lambda unit: [{"login_name": "a"}, {"login_name": "b"}])
    assert tasks[0]["owner_login"] == ""
    assert any("2 人" in w for w in warns)


def test_create_tasks_skips_missing_owner():
    from app.services.dispatch_from_digest import create_tasks, plan_tasks

    tasks = plan_tasks([_item()])["tasks"]
    res = create_tasks({"login": "me"}, tasks,
                       create=lambda *a, **k: pytest.fail("没负责人时不该建单"))
    assert res["created"] == []
    assert res["failed"] and "负责人" in res["failed"][0]["error"]


def test_create_tasks_passes_todo_kwargs():
    from app.services.dispatch_from_digest import create_tasks

    calls = []

    def fake(me, **kw):
        calls.append((me, kw))
        return {"id": 1, **kw}

    tasks = [{"title": "T", "requirement": "R", "owner_login": "lisi", "unit": "u"}]
    res = create_tasks({"login": "me"}, tasks, create=fake)
    assert res["created"][0]["id"] == 1
    assert calls[0][1]["owner_login"] == "lisi"
    assert calls[0][1]["level"] == "mid"


# ── 3. 预警：收件箱 → 旧接口形状 ─────────────────────────────────────
def test_alert_daily_maps_inbox(monkeypatch):
    from app.secretary import alerts
    from app.services import alert_feed

    rows = [{"id": 7, "source_key": "overdue", "title": "逾期未回执",
             "payload": {"level": "high", "count": 2}, "last_seen": "2026-12-10"}]
    monkeypatch.setattr(alert_feed, "daily_alerts",
                        lambda login, limit: alert_feed.rows_to_alerts(rows, unread=1))
    out = alerts.daily("zhangsan")
    assert out["status"] == "ok"
    assert out["alerts"][0]["type"] == "overdue"
    assert out["alerts"][0]["count"] == 2
    assert out["unread"] == 1


def test_alert_daily_unknown_on_db_error(monkeypatch):
    from app.secretary import alerts
    from app.services import alert_feed

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(alert_feed, "daily_alerts", boom)
    out = alerts.daily("x")
    assert out["status"] == "unknown"
    assert "db down" in out["error"]


# ── 4. 登录切随州 ────────────────────────────────────────────────────
def _settings(monkeypatch, base="http://suizhou.test", local=False):
    from app.core.config import settings

    monkeypatch.setattr(settings, "suizhou_base_url", base)
    monkeypatch.setattr(settings, "local_login_enabled", local)
    return settings


def _decrypt_password(value: str) -> str:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = bytes.fromhex(base64.b64decode(value).decode())
    dec = Cipher(algorithms.SM4(b"1024lab__1024lab"), modes.ECB()).decryptor()
    plain = dec.update(raw) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(plain) + unpadder.finalize()).decode()


def test_suizhou_login_maps_login_name(monkeypatch):
    from app.services import suizhou_auth

    _settings(monkeypatch)
    monkeypatch.setattr(suizhou_auth, "_post", lambda url, payload, timeout: (
        200, json.dumps({"code": 0,
                         "data": {"loginName": "zhangsan", "token": "tk"}})))
    info = suizhou_auth.login("zhangsan", "secret")
    assert info["login_name"] == "zhangsan"
    assert info["token"] == "tk"


def test_login_sends_encrypted_password(monkeypatch):
    from app.services import suizhou_auth

    _settings(monkeypatch)
    seen = {}

    def fake_post(url, payload, timeout):
        seen.update(payload)
        return 200, json.dumps({"code": 0, "data": {"loginName": "admin"}})

    monkeypatch.setattr(suizhou_auth, "_post", fake_post)
    suizhou_auth.login("admin", "Fixture@12345")
    assert seen["password"] != "Fixture@12345"
    assert len(bytes.fromhex(base64.b64decode(seen["password"]).decode())) % 16 == 0
    assert _decrypt_password(seen["password"]) == "Fixture@12345"


def test_login_sends_pc_device(monkeypatch):
    from app.services import suizhou_auth

    _settings(monkeypatch)
    seen = {}

    def fake_post(url, payload, timeout):
        seen.update(payload)
        return 200, json.dumps({"code": 0, "data": {"loginName": "admin"}})

    monkeypatch.setattr(suizhou_auth, "_post", fake_post)
    suizhou_auth.login("admin", "Fixture@12345")
    assert seen["loginDevice"] == 1
    assert seen["loginName"] == "admin"


def test_suizhou_login_rejects_bad_password(monkeypatch):
    from app.services import suizhou_auth

    _settings(monkeypatch)
    monkeypatch.setattr(suizhou_auth, "_post", lambda *a: (
        200, json.dumps({"code": 1000, "msg": "密码错误"})))
    with pytest.raises(suizhou_auth.SuizhouAuthError) as ei:
        suizhou_auth.login("x", "bad")
    assert ei.value.code == "BAD_CREDENTIALS"


def test_suizhou_not_configured_is_503(monkeypatch):
    from app.services import suizhou_auth

    _settings(monkeypatch, base="")
    with pytest.raises(suizhou_auth.SuizhouAuthError) as ei:
        suizhou_auth.login("x", "y")
    assert ei.value.status == 503
    assert ei.value.code == "AUTH_NOT_CONFIGURED"


def test_employee_password_rule_removed():
    import app.core.security as sec

    assert not hasattr(sec, "verify_employee_password")
    assert not hasattr(sec, "employee_password_raws")


def test_auth_login_drops_local_rule_and_keeps_sso():
    src = (APP / "api/v1/auth.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "login")
    body = ast.get_source_segment(src, fn) or ""
    assert "verify_employee_password" not in body
    assert "suizhou_auth.login" in body
    assert '"/sso/login"' in src
    assert "X-SSO-Key" in src
