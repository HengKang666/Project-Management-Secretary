# -*- coding: utf-8 -*-
"""个人偏好（2026-12-03）：回答风格与身份追加归个人，格式偏好仍按白名单。

    python tests/test_personal_prefs.py

不连库：只验白名单校验、长度上限、以及"个人优先、身份只追加"这两条合并规则。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.secretary.prefs import PrefError, normalize, resolve_persona, resolve_style

FAILS = []
OKS = []


def check(name, ok, detail=""):
    (OKS if ok else FAILS).append(name)
    print(("  [ OK ] " if ok else "  [FAIL] ") + name + ((" | " + str(detail)) if detail else ""))


def _raises(fn, *a):
    try:
        fn(*a)
        return False
    except PrefError:
        return True


def main() -> int:
    check("落款 60 字以内通过", normalize({"sign_off": "某" * 60})["sign_off"] == "某" * 60)
    check("落款超 60 字被拒", _raises(normalize, {"sign_off": "某" * 61}))

    check("回答风格 2000 字通过",
          len(normalize({"answer_style": "某" * 2000})["answer_style"]) == 2000)
    check("回答风格超 2000 字被拒", _raises(normalize, {"answer_style": "某" * 2001}))
    check("身份追加 800 字通过", len(normalize({"persona": "某" * 800})["persona"]) == 800)
    check("身份追加超 800 字被拒", _raises(normalize, {"persona": "某" * 801}))

    check("未知键被拒（不静默丢）", _raises(normalize, {"nickname": "老王"}))

    check("个人风格优先", resolve_style("全站默认", {"answer_style": "我的风格"}) == "我的风格")
    check("没配就用全站默认", resolve_style("全站默认", {}) == "全站默认")
    check("只填空格不算配了", resolve_style("全站默认", {"answer_style": "   "}) == "全站默认")

    merged = resolve_persona("你是秘书", {"persona": "也是参谋长"})
    check("身份追加保留全局", merged.startswith("你是秘书") and "也是参谋长" in merged, merged)
    check("没有个人身份就只有全局", resolve_persona("你是秘书", {}) == "你是秘书")

    from app.agent import runtime

    try:
        out = runtime.style_text(2)
        check("读不到库也不抛（返回字符串）", isinstance(out, str), type(out))
    except Exception as exc:                       # noqa: BLE001
        check("读不到库也不抛（返回字符串）", False, exc)

    print("\n结果：%d 通过 / %d 失败" % (len(OKS), len(FAILS)))
    if FAILS:
        print("失败项：", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
