# -*- coding: utf-8 -*-
"""T0 验收：契约自检脚本通过 + 关键内容在文档里。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC = HERE.parents[1] / "docs" / "chat-api.md"


def test_check_contract_script_exits_zero():
    r = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "check_contract.py")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "[PASS]" in r.stdout


def test_task_has_exactly_twelve_fields():
    text = DOC.read_text(encoding="utf-8")
    block = text.split("Task = {", 1)[1].split("```", 1)[0]
    import re

    keys = re.findall(r'^\s{2}"([a-z_]+)":', block, re.M)
    assert sorted(keys) == sorted([
        "id", "title", "owner", "due", "status", "priority", "done_way", "standard",
        "basis", "advice", "source_message_id", "conversation_id"])


def test_twenty_two_examples_marked():
    text = DOC.read_text(encoding="utf-8")
    missing = [i for i in range(1, 23) if ("示例 %d/22" % i) not in text]
    assert missing == []


def test_around_message_id_not_seq():
    text = DOC.read_text(encoding="utf-8")
    assert "around_message_id" in text
    assert "around_seq" not in text
    assert "chat_message.id" in text
