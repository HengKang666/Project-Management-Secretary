"""数据库初始化：建扩展、建表、增量迁移、写入种子数据。

⚠️ 必须按顺序做四件事（顺序不能乱）：
1. `ensure_extensions()` —— 启用 pgvector（否则下面 vector 类型的表建不出来）
2. `create_tables()`    —— 建表（含 HNSW 向量索引与 GIN 标签索引）
3. `ensure_extra_columns()` —— 对**已存在**的表做幂等增量 DDL（`create_all` 补不了列）
4. `seed_admin()`       —— 同步统一用户表里的管理员到投影表

全部幂等，可重复执行。
"""

from __future__ import annotations

import logging

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core import database
from app.core.database import Base, SessionLocal
from app.core.security import hash_password
from app.models import AppUser

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════
#  增量迁移（幂等）
# ══════════════════════════════════════════════════════════════

# ⚠️ 重要认知：`Base.metadata.create_all()` 只在**表不存在**时建表，
#    对已存在的表**不会**补加新列或新索引。
#    因此每个后续阶段新增的字段都必须在这里显式登记一条幂等 DDL，
#    否则老库升级后会直接报 "column ... does not exist"。
EXTRA_DDL: list[tuple[str, str]] = [
    # ── 知识库「参与智能问答」标记（2026-10-15）────────────────
    # 用「库上打标记」代替「配置里写 id 列表」：自增 id 会因删库/建库漂移
    # （删了不复用、新建拿更大值），写死的配置会悬空或失效。
    (
        "knowledge_base.qa_enabled 列（是否参与智能问答默认检索范围）",
        "ALTER TABLE knowledge_base ADD COLUMN IF NOT EXISTS qa_enabled boolean NOT NULL DEFAULT false",
    ),
    # ── P0-B：关键词检索路 ──────────────────────────────────
    (
        "document_chunk.search_text 列（关键词检索）",
        "ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS search_text tsvector",
    ),
    (
        "document_chunk.search_text 的 GIN 索引",
        "CREATE INDEX IF NOT EXISTS idx_chunk_fts ON document_chunk USING gin (search_text)",
    ),
    # ── 版本链下架可回滚 ────────────────────────────────────
    # ⚠️ 为什么要这两个字段：下架旧版原先是「单向」操作
    #    （is_active=False + 旧 chunk is_retrievable=False），系统答不出
    #    「谁取代了我」。一旦取代者被删除，旧版就永久不可检索且无恢复入口。
    (
        "document.superseded_by 列（谁取代了我，用于删除时回滚复活）",
        "ALTER TABLE document ADD COLUMN IF NOT EXISTS superseded_by bigint",
    ),
    (
        "document.retired_reason 列（下架原因：版本升级 / 冲突覆盖）",
        "ALTER TABLE document ADD COLUMN IF NOT EXISTS retired_reason varchar(32)",
    ),
    (
        "document.superseded_by 的索引（删除时按继任者反查）",
        "CREATE INDEX IF NOT EXISTS idx_doc_superseded_by ON document (superseded_by)",
    ),
    # ── 文档类型：规则 / 资料（2026-10-30）──────────────────
    # ⚠️ 为什么加：规则和资料混在同一个库里，没有类型就没法区别对待 ——
    #    规则要每轮注入（`get_rule`），资料要走检索（`kb_search`）。
    #    判定在入库时按文件名做，存量数据一律按 doc 兼容。
    (
        "document.doc_type 列（rule=规则/口径，doc=资料）",
        "ALTER TABLE document ADD COLUMN IF NOT EXISTS doc_type varchar(16) "
        "NOT NULL DEFAULT 'doc'",
    ),
    (
        "document.doc_type 的索引（按类型取规则文档）",
        "CREATE INDEX IF NOT EXISTS idx_doc_type ON document (doc_type)",
    ),
    # ── doc_type 两条通道已废（2026-11-01）───────────────────
    # 规则离开知识库，进 prompt_material 表；知识库只放资料。
    # 原来这三条「按文件名回填 rule / 反向纠正 / 导入标记」必须删掉 ——
    # 它们会在**每次容器启动**时把文件名带「规则」的文档又改回 rule，
    # 把部署时执行的 `UPDATE document SET doc_type='doc'` 覆盖掉（线上实测：改完重启又回来 9 条）。
    # 规则的身份现在只由「提示词」页面授予。
    # ── 冲突隔离细化到切片 ──────────────────────────────────    # ⚠️ 为什么加：冲突挂起原先落在**文档级**（doc.has_conflict 一票否决整篇），
    #    一个切片冲突就让整份文档从检索里消失。改为标记冲突切片后，
    #    需要区分「被新版取代」与「被冲突隔离」两种下架原因，否则复活时会误判。
    (
        "document_chunk.retired_reason 列（切片下架原因：version / conflict / overwrite）",
        "ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS retired_reason varchar(16)",
    ),
    (
        "document_chunk.superseded_by 列（切片级取代关系，删除新文档时精确恢复）",
        "ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS superseded_by bigint",
    ),
    (
        "document_chunk.superseded_by 的索引（删除文档时反查被它取代的切片）",
        "CREATE INDEX IF NOT EXISTS idx_chunk_superseded_by ON document_chunk (superseded_by)",
    ),
    # ── parent-child 检索上下文 ────────────────────────────────
    # ⚠️ 父块文本仅作返回上下文，不参与向量索引，故只需加列，无需索引。
    (
        "document_chunk.parent_content 列（父块上下文，parent-child 检索）",
        "ALTER TABLE document_chunk ADD COLUMN IF NOT EXISTS parent_content text",
    ),
    # ── 提示词材料（2026-11-01）────────────────────────────────
    # 规则从知识库搬出来单独存：知识库只放资料，规则进这两张表。
    # slot 四种：fetch 查数口径 / judge 判定标准 / answer 作答规则 / check 自检清单。
    # 基础提示词（红线/优先级/身份/模式做法）仍是代码常量，不进表。
    # ★ 2026-11-03（Fred）：主分支空壳化只清**内容**，机制留着 ——
    #   四份材料（fetch/judge/answer/check）表结构保留、页面可编辑，内容由 Fred 自己填；
    #   `complete_rule`（补全表）恢复：第 4 步要拿原问题和补后问题来查它（只查不改）。
    (
        "complete_rule 表（补全表：匹配 → 补成什么）",
        "CREATE TABLE IF NOT EXISTS complete_rule ("
        "id bigserial PRIMARY KEY, "
        "kind varchar(16) NOT NULL DEFAULT 'norm', "
        "match_text varchar(200) NOT NULL, "
        "fill_text varchar(300) NOT NULL, "
        "priority int NOT NULL DEFAULT 0, "
        "enabled boolean NOT NULL DEFAULT true, "
        "updated_at timestamptz NOT NULL DEFAULT now())",
    ),
    (
        "prompt_material 表（四份提示词材料）",
        "CREATE TABLE IF NOT EXISTS prompt_material ("
        "id bigserial PRIMARY KEY, "
        "slot varchar(16) NOT NULL, "
        "section varchar(160) NOT NULL, "
        "body text NOT NULL, "
        "sort_no int NOT NULL DEFAULT 0, "
        "enabled boolean NOT NULL DEFAULT true, "
        "version_no int NOT NULL DEFAULT 1, "
        "updated_by varchar(64) NOT NULL DEFAULT '', "
        "updated_at timestamptz NOT NULL DEFAULT now())",
    ),
    (
        "prompt_material 的 slot 索引",
        "CREATE INDEX IF NOT EXISTS idx_material_slot "
        "ON prompt_material (slot, enabled, sort_no)",
    ),
    (
        "prompt_material.pinned 列（必带 / 按需）",
        "ALTER TABLE prompt_material ADD COLUMN IF NOT EXISTS pinned boolean NOT NULL DEFAULT true",
    ),
    (
        "prompt_text 表（身份 / 汇报口吻 / 模式做法 / 词表 的页面覆盖）",
        "CREATE TABLE IF NOT EXISTS prompt_text ("
        "k varchar(64) PRIMARY KEY, "
        "body text NOT NULL, "
        "version_no int NOT NULL DEFAULT 1, "
        "updated_by varchar(64) NOT NULL DEFAULT '', "
        "updated_at timestamptz NOT NULL DEFAULT now())",
    ),
    (
        "data_meta_override 表（数据表中文名/说明的页面覆盖；业务库只读，这里记差异）",
        "CREATE TABLE IF NOT EXISTS data_meta_override ("
        "id bigserial PRIMARY KEY, "
        "kind varchar(8) NOT NULL, "
        "table_name varchar(64) NOT NULL, "
        "column_name varchar(64) NOT NULL DEFAULT '', "
        "field varchar(16) NOT NULL, "
        "value text NOT NULL, "
        "updated_by varchar(64) NOT NULL DEFAULT '', "
        "updated_at timestamptz NOT NULL DEFAULT now(), "
        "UNIQUE (kind, table_name, column_name, field))",
    ),
]


