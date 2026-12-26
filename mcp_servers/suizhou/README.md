# 随州供电业务系统 MCP 服务（示例）

把随州后台 REST、只读业务库（数据包）与随州文档包成标准 MCP 服务（Streamable HTTP）。
本目录独立于 `server/`、`web/`；平台只通过 MCP 访问随州，不直连业务库。

## 启动

```powershell
cd D:\秘书智能体\mcp_servers\suizhou
py -X utf8 server.py
```

- 默认监听：`http://127.0.0.1:8310/mcp`（Streamable HTTP；路径用 SDK 默认 `/mcp`）。
- 端口/地址覆盖：`MCP_SUIZHOU_PORT`（默认 `8310`）、`MCP_SUIZHOU_HOST`（默认 `127.0.0.1`）。
- 随州接口地址：默认取 `package.yaml` 的 `connections.api.base_url`（`http://127.0.0.1:11999`），
  可用环境变量 `SUIZHOU_BASE_URL` 覆盖。
- 依赖：

```powershell
py -m pip install -r requirements.txt
```

（本机当前已验证版本：mcp 2.3.0、PyYAML、httpx、PyMySQL、psycopg 3、cryptography、pydantic 2。）

## 工具（首批 4 个）

| 工具 | 动作 | 读/写 | 参数 |
|---|---|---|---|
| `workorder_get` | `POST /api/power/workOrder/get?id=...` | 只读 | `id: int`（必填） |
| `workorder_update_status` | `POST /api/power/workOrder/updateStatus?id=...&workStatus=...` | 写 | `id: int`、`workStatus: int`（必填） |
| `budget_execution_dashboard` | `GET /api/power/budgetExecution/dashboard` | 只读 | `year?`、`countyCompanyId?`、`powerStationId?`（int） |
| `query_metric` | 数据包口径只读查 MySQL `dlj_data`/`ai_data` | 只读 | `metric: str`（必填）、`period?`（`YYYY`/`YYYY-MM`）、`dims?`（`str[]`） |

- 写工具注解：`readOnlyHint=false, destructiveHint=true, idempotentHint=false`；
  读工具 `readOnlyHint=true`。注解只作提示，平台对非只读工具一律走本人确认闸门。
- **4 个工具都要求当前用户有效的随州登录态**：平台调用必须带 `Authorization: Bearer <当前用户的随州 token>`；
  无 token、随州登录失效或 `loginInfo` 查不到用户时，统一明确返回「需要随州登录」，**不返回任何数据**（不再匿名返回全量）。
- `workorder_update_status` 只接受 `workStatus` ∈ {0,1,2,3,4,5,6,7,9,10}（业务枚举；没有“已处理”，6=施工中；7 会生成验收任务）。
  写工具**必须**由当前用户 token 调用，本服务不保存、不使用任何管理员 token 代操作；
  调写接口前会先只读读取工单并按当前用户范围校验对象，不在范围内或无法确认时拒绝，不调用 updateStatus。
- `budget_execution_dashboard` 用本人 token 调随州接口；数据范围由随州接口按当前登录账号强制过滤
  （管理员全量；县公司/供电所按本人范围），传入本人范围外的 `countyCompanyId`/`powerStationId` 会被随州拒绝。

### 数据范围（MCP-04）

- 身份与范围来自 `GET /api/login/getLoginInfo`（每次工具调用前校验）：
  - `administratorFlag=true` → 管理员，可全量；
  - 非管理员：优先 `powerCompanyId`（供电所），其次 `powerSupplyCompanyId`（县公司/供电公司）。
- `workorder_get`：管理员可读任意工单；非管理员校验工单 `powerCompanyId`：
  供电所范围要求 `powerCompanyId = 本人 powerCompanyId`；县公司范围要求该供电所在 `dlj_data.t_power_company.parent_id = 本人 powerSupplyCompanyId`。
  不在范围、工单缺所属供电所、无法确认组织关系、本人没有组织信息 → 中文拒绝，**不返回工单内容、不回落到全量**。
