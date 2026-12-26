"""FastAPI 应用入口。

启动时自动初始化数据库（幂等），可重复启动不会出错。
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.api.v1 import api_router

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("kb")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 68)
    logger.info("  %s 启动中", settings.app_name)
    logger.info("  模型通道 MODEL_CHANNEL = %s", settings.model_channel)
    logger.info("=" * 68)

    # ── 当前现场（引导配置 → 产品库）─────────────────────────
    # 连不上 / 没配置都不许中断启动：降级成「只有现场配置页」，比整机起不来好。
    from app.core import site

    try:
        _st = site.boot()
        logger.info("现场 | ok=%s | %s | %s", _st.get("ok"), _st.get("site_id") or "-",
                    _st.get("error") or "已连接")
    except Exception as exc:  # noqa: BLE001
        logger.error("现场引导失败（%s: %s），本实例只提供现场配置页", type(exc).__name__, exc)

    if site.ok():
        try:
            from app.db_init import init_database

            # 结构由 core/site.py 负责（空库一次建好、老库只刷视图）；
            # 这里只同步 HR 管理员投影，别再跑 create_all 去碰 public 的同名视图。
            result = init_database(verbose=False, structural=False)
            logger.info(
                "数据库就绪 | 管理员同步=%s",
                result.get("admin_sync"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "数据库初始化失败（%s: %s）\n"
                "服务会继续启动，但管理员同步**未执行**。",
                type(exc).__name__,
                exc,
            )
        # AI 办公平台（FND-01）：office schema 幂等建表 + 最小种子（失败不挡旧功能）
        try:
            from app.office import init as office_init

            _office_state = office_init.ensure()
            logger.info(
                "办公平台 office schema | ok=%s | applied=%s | seeded=%s | failed=%s",
                _office_state.get("ok"), _office_state.get("applied"),
                _office_state.get("seeded"), _office_state.get("failed"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("办公平台 office schema 初始化失败（不影响旧功能）：%s", exc)
        # N-02：通知域表（office.notification / notification_batch）幂等建表
        try:
            from app.office import notifications as office_notifications

            office_notifications.ensure()
            logger.info("办公平台通知表 | office.notification / notification_batch 已就绪")
        except Exception as exc:  # noqa: BLE001
            logger.warning("办公平台通知表初始化失败（不影响旧功能）：%s", exc)
        # CTX-02：长会话摘要表（office.conversation_summary）幂等建表
        try:
            from app.office import conversation_context as office_conversation

            office_conversation.ensure()
            logger.info("办公平台会话摘要表 | office.conversation_summary 已就绪")
        except Exception as exc:  # noqa: BLE001
            logger.warning("办公平台会话摘要表初始化失败（不影响旧功能）：%s", exc)
        # ACT-01：内置工具幂等 seed + 从 office.tool_def 加载启用工具（失败不挡启动）
        try:
            from app.office import tools as office_tools

            _seed_state = office_tools.seed_builtin_tools()
            _load_state = office_tools.load_published()
            logger.info(
                "办公平台工具登记 | seed_ok=%s inserted=%s policies=%s | load_ok=%s loaded=%s removed=%s",
                _seed_state.get("ok"), _seed_state.get("inserted"),
                _seed_state.get("policies"), _load_state.get("ok"),
                _load_state.get("loaded"), _load_state.get("removed"),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("办公平台工具登记初始化失败（不影响旧功能）：%s", exc)
        # RUN-01：指令路由默认种子（幂等；不覆盖管理员改动）
        try:
            from app.office import intent as office_intent

            _intent_added = office_intent.ensure_default_rules()
            logger.info("办公平台意图路由 | default_rules_added=%s", _intent_added)
        except Exception as exc:  # noqa: BLE001
            logger.warning("办公平台意图路由初始化失败（不影响旧功能）：%s", exc)

    bundle = None
    try:
        from app.providers import get_providers

        bundle = get_providers()
        logger.info(
            "模型层 | embedding=%s | rerank=%s | llm=%s",
            bundle.embedding.model_id,
            bundle.rerank.model_id,
            bundle.llm.model_id,
        )
        if bundle.mode == "mock":
            # ⚠️ 最高频的误配：用户填了内网模型地址，却忘了把
            #    MODEL_CHANNEL 从 mock 改成 local。
            #    此时地址会被正常读入、但完全不会被使用 ——
            #    用户看到的现象是「地址明明填了却不生效」，极易误判为代码 bug。
            #    这里主动检测并给出醒目提示。
            configured: list[str] = []
            if settings.local_embedding_url and "127.0.0.1" not in settings.local_embedding_url:
                configured.append("本地模型服务")

            logger.warning(
                "当前为 mock 档位：检索结果为确定性伪向量，仅用于验证链路连通性。"
                "如需真实效果请设置 MODEL_CHANNEL=local 并配置 LOCAL_* 地址，"
                "或设 online 使用线上 API。"
            )
            if configured:
                logger.warning(
                    "⚠⚠⚠ 已检测到 %s 地址，但 MODEL_CHANNEL 仍是 mock，"
                    "这些配置不会被使用！请把 .env 中的 MODEL_CHANNEL 改为 local 后重启服务。",
                    "、".join(configured),
                )
    except Exception as exc:  # noqa: BLE001
        logger.error("模型层装配失败：%s", exc)

    # 问数智能体预热（语义字典 + 会话摘要补跑，后台线程，异常不影响服务）
    try:
        if not site.ok():
            raise RuntimeError('现场未就绪，跳过预热')
        from app.api.v1.agent import preheat

        preheat()
    except Exception as exc:  # noqa: BLE001
        logger.warning("问数智能体预热启动失败（不影响服务）：%s", exc)

    # 工作流框架（2026-11-23）：触发器只按时间规则跑工作流，规则存库，不看业务。
    # 多 worker 部署时设 SITE_JOBS=0，只让一个进程跑（APScheduler 是进程内调度器）。
    _sch = {"on": False}
    try:
        if not site.ok():
            raise RuntimeError('现场未就绪，跳过触发器')
        if (os.environ.get("SITE_JOBS") or "1").strip() not in ("0", "false", "no"):
            from app.wf import sched as _wftrig

            _reg2 = _wftrig.reload()
            logger.info("工作流触发器 | 注册 %d 条 | 跳过 %d 条",
                        len(_reg2.get("added") or []), len(_reg2.get("skipped") or []))
            _sch["on"] = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("工作流触发器启动失败（不影响服务）：%s", exc)

    # 聊天任务（W78）：逾期在原群问一句，每 10 分钟一次。
    _chat_jobs = {"on": False}
    try:
        if site.ok() and (os.environ.get("SITE_JOBS") or "1").strip() not in (
                "0", "false", "no"):
            from app.chat import jobs as chat_jobs

            chat_jobs.start()
            _chat_jobs["on"] = True
            logger.info("聊天逾期提醒 | 每 10 分钟一次")
    except Exception as exc:  # noqa: BLE001
        logger.warning("聊天逾期提醒启动失败（不影响服务）：%s", exc)

    # 会话记忆清理（T6）：每天 03:10 把 90 天前的会话原文压成摘要再删，摘要长期保留。
    _retention = {"on": False}
    try:
        if site.ok() and (os.environ.get("SITE_JOBS") or "1").strip() not in (
                "0", "false", "no"):
            from app.agent import retention

            _retention = retention.register()
            _retention["on"] = True
            logger.info("会话记忆清理 | 每天 %02d:%02d | dry-run 用 "
                        "app.agent.retention --dry-run",
                        retention.SCHEDULE_HOUR, retention.SCHEDULE_MINUTE)
    except Exception as exc:  # noqa: BLE001
        logger.warning("会话记忆清理注册失败（不影响服务）：%s", exc)

    logger.info("API 文档： http://127.0.0.1:8200/docs")

    yield
    if _sch["on"]:
        try:
            from app.wf import sched as _wftrig

            _wftrig.stop()
        except Exception:  # noqa: BLE001
            pass
    if _chat_jobs["on"]:
        try:
            from app.chat import jobs as chat_jobs

            chat_jobs.stop()
        except Exception:  # noqa: BLE001
            pass
    if _retention["on"]:
        try:
            from app.agent import retention

            retention.stop()
        except Exception:  # noqa: BLE001
            pass
    logger.info("服务已停止")

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "统一知识库与智能问数平台 API（单进程：知识库 + 问数智能体）。\n\n"
        "**认证方式**：`Authorization: Bearer <JWT>`（/auth/login 获取，"
        "账号密码 = 人力资源系统 t_employee）。\n\n"
        "**两大接口域**：\n"
        "- `/api/v1/*`：知识库（文档 / 检索 / 冲突 / 权限 / 审计）\n"
        "- `/api/*`：问数智能体（ask / sessions / history / skill / report / asr）\n\n"
        "**权限说明**：权限过滤由服务端强制注入，调用方无法通过参数绕过。"
    ),
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# ── CORS ─────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id"],
)

# ── 现场门（FR-BOOT-001 / UI-002）─────────────────────────────
# 当前现场连不上或没配置时：**只剩现场配置页**。
# 放行三类：① 现场配置自己的接口；② 前端静态资源与 SPA 兜底（否则连配置页都打不开）；
#          ③ 探活 / 文档（运维看得见服务活着）。
_SITE_OPEN_PREFIX = ("/api/v1/site",)
_SITE_OPEN_EXACT = {"/health", "/docs", "/redoc", "/openapi.json", "/api"}


@app.middleware("http")
async def site_gate(request: Request, call_next):
    from app.core import site

    if site.ok():
        return await call_next(request)

    path = request.url.path
    if path in _SITE_OPEN_EXACT or any(path.startswith(p) for p in _SITE_OPEN_PREFIX):
        return await call_next(request)
    if not path.startswith("/api"):
        return await call_next(request)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": {"code": "SITE_NOT_CONFIGURED",
                            "message": "该现场尚未配置或数据库连接失败，请先完成「现场配置」"}},
        headers={"Cache-Control": "no-store"},
    )


# ── 统一错误格式 ─────────────────────────────────────────────
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """把 HTTPException 的 detail 规范化。

    ⚠️ 对外 API 必须返回明确的错误码，不得只回 500。
    """
    detail = exc.detail
    if isinstance(detail, dict):
        payload = {
            "code": detail.get("code", "ERROR"),
            "message": detail.get("message", ""),
            "detail": detail.get("detail"),
        }
        if "required" in detail:
            payload["required"] = detail["required"]
        # 逐条问题（哪一段、哪个槽位、怎么改）：接口文档承诺了 detail.errors，别在这里丢掉
        if "errors" in detail:
            payload["errors"] = detail["errors"]
        # QA-FIX-03：保留调用方附加的结构化字段（如 WRITE_BLOCKED_BY_RULE 的
        # rule_blocked/rule_findings/basis、权限码 function_code），不要在这里丢掉
        for k, v in detail.items():
            if k not in ("code", "message", "detail", "required", "errors"):
                payload[k] = v
    else:
        payload = {"code": f"HTTP_{exc.status_code}", "message": str(detail), "detail": None}

    return JSONResponse(status_code=exc.status_code, content={"detail": payload})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """参数校验失败也返回统一格式，便于调用方处理。"""
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "detail": {
                "code": "VALIDATION_ERROR",
                "message": "请求参数校验失败",
                "detail": exc.errors()[:10],
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """兜底异常处理。

    ⚠️ 未预期的异常也必须返回统一错误格式，不能让 500 裸奔。
       debug 模式下附上异常类型与消息，便于定位问题。
    """
    logger.exception("未处理异常：%s %s", request.method, request.url.path)
    message = f"{type(exc).__name__}: {exc}" if settings.debug else "服务器内部错误"
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "detail": {
                "code": "INTERNAL_ERROR",
                "message": message,
                "detail": None,
            }
        },
    )


# ── 路由 ─────────────────────────────────────────────────────
# 顺序即优先级：API 路由先注册，静态挂载最后（通配捕获兜底）
app.include_router(api_router, prefix=settings.api_v1_prefix)

# 问数智能体（原 agent/ 服务，2026-10-15 单进程合并）
# 统一挂 /api 前缀：/api/ask、/api/sessions、/api/skill/* 等
# （与知识库的 /api/v1/* 天然不冲突，前端静态页相对路径零改）
from app.api.v1 import agent as agent_api  # noqa: E402

app.include_router(agent_api.router, prefix="/api")

# 办公文档（2026-10-19 加）：问答/任务用的临时文件 /api/files/*
# 与知识库 /api/v1/documents 完全不同：这里是「这次用的文件」，不切片不入库
from app.api.v1 import doc_files as doc_files_api  # noqa: E402
from app.api.v1 import doc_jobs as doc_jobs_api    # noqa: E402

app.include_router(doc_files_api.router, prefix="/api")
app.include_router(doc_jobs_api.router, prefix="/api")

# 干活线智能体（2026-11-17 重建）：一个循环 + 内置工具 + 技能 + 会话
from app.agent import api as agent_api_v2  # noqa: E402

app.include_router(agent_api_v2.router, prefix="/api")

# 工作流框架（2026-11-23，唯一一套）：五段配置 → 编译成 SQL → 回填指定表字段
from app.wf import api as wf_api  # noqa: E402

app.include_router(wf_api.router, prefix="/api")

# 系统账号域（FR-SYS-001）：/api/alerts/*、/api/internal/*，只认 X-Internal-Token
from app.api.v1 import alerts as alerts_api  # noqa: E402
from app.api.v1 import internal as internal_api  # noqa: E402

app.include_router(alerts_api.router, prefix="/api")
app.include_router(internal_api.router, prefix="/api")

# 聊天工作台（2026-12-10）：/api/chat/*，聊天库 schema ad_chat
from app.chat import api as chat_api  # noqa: E402
from app.chat import memory_api as chat_memory_api  # noqa: E402
from app.chat import ws as chat_ws  # noqa: E402

app.include_router(chat_api.router, prefix="/api")
app.include_router(chat_memory_api.router, prefix="/api")
app.include_router(chat_ws.router)

# 业务动作注册表（T13）：/api/actions/*，白名单 + 统一执行器
from app.actions import api as actions_api  # noqa: E402
from app.actions import audit_api as actions_audit_api  # noqa: E402

app.include_router(actions_api.router, prefix="/api")
# T18 审计与对账视图：/api/actions/audit、/unreconciled、/alerts
app.include_router(actions_audit_api.router, prefix="/api")

# AI 办公平台（FND-01）：/api/office/*（聚合入口建好一次；后续票只填子路由）
from app.office import api as office_api  # noqa: E402
from app.office import admin_api as office_admin_api  # noqa: E402

app.include_router(office_api.router, prefix="/api")
app.include_router(office_admin_api.router, prefix="/api")

# MCP-02：平台侧 MCP Host 管理接口（/api/office/admin/mcp/*）
from app.mcp_host import api as mcp_host_api  # noqa: E402
app.include_router(mcp_host_api.router, prefix="/api")

# AGENT-01：首页 AI 助手（/api/office/assistant/*，随州 MCP 只读工具循环）
from app.assistant import api as assistant_api  # noqa: E402
app.include_router(assistant_api.router, prefix="/api")


@app.get("/api", tags=["系统"], summary="服务信息")
def root():
    return {
        "app": settings.app_name,
        "version": "1.0.0",
        "docs": "/docs",
        "kb_api_prefix": settings.api_v1_prefix,
        "agent_api_prefix": "/api",
        "model_channel": settings.model_channel,
    }


@app.get("/health", tags=["系统"], summary="统一健康检查（知识库 + 问数智能体）")
def unified_health():
    """一个系统一个 health：知识库库表连通 + 问数智能体各组件就绪情况。"""
    from app.core.database import check_connection, check_mysql_connection

    pg_ok, pg_detail = check_connection()
    my_ok, my_detail = check_mysql_connection()
    agent_h = agent_api.health()
    try:
        from app.wf import sched as _wftrig
        wf_h = _wftrig.status()
    except Exception as exc:  # noqa: BLE001
        wf_h = {"ok": False, "error": str(exc)[:200]}
    try:
        from app.office import init as office_init
        office_h = office_init.health()
    except Exception as exc:  # noqa: BLE001
        office_h = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return {
        "status": "ok",
        "app": settings.app_name,
        "database": {"ok": pg_ok, "detail": pg_detail},
        "employee_source": {"ok": my_ok, "detail": my_detail},
        "agent": agent_h,
        "workflow": wf_h,
        "office": office_h,
    }


# ── 智能问答页（/agent/）─────────────────────────────────────
# 原 agent 的三个静态页（问答 / 语音 / 技能台），页面内相对路径 /api/* 照旧命中
from pathlib import Path as _Path  # noqa: E402

from fastapi.responses import FileResponse as _FileResponse  # noqa: E402
from fastapi.responses import HTMLResponse as _HTMLResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles as _StaticFiles  # noqa: E402

_AGENT_STATIC = _Path(__file__).resolve().parent / "secretary" / "static"


# ── 语音输入已下线（2026-10-20，用户要求）──────────────────────
# 原来这里挂 /agent/asr → static/asr.html（浏览器录音 → /api/asr 转写 → 纠错）。
# 下线的是**页面入口**，现在访问 /agent/asr 会 404；sga 侧的麦克风按钮点进来
# 打不开——这正是预期效果。
# `static/asr.html` 和 `/api/asr` 接口**都保留未删**：将来要恢复，
# 把下面这段放回来即可，不需要再写代码。
#
# @app.get("/agent/asr", tags=["问数智能体"], include_in_schema=False)
# def agent_asr_page():
#     """语音页（原 /asr）。"""
#     return _FileResponse(_AGENT_STATIC / "asr.html")


# 问答页不缓存：改完前端刷新就能看到，不会被浏览器旧文件顶掉
# （Fred 截图里看到的还是旧版界面，就是因为 index.html 被缓存了）
@app.get("/agent/", include_in_schema=False)
@app.get("/agent/index.html", include_in_schema=False)
def agent_page():
    return _FileResponse(_AGENT_STATIC / "index.html",
                         headers={"Cache-Control": "no-store, must-revalidate"})


if _AGENT_STATIC.is_dir():
    app.mount("/agent", _StaticFiles(directory=str(_AGENT_STATIC), html=True), name="agent-static")
else:
    logger.warning("智能问答静态页目录不存在：%s", _AGENT_STATIC)

# ── 前端 SPA（生产模式：后端直接托管构建产物，访问 8200 即是完整系统）──────
# 不用 mount("/")（会拦截一切），改用 catch-all 返回 index.html，
# 让 React Router 接管 /login、/kb、/overview 等前端路由。
# 路径：server/app/main.py → parents[2] = 项目根 → web/dist
_SPA_DIST = _Path(__file__).resolve().parents[2] / "web" / "dist"
_SPA_INDEX = _SPA_DIST / "index.html"
if not _SPA_INDEX.is_file():
    logger.warning("前端 dist 未构建（%s），SPA 兜底不可用；开发模式请用 web 的 vite dev", _SPA_DIST)

# 深链接（/admin/users、/me/kb）下的资源路径重写缓存：depth → (mtime, 改好的 index.html)
_SPA_HTML: dict[int, tuple[float, str]] = {}


def _spa_html(depth: int) -> str:
    """按 URL 层级把 index.html 里的 `./assets/` 补成 `../`，否则深链接白屏。

    根因（2026-12-03）：构建用相对 base（包内不写死前缀），浏览器却按**当前页面**
    解析 `./assets/x.js`。访问 /admin/users 时基准是 /admin/ → 请求 /admin/assets/x.js
    → 落到 SPA 兜底拿回 text/html → 模块脚本 MIME 不符 → #root 空 → 白屏。
    前缀部署照样成立：/sandbox/admin/users 由 nginx 剥掉 /sandbox 后，后端看到的
    仍是 /admin/users，补出的 ../../assets 由浏览器解析回 /sandbox/assets/。
    """
    mtime = _SPA_INDEX.stat().st_mtime
    hit = _SPA_HTML.get(depth)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    raw = _SPA_INDEX.read_text(encoding="utf-8")
    out = raw
    if depth > 0:
        pref = "../" * depth
        out = raw.replace('"./assets/', '"' + pref + "assets/") \
                 .replace("'./assets/", "'" + pref + "assets/")
    _SPA_HTML[depth] = (mtime, out)
    return out


@app.get("/{full_path:path}", include_in_schema=False)
def spa_fallback(full_path: str):
    """SPA 兜底：未匹配的 GET 路径回 index.html（交给前端路由解析）。

    ⚠️ 必须先放行 dist 里**真实存在**的静态文件（JS/CSS/图片/字体）。
    否则浏览器请求 /assets/index-xxx.js 会拿到 index.html，
    content-type 是 text/html，浏览器按 JS 解析直接抛语法错误 → **白屏**。
    这个坑的表现很有迷惑性：页面 200、JS 也 200、控制台无输出、#root 空的。
    """
    if full_path:
        # 阻断路径穿越：只接受规范化后仍位于 dist 内的文件
        try:
            target = (_SPA_DIST / full_path).resolve()
            if target.is_file() and target.is_relative_to(_SPA_DIST.resolve()):
                # assets/ 下的文件名带内容 hash（index-XXXX.js），内容变了名字才变，
                # 因此可以放心长缓存；其余静态文件走默认。
                if full_path.startswith("assets/"):
                    return _FileResponse(
                        target, headers={"Cache-Control": "public, max-age=31536000, immutable"}
                    )
                return _FileResponse(target)
        except (OSError, ValueError):
            pass  # 非法路径（含 .. / 编码异常）→ 当作前端路由处理

    # 尾斜杠会改变相对路径的基准（./assets/x.js → /prompts/assets/x.js → 白屏），
    # 统一 301 到不带斜杠的同一路径。
    if full_path.endswith("/") and full_path.strip("/"):
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/" + full_path.rstrip("/"), status_code=301)

    # /api/* 没有匹配到任何接口 → 必须回 404 JSON，不能落到前端 index.html：
    # 否则「接口删了」这件事在页面上表现为 200 + 一坨 HTML，排查时完全看不出来。
    if full_path.startswith("api/"):
        return JSONResponse(
            {"error": "接口不存在", "path": "/" + full_path},
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )

    if _SPA_INDEX.is_file():
        # index.html **绝不能缓存**：它决定加载哪个 hash 的 JS。
        # 若被浏览器缓存，前端重新构建后用户仍会拿到旧 JS → 表现为「改了看不到」
        # 甚至旧 JS + 新接口不匹配而白屏。
        depth = len([s for s in full_path.split("/") if s])
        return _HTMLResponse(_spa_html(depth),
                             headers={"Cache-Control": "no-cache, must-revalidate"})
    return JSONResponse(
        {"detail": {"code": "NOT_FOUND", "message": "页面不存在（前端 dist 未构建）"}},
        status_code=404,
    )
