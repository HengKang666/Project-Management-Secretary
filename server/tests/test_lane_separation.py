# -*- coding: utf-8 -*-
"""两条线的边界：智能体不引用问数线管线，问数线不引用智能体。

运行：cd server; py -X utf8 tests\\test_lane_separation.py；退出码 0 = 通过。

为什么要有这个文件（2026-12-02）：两个接口曾经互相挂着 ——
问数线的 `ask()` 里调 `router.route()`，判到 office 就转给 `app.agent.runtime`；
智能体的 `query_data` / 压缩又反过来调问数线的 `agent.execute` / `agent._chat`。
两侧各自单测都绿，因为没人检查「跨包引用」。这里把判据钉成机器可判的一条：
按 AST 读 import，越界即失败，不靠人眼。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # server/
APP = ROOT / "app"

# 智能体不许碰的问数线管线（工具库、PG、提示词存取不在此列：那是共用底层）
AGENT_FORBIDDEN = {
    "app.secretary.agent",
    "app.secretary.agent_v2",
    "app.secretary.router",
    "app.secretary.route_rule",
    "app.secretary.preprocess",
    "app.secretary.confirm",
    "app.secretary.name_fix",
    "app.secretary.qa_log",
    "app.secretary.impact",
}

# 已删除的模块：全仓不许再引用（连同名字都别留）
GONE = {"app.secretary.router", "app.secretary.route_rule", "app.secretary.impact_agent"}

SKIP_PARTS = {"__pycache__"}


def _modules(tree: ast.AST) -> set[str]:
    """把 from X import a, b 摊成 X.a / X.b，和 import X 放在一起。"""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for a in node.names:
                out.add(("%s.%s" % (mod, a.name)) if mod else a.name)
            out.add(mod)
    return out


def _files(pkg: Path) -> list[Path]:
    return [p for p in pkg.rglob("*.py") if not (SKIP_PARTS & set(p.parts))]


def _rel(p: Path) -> str:
    return str(p.relative_to(ROOT.parent))


def main() -> int:
    bad: list[str] = []
    checked = 0

    for path in _files(APP):
        try:
            # utf-8-sig：仓库里有两个文件带 BOM，import 时 Python 自己会吞掉，
            # 直接 ast.parse 字符串不会 —— 这里跟 import 保持一致。
            mods = _modules(ast.parse(path.read_text(encoding="utf-8-sig")))
        except SyntaxError as exc:
            bad.append("%s 语法错：%s" % (_rel(path), exc))
            continue
        checked += 1
        under_agent = "app/agent" in str(path.relative_to(ROOT)).replace("\\", "/")
        under_sec = "app/secretary" in str(path.relative_to(ROOT)).replace("\\", "/")

        for m in sorted(mods):
            if m in GONE:
                bad.append("%s 引用了已删除的模块 %s" % (_rel(path), m))
            elif under_agent and m in AGENT_FORBIDDEN:
                bad.append("%s 是智能体，却引用问数线管线 %s" % (_rel(path), m))
            elif under_sec and (m == "app.agent" or m.startswith("app.agent.")):
                bad.append("%s 是问数线，却引用智能体 %s" % (_rel(path), m))

    print("  扫过 %d 个 py 文件" % checked)
    for line in bad:
        print("  [FAIL] " + line)
    if bad:
        print("\n结果：%d 处越界" % len(bad))
        return 1

    print("  [PASS] 智能体未引用问数线管线（%d 个禁项）" % len(AGENT_FORBIDDEN))
    print("  [PASS] 问数线未引用智能体")
    print("  [PASS] 已删除模块（router / route_rule / impact_agent）无残留引用")
    print("\n结果：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
