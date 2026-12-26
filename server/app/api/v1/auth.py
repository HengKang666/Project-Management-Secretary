"""认证接口：登录、当前身份。

2026-10-14 统一用户表改造：登录认证走 MySQL `dlj_data.t_employee`
（argon2id 密码，HR 系统维护），通过后同步进 PG app_user 投影表并挂角色。
本系统不存员工密码，也不提供改密码（见 change-password）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db, get_mysql_db
from app.core.deps import CurrentActor, get_current_actor
from app.core.security import create_access_token
from app.models import AppUser
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    MeResponse,
    SsoLoginRequest,
    UserBrief,
)
from app.schemas.common import OkResponse
from app.services import audit, employee, suizhou_auth

router = APIRouter(prefix="/auth", tags=["认证"])


@router.post("/login", response_model=LoginResponse, summary="登录（随州判密码，本系统签票）")
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    mysql_db: Session = Depends(get_mysql_db),
):
    """登录（2026-12-10 起改为**服务端转调随州**）。

    为什么不在本地校验密码：员工密码的权威在随州（Spring + sa-token），本地再算一套
    「工号拼密码」的 argon2 必然跟丢；本系统也不需要知道密码。流程：
        随州 POST /api/login/withoutCaptcha → 拿到 loginName
        → 查 t_employee 同步 app_user 投影（HR 不可达时用投影兜底）
        → 签本平台 JWT
    本地账号模式（骨架/离线现场）只在显式打开 `LOCAL_LOGIN_ENABLED` 时保留，
    且只认 `app_user.password_hash`；两者都没有配置时返回 503，不悄悄退回本地校验。
    """
    from app.core.security import verify_password

    login_name = (payload.username or "").strip()
    via = "suizhou"

    if (settings.suizhou_base_url or "").strip():
        try:
            info = suizhou_auth.login(login_name, payload.password)
        except suizhou_auth.SuizhouAuthError as exc:
            audit.log_action(
                db, actor=None, action=audit.AuditAction.LOGIN_FAILED,
                resource_type="user", detail={"username": login_name, "via": via,
                                              "reason": exc.code},
                result="failed", request=request, commit=True,
            )
            raise HTTPException(status_code=exc.status,
                                detail={"code": exc.code, "message": exc.message}) from exc
        login_name = info["login_name"]
        # W100：把随州 sa-token 按用户存下来，聊天附件上传要用它（否则上传永远 30007）
        if (info.get("token") or "").strip():
            try:
                from app.chat import suizhou_token

                suizhou_token.save(login_name, info["token"])
            except Exception:  # noqa: BLE001 - 存登录态失败不影响登录本身
                pass
    elif settings.local_login_enabled:
        via = "local"
        user_local = db.execute(
            select(AppUser).where(AppUser.username == login_name)).scalar_one_or_none()
        if user_local is None or not (user_local.password_hash or "").strip() \
                or not verify_password(payload.password, user_local.password_hash):
            audit.log_action(
                db, actor=None, action=audit.AuditAction.LOGIN_FAILED,
                resource_type="user", detail={"username": login_name, "via": via},
                result="failed", request=request, commit=True,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "BAD_CREDENTIALS", "message": "用户名或密码错误"},
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "AUTH_NOT_CONFIGURED",
                    "message": "未配置登录来源：请填 SUIZHOU_BASE_URL，或显式打开 LOCAL_LOGIN_ENABLED"},
        )

    if via == "local":
        user = user_local
    else:
        # ① 随州已认过人，这里只补投影与角色。
        emp = None
        try:
            emp = employee.fetch_employee(mysql_db, login_name)
        except Exception:  # noqa: BLE001 - 业务库不可达不该 500；随州已经认过密码
            emp = None
        if emp is not None and not emp.disabled:
            user = employee.sync_projection(db, emp)
        else:
            # 没有 HR 行（骨架/离线现场）：建投影行。**不给 admin** —— 管理员只认 HR 标记。
            user = employee.project_login(db, login_name)

    if (user.status or "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_DISABLED", "message": "账号已停用"},
        )

    # 角色与权限码：按 app_user.role 取常量矩阵（2026-10-15 RBAC 收敛，去 4 张表）
    from app.core.rbac_config import permissions_for

    token = create_access_token(user.id, extra={"username": user.username})

    audit.log_action(
        db,
        actor=CurrentActor(type="user", user_id=user.id, username=user.username),
        action=audit.AuditAction.LOGIN,
        resource_type="user",
        resource_id=user.id,
        detail={"via": via},
        request=request,
        commit=True,
    )

    return LoginResponse(
        access_token=token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserBrief.model_validate(user),
        roles=[user.role],
        permissions=sorted(permissions_for(user.role)),
    )


@router.post(
    "/sso/login",
    response_model=LoginResponse,
    summary="第三方免密换 token（sga 前端直连用）",
)
def sso_login(
    payload: SsoLoginRequest,
    request: Request,
    x_sso_key: str | None = Header(default=None, alias="X-SSO-Key"),
    db: Session = Depends(get_db),
    mysql_db: Session = Depends(get_mysql_db),
):
    """凭 HR 登录名直接换本平台 JWT（**不校验密码**）。

    2026-10-19 按业务要求新增：sga 前端直连本平台使用。
    员工必须在 `t_employee` 存在且在职；角色/权限仍以 `app_user` 为准。

    ⚠️ 安全说明：这等价于「知道用户名就能拿到该用户身份」。
       - 默认只在服务端内网可用（8200 仅监听 127.0.0.1，公网只能经 nginx）
       - 对外暴露前请在 `.env` 设 `SSO_LOGIN_ENABLED=false`，或配置 `SSO_LOGIN_KEY`
         要求调用方带 `X-SSO-Key` 头。
    """
    if not settings.sso_login_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "SSO_DISABLED", "message": "该登录方式未启用"},
        )
    # 系统账号（X-Internal-Token）也能调这个入口：sga 后端没有浏览器、拿不到 X-SSO-Key。
    from app.core import system_auth

    via_system = bool(system_auth.token()) and system_auth.check(
        request.headers.get("X-Internal-Token"))
    if settings.sso_login_key and (x_sso_key or "") != settings.sso_login_key \
            and not via_system:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "BAD_SSO_KEY", "message": "X-SSO-Key 不正确"},
        )

    login_name = (payload.username or "").strip()
    emp = None
    try:
        emp = employee.fetch_employee(mysql_db, login_name)
    except Exception:  # noqa: BLE001 - 骨架现场没有业务库，不该 500
        emp = None
    if emp is None:
        # 骨架/新现场没有 HR 库：账号就在当前库的 base 片，直接认它（FR-LOGIN-001）
        row = db.execute(select(AppUser).where(AppUser.username == login_name)).scalar_one_or_none()
        if row is None or row.status != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "USER_NOT_FOUND", "message": "账号不存在或已停用"},
            )
        user = row
    else:
        user = employee.sync_projection(db, emp)

    from app.core.rbac_config import permissions_for

    token = create_access_token(user.id, extra={"username": user.username})

    audit.log_action(
        db,
        actor=CurrentActor(type="user", user_id=user.id, username=user.username),
        action=audit.AuditAction.LOGIN,
        resource_type="user",
        resource_id=user.id,
        detail={"via": "sso"},
        request=request,
        commit=True,
    )

    return LoginResponse(
        access_token=token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserBrief.model_validate(user),
        roles=[user.role],
        permissions=sorted(permissions_for(user.role)),
    )


@router.get("/me", response_model=MeResponse, summary="当前身份与权限")
def me(actor: CurrentActor = Depends(get_current_actor), db: Session = Depends(get_db)):
    role_names = list(actor.role_codes)

    return MeResponse(
        id=actor.user_id or 0,
        username=actor.username or "unknown",
        display_name=actor.display_name,
        actor_type=actor.type,
        roles=role_names,
        permissions=sorted(actor.permissions),
        # 兼容保留：应用身份已移除，恒为 None
        app_id=None,
    )


@router.post("/change-password", response_model=OkResponse, summary="修改密码（已停用）")
def change_password(
    payload: ChangePasswordRequest,
    actor: CurrentActor = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    """统一用户表后本系统不再改密码。

    密码权威在 HR 系统（dlj_data.t_employee，argon2id，只读），
    本系统改不了也不该改 —— 改了会造成两边不一致。
    """
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": "PASSWORD_MANAGED_BY_HR",
            "message": "密码由人力资源系统统一管理，请通过 HR 系统修改",
        },
    )