- `workorder_update_status`：同 `workorder_get` 的范围校验作为写前检查；不在范围/无组织信息直接拒绝，不调用写接口。
- `query_metric`：管理员全量；非管理员按指标表的 `org_fields` 加 `=` 过滤（供电所优先，其次县公司）；
  指标表缺少对应组织字段（例如县公司用户查只有供电所字段的工单表）、本人无组织信息 → 明确拒绝，**不回落全量**；
  返回的 `data_scope` 如实带 mode/user/id/filter 说明。
- `budget_execution_dashboard`：本人 token 转发；随州侧 `BigScreenScope` 按账号范围过滤，范围外机构参数被拒绝（本服务不再额外放宽）。
- 无 token / `loginInfo` 失效或出错：4 个工具都只返回「需要随州登录」错误，无任何业务数据。

### `query_metric`

- 只接受 `package.yaml` 里定义好的 4 个指标：`wo_count`、`wo_budget_total`、`budget_amount_total`、`ai_wo_count`；
  只接受指标定义内的 `dimensions`；**不接受任意 SQL**。公式只支持数据包里出现的 `count/sum/avg/min/max(字段)` 形式。
- 查询在 MySQL **只读事务**（`START TRANSACTION READ ONLY`）内执行，SQL 由数据包口径拼装、参数化绑定。
- `period`：不传则不限时间；`YYYY` 或 `YYYY-MM`；`year` 年度口径的指标只支持 `YYYY`。
- 返回包含：`system`（`{code,name}`）、`metric`、`metric_name`、`period`、`unit`、`data_cutoff`（本次查询时间，ISO）、
  `data_latest`（源表时间字段最大值）、`data_time_field`、`data_scope`、`rows`/`row_count`，无分组时另有 `value`。
- `data_scope`：
  - 必须携带有效随州登录态；无 token / `loginInfo` 失效或出错 → 返回「需要随州登录」，不返回数据。
  - 管理员（`administratorFlag=true`）→ `mode=all`，全部数据。
  - 有 `powerCompanyId` → `mode=station`，按供电所字段过滤
    （工单表 `power_company_id`、预算/AI 表 `power_station_id`）。
  - 只有 `powerSupplyCompanyId` → `mode=county`，按县字段过滤
    （`county_company_id`；只有预算/AI 表有该字段，工单表没有 → 直接拒绝，不返回不受限数据）。
  - 既非管理员也没有组织信息 → 直接拒绝；任何情况都不再回落到全量。
- 首批指标的已知 2026 值（只读直查已核对）：`wo_count=1225`、`wo_budget_total=38576592.35`、
  `budget_amount_total=27500000.00`、`ai_wo_count=1150`。

## 资源

- `suizhou://package`：数据包摘要（连接脱敏、数据集、口径、接口、文档、工具、数据范围说明；不含任何凭证明文）。
- `suizhou://docs/{id}`：随州三份校正版文档，`id` = `33` / `34` / `35`；读取 `package.yaml` 中 `docs[].path`
  指向的 Markdown 文件（相对项目根 `D:\秘书智能体`）。

## 身份与凭证

- 工具调用时，HTTP 请求头 `Authorization: Bearer <token>` 会**原样**转发给随州接口（4 个工具都强制要求有效登录态，
  先调 `GET /api/login/getLoginInfo` 校验并取范围）；不打印、不落盘 token。
  本服务不读取 `ad_chat.suizhou_token`，也不内置任何管理员凭据。
- 只读库凭证解析顺序（`credential_ref=SUZHOU_DB_RO`）：
  1. 环境变量 `SUZHOU_DB_DSN` / `SUZHOU_DB_RO`（DSN 或 `{user,password}` JSON），或 `SUZHOU_DB_USER`+`SUZHOU_DB_PASSWORD`；
  2. 平台库 `office.access_credential` 的 `PKG_suizhou_SUZHOU_DB_RO`（加密存储；与平台同一 Fernet 派生方式：
     `OFFICE_ACCESS_PACK_KEY` 或 `JWT_SECRET`，缺省读取项目根 `.env` 中的 `JWT_SECRET`）；
  3. 回退项目根 `.env` 的 `MYSQL_HOST/PORT/USER/PASSWORD`（当前演示可用同一连接账号，平台侧仍强制只读事务）。
