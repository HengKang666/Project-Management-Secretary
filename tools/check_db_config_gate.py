# -*- coding: utf-8 -*-
"""配置门禁与取数失败的回归检查（不需要模型，不需要改库）。

    cd server && py -X utf8 ../tools/check_db_config_gate.py

要跑出 pass/fail 的 6 件事：
  1. 库名为空 → 连接校验判失败（不再回「连通正常」）
  2. 库名写错 → 判失败
  3. 正确库名 → 判通过，并回读到一张可读的表
  4. 缺库名时 run_sql 直接回人话，不再往下发 1046
  5. 一次取数都没成功 → 回答是「取数失败」，不出现模型编的数字
  6. 同一条 SQL 失败到第 3 次 → 回给模型的错误带「别再原样重发」

第 1、4、5、6 条不联网（库名为空时不会真的建连）；第 2、3 条要连业务库，
连不上就判失败，别当跳过。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

PASS, FAIL = "  [PASS]", "  [FAIL]"
results: list[tuple[bool, str]] = []


def check(cond: bool, label: str, extra: str = "") -> None:
    results.append((bool(cond), label))
    print("%s %s%s" % (PASS if cond else FAIL, label, ("  → " + extra) if extra else ""))


def main() -> int:
    print("=" * 70)
    print("  配置门禁与取数失败 · 回归检查")
    print("=" * 70)

    from app.secretary import agent as agent_mod
    from app.secretary import config, qa_log, runtime_cfg, tools_db

    good = dict(config.DB)

    # ── 1. 库名为空 ────────────────────────────────────────────
    r = runtime_cfg.verify_db(dict(good, db=""))
    check(r.get("ok") is False, "库名为空 → 判失败", json.dumps(r, ensure_ascii=False))
    check("1046" in str(r.get("error") or ""), "失败原因点到 1046",
          str(r.get("error") or ""))

    # ── 2. 库名写错 ────────────────────────────────────────────
    r = runtime_cfg.verify_db(dict(good, db="no_such_db_for_gate_check"))
    check(r.get("ok") is False, "库名写错 → 判失败", json.dumps(r, ensure_ascii=False))

    # ── 3. 正确库名 ────────────────────────────────────────────
    r = runtime_cfg.verify_db(good)
    check(r.get("ok") is True, "正确库名 → 判通过", json.dumps(r, ensure_ascii=False))
    check(bool(r.get("table")) and "可读" in str(r.get("detail") or ""),
          "回读到一张可读的表", str(r.get("detail") or ""))

    # ── 3b. 保存门禁（只跑校验函数，不写配置表）────────────────
    from app.api.v1.site import _check_mysql

    ok = {"db_host": good["host"], "db_port": good["port"], "db_name": good["db"],
          "db_user": good["user"]}
    check("库名不能为空" in _check_mysql(dict(ok, db_name="")), "保存门禁：库名留空 → 拒绝")
    passed = _check_mysql(ok)
    check(passed == "", "保存门禁：完整一组 → 放行", passed[:80])
    check("预警业务库不可用" in _check_mysql(dict(ok, alert_db_name="no_such_alert_db")),
          "保存门禁：预警库写错 → 拒绝")

    # ── 4. 缺库名不往下发 SQL ──────────────────────────────────
    saved_db = config.DB
    try:
        config.DB = dict(saved_db, db="")
        out = tools_db.run_sql("select 1")
        err = str(out.get("error") or "")
        check("库名未配置" in err, "缺库名 → run_sql 回人话", err[:120])
        check("1046" in err and "No database selected" in err,
              "人话里带上 1046 的现象与修法", err[:120])

        # ── 5 / 6. 循环守卫：全失败不给数字，同句第 3 次升级文案 ──
        _seq = [0]

        def fake_chat(messages, model=None, use_tools=False, tools=None, think=False, **_kw):
            if use_tools:
                _seq[0] += 1
                return {"choices": [{"message": {"content": "", "tool_calls": [
                    {"id": "c%d" % _seq[0], "type": "function",
                     "function": {"name": "run_sql",
                                  "arguments": json.dumps({"sql": "select 1"})}}]}}]}
            return {"choices": [{"message": {"content": "2026年11月曾都线损率为 1.85%"}}]}

        agent_mod._chat = fake_chat
        agent_mod.qa_log.save = lambda *a, **k: {"session_id": "s_check", "qa_id": None}
        runtime_cfg.refresh = lambda *a, **k: {}          # 别让页面配置把我改的空库名顶回去

        res = agent_mod.ask("曾都线损率", max_steps=4)
        answer = str(res.get("answer") or "")
        trace = res.get("trace") or []
        check(answer.startswith("取数失败"), "全失败 → 回答是取数失败", answer[:80])
        check("1.85" not in answer, "全失败 → 不许出现模型编的数字", answer[:80])
        kinds = [t.get("tool") for t in trace if t.get("kind") == "final"]
        check("no_data" in kinds, "trace 里留下 no_data 收尾标记", str(kinds))
        repeats = [t for t in trace
                   if t.get("kind") == "tool"
                   and "同一条 SQL 已连续失败" in str((t.get("result") or {}).get("error") or "")]
        check(len(repeats) >= 1, "同一条 SQL 第 3 次起换成升级文案", "%d 条" % len(repeats))
    finally:
        config.DB = saved_db

    print("=" * 70)
    bad = [x for x in results if not x[0]]
    print("结果：%d/%d 通过" % (len(results) - len(bad), len(results)))
    if bad:
        print("失败项：" + " / ".join(x[1] for x in bad))
    print("=" * 70)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
