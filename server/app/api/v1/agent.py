# -*- coding: utf-8 -*-
"""问数智能体 HTTP 接口（2026-10-15 单进程合并，原 agent/server.py 改写为 FastAPI 路由）。

路径保持原样（`/api/ask`、`/api/sessions`、`/api/history`、`/api/stats`、`/api/gaps`、
`/api/feedback`、`/api/page`、`/api/models`、`/api/skill/*`、`/api/report*`、`/api/asr*`），
与知识库的 `/api/v1/*` 天然不冲突 ⇒ **前端三个静态页零改动**（相对路径照旧命中）。

与原 http.server 实现的差异（合并带来的改进）：
1. `ask` / `sessions` / `history` 等需要 **JWT 登录**（原来零认证）——
   `user_id` 取当前登录用户，对话记录与账号真正挂上；
2. 检索身份 = 当前登录用户（`kb_adapter.set_actor`），
   问答只能检索到「公开 + 自己上传的」，与 Web 界面口径一致；
3. 预热改由 lifespan 调 `preheat()`（semantic 字典 + 会话摘要补跑）。
"""
from __future__ import annotations

import os
import threading
import time
import uuid
import contextvars

from fastapi import APIRouter, Depends, Query, Request
import json as _json
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from app.core.deps import CurrentActor, get_current_actor
from app.secretary import agent as agent_mod
from app.services import screen_intent as screen_intent_svc
from app.secretary import config as sec_config
from app.secretary import kb_adapter, qa_log, tools_asr
from app.secretary.gaps import list_gaps
from app.schemas.agent import AskResponse


def _jr(data, status_code: int = 200) -> Response:
    """统一 JSON 响应。

    ⚠️ 必须先 json.dumps(default=str) 再包 Response：Starlette 的
    JSONResponse **没有 default 参数**，而 PG numeric / MySQL decimal 列
    会返回 Decimal 对象，直接丢给它会 TypeError（原 http.server 实现就是
    手动 dumps(default=str)，这里保持一致）。
    """
    return Response(
        content=_json.dumps(data, ensure_ascii=False, default=str),
        status_code=status_code,
        media_type="application/json",
    )

router = APIRouter(tags=["问数智能体"])

# 流式提问的任务表（2026-11-08）：task_id → {trace, done, result, started}
# 只放内存，进程重启就丢 —— 它就是给「边跑边看」用的，不需要持久化。
_TASKS: dict = {}
_TASKS_TTL = 30 * 60          # 半小时后清掉，避免长跑进程一直涨


def _TASKS_GC() -> None:
    now = time.time()
    for k in [k for k, v in _TASKS.items()
              if now - float(v.get("started") or 0) > _TASKS_TTL]:
        _TASKS.pop(k, None)


# ══════════════════════════════════════════════════════════════
#  检索范围（知识库选择）——校验 + 默认范围
# ══════════════════════════════════════════════════════════════