def ensure_extensions() -> list[str]:
    """启用必需扩展 —— **必须在建表之前**，否则 `vector` 类型的列建不出来。

    ⚠️ 只启用 `vector`：pgvector 官方镜像**不含 pg_bigm**，项目有意避开它
    （中文检索方案见 `app/core/text.py`，用的是内置 tsvector + 自己分词），
    所以这里不去尝试启用 pg_bigm，免得每次启动都刷一条无意义的警告。

    幂等：`CREATE EXTENSION IF NOT EXISTS` 重复执行无副作用。
    """
    with database.engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    return ["vector"]


def create_tables() -> None:
    """建表（含 HNSW 向量索引与 GIN 标签索引）。

    ⚠️ `create_all` 只在**表不存在**时创建，**不会**给已有表补列/补索引。
    因此后续阶段新增的字段必须登记到 `EXTRA_DDL`（见文件头注释），
    由 `ensure_extra_columns()` 负责增量迁移 —— 两者缺一不可。
    """
    Base.metadata.create_all(bind=database.engine)


def ensure_extra_columns() -> list[str]:
    """补齐后续阶段新增的列与索引。幂等，可反复执行。"""
    applied: list[str] = []
    with database.engine.connect() as conn:
        for label, sql in EXTRA_DDL:
            try:
                conn.execute(text(sql))
                conn.commit()
                applied.append(label)
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                logger.warning("补齐「%s」失败：%s", label, exc)
    return applied


