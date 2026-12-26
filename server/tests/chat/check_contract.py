# -*- coding: utf-8 -*-
"""契约自检：`python server/tests/chat/check_contract.py`，退出码 0 = 通过。

检查 chat-api.md 的五个必需小节、Task 12 字段、值域、落库路径、状态映射、错误码、
22 条接口示例，以及溯源参数用 around_message_id。
"""
from __future__ import annotations

import sys
from pathlib import Path

DOC = Path(__file__).resolve().parents[2] / "docs" / "chat-api.md"

TASK_FIELDS = ["id", "title", "owner", "due", "status", "priority", "done_way",
               "standard", "basis", "advice", "source_message_id", "conversation_id"]
ERRORS = ["NOT_MEMBER", "NOT_OWNER", "NOT_FOUND", "BAD_MEMBER", "BAD_NAME", "BAD_FILE",
          "BAD_SEQ", "BAD_ADVICE", "BAD_DUE", "OWNER_CANNOT_LEAVE", "DRAFT_NOT_FOUND",
          "DRAFT_CLOSED", "MSG_NOT_FOUND", "URGE_TOO_SOON", "TODO_FORBIDDEN"]


def check() -> list[str]:
    text = DOC.read_text(encoding="utf-8")
    fails: list[str] = []

    for section in ("## 1. 值域", "## 2. 状态与前端映射", "## 3. 落库路径",
                    "## 4. 错误码", "## 16. 字段对照"):
        if section not in text:
            fails.append("缺小节：%s" % section)

    if "Task = {" not in text:
        fails.append("缺 Task 定义")
    for field in TASK_FIELDS:
        if '"%s"' % field not in text.split("Task = {", 1)[1].split("```", 1)[0]:
            fails.append("Task 缺字段：%s" % field)

    for token in ("RFC3339", "Asia/Shanghai", "`pending` / `doing` / `waiting` / `closed`",
                  "`high` / `mid` / `low`", "overdue", "`due_at`"):
        if token not in text:
            fails.append("值域缺：%s" % token)

    for row in ("`pending` | `confirmed`", "`doing` | `doing`", "`waiting` | `waiting`",
                "`closed` | `done`", "`cancelled` | `ignored`"):
        if row not in text:
            fails.append("状态映射缺：%s" % row)

    for code in ERRORS:
        if code not in text:
            fails.append("错误码缺：%s" % code)

    for i in range(1, 23):
        if ("示例 %d/22" % i) not in text:
            fails.append("缺示例 %d/22" % i)

    if "around_message_id" not in text:
        fails.append("缺 around_message_id")
    if "around_seq" in text:
        fails.append("仍在用 around_seq")

    # 契约与代码硬一致（三检抓出的 5 处 + 迁移说明）
    ex5 = text.split("示例 5/22", 1)[1].split("示例 6/22", 1)[0]
    if "→ 200" not in ex5 or "→ 201" in ex5:
        fails.append("示例 5 的响应码与代码不一致（应为 200）")
    if "`/todo/sent` 按 `created_at` 倒序" not in text:
        fails.append("缺 /todo/sent 按 created_at 倒序的说明")
    if '`{"conversation_id":1,"login":"li"' not in text:
        fails.append("已读回包未写 conversation_id/login")
    ex20 = text.split("示例 20/22", 1)[1].split("示例 21/22", 1)[0]
    if '"message"' not in ex20:
        fails.append("催办回包未写 message")
    if "422（非整数）" not in text:
        fails.append("BAD_SEQ 未写非整数 422")
    if "migrate_todo_message_id.py" not in text:
        fails.append("缺 message_id 迁移说明")

    return fails


def main() -> int:
    fails = check()
    if fails:
        print("[FAIL] 契约自检不通过：")
        for f in fails:
            print("  - " + f)
        return 1
    print("[PASS] chat-api.md v0.2 契约自检通过（12 字段、22 条示例、值域/落库/映射/错误码齐全）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