def _parse_kb_ids(raw):
    """把前端传来的 kb_ids 解析成 int 列表（非数字项直接忽略，不报错）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for x in raw:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _resolve_kb_scope(requested):
    """把请求的 kb_ids 收敛为「可用」集合。返回 (kb_ids, explicit)。

    explicit=True  → 用户显式勾选了，返回校验通过的子集（空集 = 全都不可用）
    explicit=False → 用户没选，返回 `qa_enabled` 的库（可能为空 ⇒ 调用方用配置默认）

    ⚠️ 必须**服务端**校验：不能只信前端传来的 kb_ids，否则构造请求即可检索
       任意知识库。当前知识库没有「库级权限」（所有登录用户可读），
       所以校验 = 「库存在且 status=active」；将来若引入库级权限，只改这里。

    ⚠️ 为什么默认范围用「库上打标记」而不是配置里写 id 列表：
       自增 id 会因删库/建库漂移（删除不复用、新建拿更大值），写死的配置会悬空。
       标记则随库走：新建库勾选即生效、删库自动移出。
    """
    from sqlalchemy import select as _select

    from app.core.database import SessionLocal
    from app.models import KnowledgeBase

    db = SessionLocal()
    try:
        rows = db.execute(
            _select(KnowledgeBase.id, KnowledgeBase.qa_enabled)
            .where(KnowledgeBase.status == "active")
        ).all()
    finally:
        db.close()

    readable = {int(r[0]) for r in rows}
    if requested:
        return [k for k in requested if k in readable], True
    marked = [int(r[0]) for r in rows if r[1]]
    if marked:
        return marked, False
    # ★ 2026-10-20：一个库都没标 qa_enabled 时，**不再退回写死的 config.KB_IDS**
    #   —— 那个 id 会随删库/重建漂移，悬空后检索静默返回 0 条。
    #   改为动态默认（有切片的 active 库），保证「总有一个能用的默认库」。
    from app.secretary import kb_adapter as _kb_adapter

    return _kb_adapter.default_kb_ids(), False

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(os.path.dirname(HERE), "secretary", "static")
ASR_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "output", "asr"
)


# ══════════════════════════════════════════════════════════════
#  预热（lifespan 调用）：语义字典 + 会话摘要补跑
# ══════════════════════════════════════════════════════════════

def preheat() -> None:
    """后台预热。与原 server.py 的 _preheat 等价，异常不影响服务。"""

    def warm_semantic():
        try:
            from app.secretary import semantic

            t0 = time.time()
            semantic.warm()
            print(f"[启动] 语义字典就绪（耗时 {time.time() - t0:.1f}s）", flush=True)
        except Exception as e:                     # noqa: BLE001
            print(f"[启动] 语义字典预热异常（不影响服务，首个请求会补建）：{e}", flush=True)

    def resume_tasks():
        try:
            from app.secretary import session_summary

            st = session_summary.status()
            n = session_summary.recover() if st.get("available") else 0
            print(
                f"[启动] 会话摘要{'就绪' if st.get('available') else '未启用'}"
                f"（{st.get('source', '?')}，每 {st.get('every', 0)} 轮，补跑 {n} 场）",
                flush=True,
            )
        except Exception as e:                     # noqa: BLE001
            print(f"[启动] 会话摘要不可用（不影响问答）：{e}", flush=True)

    threading.Thread(target=warm_semantic, daemon=True, name="semantic-preheat").start()
    threading.Thread(target=resume_tasks, daemon=True, name="resume-tasks").start()


# ══════════════════════════════════════════════════════════════
#  健康检查（公开，探活用）
# ══════════════════════════════════════════════════════════════

@router.get("/health", summary="问数智能体健康检查")
def health():
    kb = kb_adapter.health(timeout=8)
    try:
        from app.secretary import name_fix, session_summary

        nf = name_fix.status()
        ss = session_summary.status()
    except Exception:                              # noqa: BLE001
        nf, ss = {"available": False}, {"available": False}
    return {
        "ok": True,
        "model": sec_config.MODEL,
        "channel": sec_config.MODEL_CHANNEL,
        "name_fix": nf.get("available", False),
        "name_fix_source": nf.get("source", ""),
        "qa_log": True,
        "kb": kb.get("available", False),
        "kb_reason": kb.get("reason", ""),
        "session_summary": ss.get("available", False),
    }


# ══════════════════════════════════════════════════════════════
#  问答核心：POST /api/ask（需登录）
# ══════════════════════════════════════════════════════════════

@router.post(
    "/ask",
    summary="提问（需登录；检索范围 = kb_ids，或「参与智能问答」标记的库）",
    response_model=AskResponse,
    responses={403: {"description": "所选知识库全部不可用（不存在 / 已停用 / 无权限）"}},
)
async def ask(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    return await _ask_entry(request, actor)


@router.post(
    "/ask/data",
    summary="问数（同一个接口的别名，行为与 /api/ask 完全一致）",
    response_model=AskResponse,
    responses={403: {"description": "所选知识库全部不可用（不存在 / 已停用 / 无权限）"}},
)
async def ask_data(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    """别名：保留给大屏与外部对接（它们只认 /api/ask/data）。

    2026-12-02 起两个路径走同一段代码：问数接口只做查数，不再分线、不再转交智能体。
    要读文件、出文件，走 `/api/agent/run`。
    """
    return await _ask_entry(request, actor)


# ══════════════════════════════════════════════════════════════
#  空现场（FR-EMPTY-001）：库里没有任何业务配置时的回答
#  一句话说清「还没配」，**不给数字**（编数字是最坏的退化方式）。
# ══════════════════════════════════════════════════════════════

SITE_EMPTY_ANSWER = ("该现场尚未配置业务内容，暂时无法取数。"
                     "请先把本现场的提示词、口径与知识库配置进这个库，再从页面重新提问。")
SITE_EMPTY_HINT = "该现场尚未配置"


def SITE_EMPTY_PAYLOAD(session_id: str) -> dict:
    return {"answer": SITE_EMPTY_ANSWER, "site_empty": True, "hint": SITE_EMPTY_HINT,
            "session_id": session_id, "qa_id": None, "trace": [],
            "steps": [], "files": [], "evidence": {}}


async def _ask_entry(request: Request, actor: CurrentActor):
    # ★ 同一个 URL 收两种请求（2026-10-19 加，见 docs/03-设计/办公文档能力-接口设计.md）：
    #   ① application/json           —— 现状，纯问答
    #   ② multipart/form-data        —— "文件 + 问题一起发"（豆包式一步到位）
    #   判断依据只能是 Content-Type：前端拖文件时不需要先调上传接口。
    #   2026-12-02：文件不再进这条链路（只查数），带了就回一条 doc_warnings 说明被忽略。
    _ctype = (request.headers.get("content-type") or "").lower()
    uploaded = []
    if _ctype.startswith("multipart/form-data"):
        form = await request.form()
        data = {k: v for k, v in form.items() if not getattr(v, "filename", None)}
        uploaded = [v for v in form.values() if getattr(v, "filename", None)]
    else:
        data = await _read_json(request)
    q = (data.get("question") or "").strip()
    if not q:
        return _jr({"answer": "问题为空", "trace": []})

    session_id = (data.get("session_id") or "").strip() or ("s_" + uuid.uuid4().hex)
    # ── 空现场（FR-EMPTY-001 / AC-03）────────────────────────────
    # 这个库还没有任何业务配置时**不查库、不编数字**，直接说清（UI-004 同一句文案）。
    from app.core import site as _site

    if _site.business_empty():
        return _jr(SITE_EMPTY_PAYLOAD(session_id))

    model = data.get("model") or None
    max_steps = data.get("max_steps") or None
    profile = (data.get("profile") or "").strip() or None
    # 会话与身份：不传 session_id 则服务端生成；user_id 取当前登录用户（统一用户表）
    session_id = session_id
    user_code = (data.get("uid") or data.get("user_code") or "").strip() or None
    user_name = (data.get("user_name") or "").strip() or actor.display_name or actor.username
    channel = (data.get("channel") or "").strip() or "web"
    history_turns = data.get("history_turns")
    want_page = bool(data.get("want_page"))
    # 大屏跳转意图（2026-10-21）：只有大屏前端才带这个开关，其它调用方一律不调，
    # 免得每个问题都替大屏多等一次模型识别。multipart 时值是字符串，要按文本判。
    want_screen = str(data.get("want_screen") or "").strip().lower() in ("1", "true", "yes", "on")
    page_async = (data.get("page_mode") or "").strip().lower() == "async"
    scope = (data.get("scope") or data.get("business_scope") or "").strip() or None
    today = (data.get("today") or data.get("business_date") or "").strip() or None
    client_ip = request.client.host if request.client else None

    # ── 带文件：本接口只查数，不理文件（2026-12-02）────────────────────
    # 读文件、出文件是智能体（/api/agent/run）的事。这里照实说一句，不静默丢。
    _want_ids = _parse_file_ids(data.get("file_ids"))
    file_warnings: list[str] = []
    if uploaded or _want_ids:
        file_warnings.append(
            '本接口只问数：忽略随附的 %d 个文件' % (len(uploaded) + len(_want_ids)))

    # 检索范围：前端可传 kb_ids（问答页勾选的库）；不传则用库里 qa_enabled 的库。
    # 服务端校验后才生效（见 _resolve_kb_scope）—— 防止构造请求越权检索。
    kb_scope, explicit_kb = _resolve_kb_scope(_parse_kb_ids(data.get("kb_ids")))
    if explicit_kb and not kb_scope:
        return _jr(
            {"answer": "所选知识库不可用（不存在、已停用或没有权限）",
             "trace": [], "session_id": session_id},
            status_code=403,
        )
    # ★ 2026-10-21：把「我的资料库」并进检索范围。
    #   只并**本人**的库（personal_kb.ensure 按 created_by 查/建），别人的库进不来；
    #   库不存在/数据库故障时**不阻断问答**，只少一路召回。
    try:
        from app.secretary import personal_kb as _pkb
        kb_scope = _pkb.with_personal(kb_scope, actor.user_id, actor.username)
    except Exception as exc:                       # noqa: BLE001
        print('[ask] 个人资料库并入失败（不影响回答）：%s' % str(exc)[:120])

    # 检索身份 = 当前登录用户（线程/协程内生效，问答结束自动失效）
    kb_adapter.set_actor(actor)
    # 检索范围同样走上下文登记（None/[] ⇒ 用配置默认 qa_enabled 的库）。
    # ⚠️ 不要给 ask() 传 kb_ids：它是同步函数，kb_search 由模型自主调用，
    #    参数传不进去，只能靠 ContextVar；run_in_threadpool 会复制上下文。
    kb_adapter.set_scope(kb_scope)

    # ── 流式提问（2026-11-08）：把 ask 丢到后台线程，接口立刻返回 task_id；
    #    前端轮询 /api/ask/progress 就能实时看到每一步（trace 是同一个 list）。
    # 为什么要另起线程而不是 run_in_threadpool：run_in_threadpool 会等结果，
    #    而这里要「先返回、边跑边读」。contextvars 必须手动复制，否则
    #    kb_adapter 的登录身份/检索范围在新线程里是空的（kb_search 会 403）。
    if str(data.get("stream") or "").strip().lower() in ("1", "true", "yes", "on"):
        _TASKS_GC()
        tid = "t_" + uuid.uuid4().hex[:12]
        state = {"trace": [], "done": False, "result": None, "stop": False,
                 "started": time.time(), "session_id": session_id}
        _TASKS[tid] = state
        _ctx = contextvars.copy_context()

        def _work(tid=tid, state=state, _ctx=_ctx):
            try:
                rr = agent_mod.ask(
                    q, model=model, max_steps=max_steps, profile=profile,
                    want_page=want_page, today=today, scope=scope,
                    page_async=page_async, session_id=session_id,
                    user_id=actor.user_id, user_code=user_code or actor.username,
                    client_ip=client_ip, channel=channel, history_turns=history_turns,
                    trace=state["trace"],
                    should_stop=lambda: bool(state.get("stop")))
            except Exception as e:                 # noqa: BLE001
                rr = {"input_question": q, "session_id": session_id,
                      "answer": (str(e) if isinstance(e, agent_mod.ModelUnavailable)
                                 else "服务异常：" + type(e).__name__ + " " + str(e)),
                      "trace": state["trace"], "steps": len(state["trace"])}
            state["result"] = rr
            state["done"] = True
            state["ended"] = time.time()

        threading.Thread(target=_ctx.run, args=(_work,), daemon=True).start()
        return _jr({"task_id": tid, "stream": True, "session_id": session_id})

    try:
        # ⚠️ 必须丢线程池执行（2026-10-16 修的真实故障）：
        #    agent_mod.ask 内部是**同步**调模型（urllib，单次几十秒），
        #    直接写在 async def 里会占住事件循环 ⇒ 这期间**所有人的请求**都要排队
        #    （连同步 def 的知识库端点也发不出响应），表现为「一个人提问、全站转圈」。
        #    anyio 的 to_thread 会**复制上下文** ⇒ kb_adapter 的身份/检索范围不会丢。
        r = await run_in_threadpool(
            agent_mod.ask,
            q,
            model=model,
            max_steps=max_steps,
            profile=profile,
            want_page=want_page,
            today=today,
            scope=scope,
            page_async=page_async,
            session_id=session_id,
            user_id=actor.user_id,
            user_code=user_code or actor.username,
            client_ip=client_ip,
            channel=channel,
            history_turns=history_turns,
            # 检索范围已在上面用 kb_adapter.set_scope(kb_scope) 登记到线程上下文；
            # 不给 ask() 传 kb_ids（2026-10-20 cce1d3e 的方案，合流时被覆盖过一次，
            # 2026-10-21 恢复：形参传不进去那一步，kb_search 由模型自主调用）。
        )
    except Exception as e:                         # noqa: BLE001
        # 模型不可用（网关没这个模型 / 连不上）时说人话，不要把 HTTPError 抛给用户看
        detail = (str(e) if isinstance(e, agent_mod.ModelUnavailable)
                  else "服务异常：" + type(e).__name__ + " " + str(e))
        r = {
            "input_question": q, "question": q, "session_id": session_id,
            "answer": detail, "trace": [],
            "no_db_query": True, "db_query_count": 0, "elapsed_ms": 0, "steps": 0,
            "model": model or sec_config.MODEL,
        }
        # ⚠️ 失败也必须留痕（2026-10-16 修的真实故障）
        #    ask() 的落库在函数末尾，模型一炸异常就冲出去了，那一段执行不到
        #    ⇒ 用户表现为「问了好几句，历史记录里一条都没有」——而这恰恰是最该
        #    留下来排查的情况。这里补一次落库，error 文本就当 answer 存进去。
        #    落库本身再失败也绝不能再抛，否则连错误响应都发不出去。
        try:
            rec = qa_log.save(
                r, session_id=session_id, user_id=actor.user_id,
                user_code=user_code or actor.username,
                client_ip=client_ip, channel=channel,
            )
            r["qa_id"] = rec.get("qa_id")
        except Exception as log_exc:               # noqa: BLE001
            print('[qa_log] 失败轮次落库也失败：%s: %s'
                  % (type(log_exc).__name__, log_exc), flush=True)
    r["user_name"] = user_name
    if file_warnings:
        r["doc_warnings"] = file_warnings

    # ── 大屏跳转意图（2026-10-21）──────────────────────────────────────
    # 只有带 want_screen 的调用（大屏前端）才调，其它调用方零开销。
    # 用**补全后**的问题：completed_question 只做地名/时间补全、不改写语义，
    # 比原始问法更容易被对方识别（「S错」已纠成「S」、「今年」已补成具体年份）。
    # 结果**平铺**进响应（layer / method / mainId / data，字段名与对方一致）；
    # 调用失败或没识别就什么都不加 —— 前端没有 method 即不跳转，正常看问答。
    if want_screen and screen_intent_svc.enabled():
        try:
            _si = await run_in_threadpool(
                screen_intent_svc.preview,
                r.get("completed_question") or r.get("fixed_question") or q,
            )
            if _si:
                r.update(_si)
        except Exception as _exc:      # noqa: BLE001 - 增强能力，绝不影响问答
            print('[screen] 跳转识别跳过：%s: %s' % (type(_exc).__name__, _exc), flush=True)

    return _jr(r)


@router.post("/ask/stop", summary="停止生成（配 POST /api/ask {stream:true}）")
def ask_stop(task_id: str = Query(default=""),
             actor: CurrentActor = Depends(get_current_actor)):
    """把这一问标记为停止：模型循环下一轮开头就收手，返回已查到的部分。"""
    t = _TASKS.get(task_id)
    if not t:
        return _jr({"ok": False, "error": "任务不存在或已过期"}, status_code=404)
    t["stop"] = True
    return _jr({"ok": True, "task_id": task_id})


@router.get("/ask/progress", summary="提问进度：边跑边看每一步（配 POST /api/ask {stream:true}）")
def ask_progress(task_id: str = Query(default=""),
                 actor: CurrentActor = Depends(get_current_actor)):
    """返回这一问已经跑过的步骤；跑完再把完整结果一起给出来。

    步骤就是 ask() 里的 trace —— 同一个 list，边写边读，所以能看到
    「判分流 → 纠错 → 补全 → 定稿 → 每个工具调用 → 写回答」。
    """
    t = _TASKS.get(task_id)
    if not t:
        return _jr({"done": True, "steps": [], "error": "任务不存在或已过期"}, status_code=404)
    steps = []
    for s in list(t.get("trace") or []):
        item = dict(s)
        if isinstance(item.get("content"), str) and len(item["content"]) > 800:
            item["content"] = item["content"][:800] + '…'
        r = item.get("result")
        if isinstance(r, dict):
            r = dict(r)
            if isinstance(r.get("text"), str) and len(r["text"]) > 800:
                r["text"] = r["text"][:800] + '…'
            item["result"] = r
        steps.append(item)
    out = {"done": bool(t.get("done")), "steps": steps,
           "session_id": t.get("session_id"),
           "elapsed_ms": int((time.time() - float(t.get("started") or time.time())) * 1000)}
    if t.get("done"):
        out["result"] = t.get("result")
    return _jr(out)


def _parse_file_ids(raw) -> list[str]:
    """容错解析 file_ids：接受数组、单个字符串、逗号分隔字符串。

    前端传什么形状都有（`["f_x"]` / `"f_x"` / `"f_x,f_y"`），这里统一成列表，
    免得因为一个格式问题让整次提问失败。
    """
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = str(raw).replace("，", ",").split(",")
    out: list[str] = []
    for it in items:
        s = str(it).strip()
        if s and s not in out:
            out.append(s)
    return out


async def _read_json(request: Request) -> dict:
    """宽容解析 JSON：空 body 返 {}，非法 JSON 返 {}（由各接口自行判定）。"""
    raw = await request.body()
    if not raw:
        return {}
    import json

    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:                              # noqa: BLE001
        return {}


# ══════════════════════════════════════════════════════════════
#  历史会话 / 统计 / 缺口 / 异步页面 / 模型清单（需登录）
# ══════════════════════════════════════════════════════════════

def _can_view_all_chats(actor) -> bool:
    """能否查看**所有人**的对话历史（管理员/审计用）。

    ⚠️ 判据用权限码 + 角色码，不写死用户名：
       - 写死 'admin' 会在换管理员账号后失效；
       - 只看角色又会漏掉通过权限直接授权的账号。
    两个条件取并集：有 system:* 运维权限码，或角色名是 admin 系。
    """
    perms = set(actor.permissions or [])
    if perms & {"system:config", "system:audit", "user:read", "user:list"}:
        return True
    roles = {str(x).strip().lower() for x in (actor.role_codes or [])}
    return bool(roles & {"admin", "super_admin", "superadmin", "sys_admin"})


@router.get("/sessions", summary="会话列表（默认只看自己；管理员可看全部）")
def sessions(
    limit: int = Query(default=0),
    offset: int = Query(default=0),
    all_users: bool = Query(default=False, description="管理员专用：返回所有人的会话"),
    actor: CurrentActor = Depends(get_current_actor),
):
    """会话列表。

    默认只返回当前登录用户自己的（统一用户后不再需要 uid 参数）。
    limit=0（不传）= 全部返回，受 config.API_MAX_ROWS 防呆上限保护。

    ★ 2026-10-20 加 `all_users`：
    管理员反馈「看不到别人的对话历史」—— 但这不是 bug，是**权限按设计生效**了：
    普通用户 A 问的会话归属 A，admin 查自己自然看不到。
    运维/审计场景确实需要「看全部」，所以加这个开关，并且**必须校验权限**，
    否则任何登录用户构造函数就能翻别人的问答原文。
    """
    if all_users and not _can_view_all_chats(actor):
        all_users = False
    try:
        data = qa_log.list_sessions(
            # all_users：两个过滤条件都不传 ⇒ list_sessions 不过滤
            user_id=None if all_users else actor.user_id,
            user_code=None if (all_users or actor.user_id) else actor.username,
            limit=limit or None, offset=offset or 0,
        )
        # ★ 前端要决定「全用户」开关显不显示。让它自己猜角色名不可靠
        #   （实测 /auth/me 返回的 role_names、administrator_flag 都是 None），
        #   所以由服务端直接告诉它 —— 判据只在一处，不会前后端不一致。
        data['can_view_all'] = _can_view_all_chats(actor)
        data['all_users'] = all_users
        return _jr(data)
    except Exception as e:                         # noqa: BLE001
        return _jr(
            {"total": 0, "returned": 0, "limit": 0, "offset": 0,
             "truncated": False, "sessions": [],
             "error": "%s: %s" % (type(e).__name__, str(e)[:200])}
        )


@router.delete("/sessions/{session_id}", summary="删除一场历史会话（软删，仅限本人）")
@router.post("/sessions/{session_id}/delete", summary="删除历史会话（兼容不支持 DELETE 的前端）")
def delete_session(session_id: str, request: Request,
                   actor: CurrentActor = Depends(get_current_actor)):
    """删除历史会话。

    同时挂了 DELETE /api/sessions/{id} 和 POST /api/sessions/{id}/delete：
    后者是给**不方便发 DELETE** 的前端用的（有些网关/老代理会拦 DELETE）。
    两个都走同一段逻辑，不存在两套行为。

    ⚠️ 必须是**本人的**会话：session_id 会出现在页面、日志、截图中，不是密钥。
       只按 session_id 删 = 知道 id 就能删别人的历史。
       归属不符时统一返回 404（不返回 403）—— 否则等于告诉对方「这个 id 存在」。
    """
    sid = (session_id or "").strip()
    if not sid:
        return _jr({"error": "缺少 session_id"}, status_code=400)
    try:
        r = qa_log.delete_session(sid, user_id=actor.user_id,
                                  user_code=None if actor.user_id else actor.username)
    except Exception as e:                         # noqa: BLE001
        return _jr({"error": "%s: %s" % (type(e).__name__, str(e)[:200]),
                    "session_id": sid}, status_code=500)
    if not r.get("ok"):
        return _jr({"error": r.get("reason") or "删除失败", "session_id": sid},
                   status_code=404)
    try:                                           # 删除是敏感操作，审计留痕
        from app.core.database import SessionLocal
        from app.services import audit

        db = SessionLocal()
        try:
            audit.log_action(
                db, actor=actor, action=audit.AuditAction.CHAT_DELETE,
                resource_type="chat_session", resource_name=sid,
                detail={"session_id": sid}, request=request, commit=True,
            )
        finally:
            db.close()
    except Exception as e:                         # noqa: BLE001  审计失败不影响删除结果
        print("[audit] 会话删除留痕失败：%s: %s" % (type(e).__name__, e), flush=True)
    return _jr({"ok": True, "session_id": sid})


@router.get("/history", summary="某场会话的历史记录（含每轮口径/质量信息）")
def history(
    session_id: str = Query(default=""),
    limit: int = Query(default=0),
    with_steps: bool = Query(default=False),
    actor: CurrentActor = Depends(get_current_actor),
):
    sid = (session_id or "").strip()
    if not sid:
        return _jr({"error": "缺少 session_id"}, status_code=400)
    try:
        r = qa_log.get_history(sid, limit=limit or None, with_steps=with_steps)
        if r is None:
            return _jr({"error": "session 不存在", "session_id": sid}, status_code=404)
        # ★ 归属校验（2026-10-20 补）：原来只查 session_id，任何登录用户
        #   拿到别人的 id 就能看别人的问答原文。会话行里有 user_id，比对即可。
        owner = (r.get("session") or {}).get("user_id")
        if owner not in (None, "") and actor.user_id is not None:
            try:
                same = int(owner) == int(actor.user_id)
            except (TypeError, ValueError):
                same = str(owner) == str(actor.user_id)
            if not same:
                return _jr({"error": "session 不存在", "session_id": sid}, status_code=404)
        return _jr(r)
    except Exception as e:                         # noqa: BLE001
        return _jr(
            {"error": "%s: %s" % (type(e).__name__, str(e)[:200]), "session_id": sid},
            status_code=500,
        )


@router.get("/stats", summary="记录库概览（问答量/缺口数/未核实数/纠错命中）")
def stats(actor: CurrentActor = Depends(get_current_actor)):
    try:
        return _jr(qa_log.stats())
    except Exception as e:                         # noqa: BLE001
        return _jr({"error": "%s: %s" % (type(e).__name__, str(e)[:200])}, status_code=500)


@router.get("/gaps", summary="知识缺口清单（模型回答不了的问题）")
def gaps(limit: int = Query(default=200), actor: CurrentActor = Depends(get_current_actor)):
    try:
        rows = list_gaps(limit)
    except Exception as e:                         # noqa: BLE001
        return _jr({"total": 0, "rows": [], "error": str(e)[:200]})
    return _jr({"total": len(rows), "rows": rows})


@router.get("/models", summary="可选模型清单（online=公网网关实测可用；local=内网已部署）")
def models(actor: CurrentActor = Depends(get_current_actor)):
    return _jr({"default": sec_config.MODEL, "models": sec_config.MODELS})


@router.get("/presets", summary="预设问题清单（问答页一键提问用）")
def presets(actor: CurrentActor = Depends(get_current_actor)):
    """预设问题。

    不需要登录也能给（纯静态清单），但这里仍然走 get_current_actor ——
    与其它问答接口保持同一套鉴权口径，避免出现「公开端点」被单独扫。
    文案与分组的维护约定见 `app/secretary/presets.py` 顶部注释。
    """
    from app.secretary import presets as _presets

    return _jr(_presets.payload())


@router.post("/feedback", summary="给某次回答打评价（1 赞 / 0 踩）")
async def feedback(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    data = await _read_json(request)
    qa_id = data.get("qa_id")
    if qa_id in (None, ""):
        return _jr({"error": "缺少 qa_id（取 /api/ask 返回里的 qa_id）"}, status_code=400)
    try:
        qa_id = int(qa_id)
    except (TypeError, ValueError):
        return _jr({"error": "qa_id 必须是整数"}, status_code=400)
    try:
        fb = int(data.get("feedback"))
    except (TypeError, ValueError):
        return _jr({"error": "feedback 必须是 1（赞）或 0（踩）"}, status_code=400)
    try:
        n = await run_in_threadpool(qa_log.set_feedback, qa_id, fb, data.get("note"))
        return _jr({"ok": n > 0, "updated": n, "qa_id": qa_id, "feedback": fb})
    except Exception as e:                         # noqa: BLE001
        return _jr({"error": "%s: %s" % (type(e).__name__, str(e)[:200])}, status_code=500)


# ══════════════════════════════════════════════════════════════
#  语音识别（需登录）：原始二进制上传，5 阶段全链路返回
# ══════════════════════════════════════════════════════════════

@router.post("/asr", summary="语音识别（浏览器录音 → 转写 → 纠错）")
async def asr(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    raw = await request.body()
    fname = (request.headers.get("X-Filename") or "rec.webm").replace("\\", "_").replace("/", "_")
    os.makedirs(ASR_DIR, exist_ok=True)
    save_to = os.path.join(ASR_DIR, time.strftime("%Y%m%d_%H%M%S_") + fname)
    with open(save_to, "wb") as f:
        f.write(raw)
    try:
        # ⚠️ 语音识别是最长的阻塞（内部 time.sleep 轮询，最长 180 秒），
        #    必须丢线程池 —— 否则一个人录音，全站转圈三分钟。
        r = await run_in_threadpool(tools_asr.transcribe, save_to)
    except Exception as e:                         # noqa: BLE001
        r = {"text": "", "error": type(e).__name__ + " " + str(e), "stages": []}
    r["saved_to"] = save_to
    r["bytes"] = len(raw)
    return _jr(r)


@router.get("/asr/sample", summary="示例音频（语音页演示用）")
def asr_sample():
    sample = os.path.join(os.path.dirname(ASR_DIR), "sample_asr.mp3")
    if os.path.exists(sample):
        with open(sample, "rb") as f:
            return Response(f.read(), media_type="audio/mpeg")
    return Response("sample not found", status_code=404, media_type="text/plain")

# ── 会话人设（2026-10-21，P2）────────────────────────────────────────
@router.post("/sessions/{session_id}/persona", summary="设置/清空某个会话的人设")
async def set_session_persona(session_id: str, request: Request,
                              actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import persona as P
    data = await _read_json(request)
    try:
        res = P.set_persona(session_id, name=data.get("name"),
                            text=data.get("text") or data.get("prompt"),
                            user_id=actor.user_id, user_code=actor.username)
    except P.PersonaError as exc:
        return _jr({"error": str(exc), "limits": P.limits()}, status_code=400)
    return _jr(res)


@router.get("/sessions/{session_id}/persona", summary="读某个会话的人设")
async def get_session_persona(session_id: str,
                              actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import persona as P
    return _jr({"session_id": session_id, "persona": P.get_persona(session_id),
                "limits": P.limits()})

# ── 个人知识库 / 个人偏好（2026-10-21，F4-2/F4-3）────────────────────
@router.get("/me/prefs", summary="我的文风与格式偏好")
def my_prefs(actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import prefs as P
    return _jr({"user_id": actor.user_id, "prefs": P.get(actor.user_id),
                "whitelist": {k: v[1] for k, v in P.WHITELIST.items()}})


@router.post("/me/prefs", summary="设置我的文风与格式（整体替换，空对象=清空）")
async def set_my_prefs(request: Request, actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import prefs as P
    data = await _read_json(request)
    # {"prefs": {}} 也要当成「清空」：写成 `data.get("prefs") or data` 时空对象是 falsy，
    # 会落回整个 body，被 normalize 当成不认识的键报 400（2026-12-03 实测）。
    body = data.get("prefs") if isinstance(data, dict) and "prefs" in data else data
    try:
        res = P.set(actor.user_id, body or {})
    except P.PrefError as exc:
        return _jr({"error": str(exc)}, status_code=400)
    return _jr(res)


@router.get("/me/personal-kb", summary="我的资料库（文件清单 + 统计）")
def my_personal_kb(actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import personal_kb as K
    try:
        kb_id = K.ensure(actor.user_id, actor.username)
        docs = K.list_docs(actor.user_id)
        return _jr({"kb_id": kb_id, **K.stats(actor.user_id), "documents": docs})
    except K.PersonalKbError as exc:
        return _jr({"error": str(exc)}, status_code=503)


@router.patch("/me/personal-kb/{doc_id}/type", summary="把本人资料库里的一份文件标成规则或资料")
async def set_personal_doc_type(doc_id: int, request: Request,
                                actor: CurrentActor = Depends(get_current_actor)):
    from app.secretary import personal_kb as K
    data = await _read_json(request)
    try:
        return _jr(K.set_doc_type(actor.user_id, doc_id, data.get("doc_type") or ""))
    except K.PersonalKbError as exc:
        return _jr({"error": str(exc)}, status_code=400)