def seed_admin(db: Session) -> dict:
    """从统一用户表 t_employee 同步管理员投影（幂等）。

    2026-10-14 起不再本地创建管理员：管理员权威在 HR 系统
    （dlj_data.t_employee，administrator_flag=1）。启动时把在任管理员
    同步成 PG 投影行，首个登录前的管理操作即可用。

    MySQL 不可达时不阻塞启动（记警告），等登录时再自动同步。
    """
    try:
        from app.core.database import MySQLBusinessSession
        from app.services import employee
        from sqlalchemy import text

        mysql_db = MySQLBusinessSession()
        try:
            rows = mysql_db.execute(
                text(
                    "SELECT employee_id, employee_uid, login_name, actual_name, email, phone, "
                    "administrator_flag, disabled_flag, deleted_flag "
                    "FROM t_employee WHERE administrator_flag = 1 AND deleted_flag = 0"
                )
            ).mappings().all()
        finally:
            mysql_db.close()

        synced = 0
        for row in rows:
            emp = employee.EmployeeInfo(
                employee_id=int(row["employee_id"]),
                employee_uid=row["employee_uid"],
                login_name=row["login_name"],
                actual_name=row["actual_name"],
                email=row["email"],
                phone=row["phone"],
                administrator_flag=True,
                disabled=bool(row["disabled_flag"]),
                deleted=False,
            )
            employee.sync_projection(db, emp)
            synced += 1
        return {"synced": synced, "source": "t_employee"}
    except Exception as exc:  # noqa: BLE001 - MySQL 不可达不阻塞启动
        logger.warning("t_employee 管理员同步跳过（MySQL 暂不可达，登录时会自动同步）：%s", exc)
        return {"synced": 0, "source": "t_employee", "skipped": str(exc)}


def seed_local_admin(db: Session) -> dict:
    """骨架用：给 admin 写一条本地口令（只有 LOCAL_LOGIN_ENABLED 打开时才种）。

    别的项目接进来时没有我们的 HR 库，登录只能靠本地口令 —— 这条就是那个入口。
    幂等：每次启动按 LOCAL_ADMIN_PASSWORD 重算哈希。
    """
    if not settings.local_login_enabled or not settings.local_admin_password:
        return {"seeded": False}
    from app.core.security import hash_password

    row = db.execute(select(AppUser).where(AppUser.username == "admin")).scalar_one_or_none()
    if row is None:
        row = AppUser(username="admin", display_name="管理员", role="admin", status="active")
        db.add(row)
    row.password_hash = hash_password(settings.local_admin_password)
    db.commit()
    return {"seeded": True, "username": "admin"}


def init_database(verbose: bool = True, structural: bool = True) -> dict:
    """完整初始化流程。幂等，可重复调用。

    structural=False：只做「同步管理员」，不建表不迁列。
    切现场后由 core/site.py 负责建库结构（空库一次建好、老库只刷视图），
    这里再跑一遍 create_all 会对 public 的同名视图下手（报错或误建），所以由调用方决定。
    """
    result: dict = {}

    if structural:
        result["extensions"] = ensure_extensions()
        create_tables()
        result["tables"] = "created"
        result["migrations"] = ensure_extra_columns()

    # AI 办公平台（FND-01）：office schema 幂等建表 + 最小种子。
    # 独立 schema，不依赖 structural 开关（structural=False 的启动路径也要保证就绪），失败不挡旧功能。
    try:
        from app.office import init as office_init

        result["office"] = office_init.ensure()
    except Exception as exc:  # noqa: BLE001
        logger.warning("office schema 初始化失败：%s", exc)
        result["office"] = {"ok": False, "error": str(exc)[:200]}

    db = SessionLocal()
    try:
        result["admin_sync"] = seed_admin(db)
        result["local_admin"] = seed_local_admin(db)
    finally:
        db.close()

    if verbose:
        logger.info("数据库初始化完成：%s", result)
    return result


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    print(init_database())