- 平台库连接：`MCP_PLATFORM_DATABASE_URL` 或 `PLATFORM_DATABASE_URL`，默认
  `postgresql://postgres@127.0.0.1:5434/ad_new`（只读 `office.access_credential`）。
- 数据包 `package.yaml` 只写 `credential_ref`，不写明文；资源/工具输出/日志都不返回凭证明文。
- 可选环境变量：`MCP_SUIZHOU_PROJECT_ROOT`（项目根，默认上两级目录）、`MCP_SUIZHOU_ENV_FILE`（.env 路径）。

## 数据包

- `package.yaml` 由 `docs/06-口径与数据/2026-12-23-随州供电业务系统接入包.yaml` 改写：
  保留 `connections / apis / tables / metrics / docs`；去掉 `cases / rules / trigger / slots / permissions / acceptance_questions`。
- `apis.path` 已含真实 context-path `/api`；`auth.loginInfo` 为内部接口（不暴露为工具），仅用于 `query_metric` 的 `data_scope`。

## 验证

在线验证脚本（标准 MCP 客户端）：

```powershell
# MCP_DEMO_PASSWORD 只用于验证脚本登录演示账号（不写入文件/回执）；不设置则跳过 live 演示登录、只跑合成范围逻辑
$env:MCP_DEMO_PASSWORD='<演示账号口令>'
$env:MCP_SUIZHOU_SERVER_LOG_DIR='<MCP 服务日志目录，用于扫描日志不含 token/updateStatus>'
py -X utf8 verify_mcp.py
```

覆盖（MCP-04）：
- 匿名：4 个工具全部返回「需要随州登录」，无业务数据；资源（package 与三份文档）仍可读。
- admin：可读 888091；`query_metric` 4 指标与直查一致且 `data_scope.mode=all`；`budget_execution_dashboard` 全量；
  不调用写接口。
- `GD20260418001`（两水供电所，`powerCompanyId=42`）：本所工单可读、外所 888091 被拒；4 个指标均按所 42 过滤
  （2026：工单数 21、工单预算合计 626985.76、预算金额合计 618094.85、AI 工单数 21，与直查一致）；
  看板按本人所过滤、传外所参数被随州拒绝；写外所被范围校验拒绝（不调用 updateStatus）；本所写前判断放行（仅判断）。
- `xgscwb002`（高新区供电中心，`powerSupplyCompanyId=4`）：本县工单可读、外县 888091 被拒；
  `budget_amount_total`/`ai_wo_count` 按县 4 过滤（2000000.00 / 194，与直查一致）；
  `wo_count`/`wo_budget_total` 因工单表无县字段被拒；看板按本人县过滤、传外县/外所参数被拒；写外县被拒。
- 合成 `loginInfo`（不依赖演示账号登录）：无 token、`loginInfo` 出错、所 42/县 4/无组织三种范围、工单对象放行/拒绝；
  演示账号登录失败时脚本不重试，只用合成逻辑覆盖并如实标记警告。
- `verify_mcp.py` 会从环境变量 `MCP_DEMO_PASSWORD` 读取演示账号口令（每个账号只尝试一次），
  管理员口令从 `SUIZHOU_ADMIN_PASSWORD` 或本地 ENV-01 回执读取；token 仅内存使用、不打印、不落盘；
  若设置 `MCP_SUIZHOU_SERVER_LOG_DIR`，扫描 `MCP-04-server.*.log` 确认不含各账号 token、演示口令与 `updateStatus` 调用。

县公司范围用户的工单校验用只读查询 `dlj_data.t_power_company` 的 `parent_id` 映射供电所所属县公司；该表不属于指标口径表。
