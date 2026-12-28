# 随州供电业务系统 MCP（MCP-V2）

随州供电业务系统的业务助手。把“查工单、我的待审批、流程历史、预算/指标、线损、单笔审批、施工进度”等业务动作做成少量工具，而不是把每个后端接口直接暴露给模型。

- 传输：Streamable HTTP，SDK 默认路径 `/mcp`；默认监听 `http://127.0.0.1:8310/mcp`。
- 只依赖本目录文件；平台/前端不需要连接随州业务库。
- 工具说明、工具结果与 `suizhou://package`、`suizhou://dict/*`、`suizhou://metrics` 资源不包含接口路径、内部表名、连接信息、凭据或登录信息；`suizhou://docs/{id}` 读取现有业务文档原文。

## 启动

```powershell
cd D:\秘书智能体\mcp_servers\suizhou
py -X utf8 server.py
```

- 端口/地址：`MCP_SUIZHOU_PORT`（默认 8310）、`MCP_SUIZHOU_HOST`（默认 127.0.0.1）。
- 随州接口地址：取 `package.yaml` 的 `connections.api.base_url`（默认 11999），可用 `SUIZHOU_BASE_URL` 覆盖。
- 依赖：

```powershell
py -m pip install -r requirements.txt
```

本机已验证：Python 3.12、mcp 2.3.0、PyYAML、httpx、PyMySQL、psycopg 3、cryptography、pydantic 2。

## 工具面（10 个）

### 读（8 个）

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `workorder_get` | 工单摘要；可按需带流程历史/验收记录 | `id`（必填）、`include`（`history`、`acceptance` 可多选） |
| `workorder_search` | 按名称、状态、项目类型、供电所/县公司、台区、线路、年份、创建时间找工单 | `keyword`、`status[]`、`projectType`、`company`、`area`、`line`、`publishYear`、`createTimeBegin/End`、`page`、`pageSize`（默认 10，最多 20） |
| `my_approvals` | 当前登录人的“我的待审批” | `workOrderId`、`workName`、`taskStatus`（0/1）、`page`、`pageSize` |
| `workorder_flow` | 一张工单的完整审批流程历史 | `orderId`（必填） |
| `station_lookup` | 按名称查本范围内的供电所/县公司（名称→id） | `query`、`kind`（`station`/`county`） |
| `budget_execution_dashboard` | 年度预算执行看板（汇总 + 明细） | `year`、`countyCompanyId`、`powerStationId` |
| `query_metric` | 预定义指标查询（不支持任意查询/筛选） | `metric`（枚举）、`period`、`dims` |
| `station_line_loss` | 供电所年度/当月线损率（%） | `station`（必填）、`year`、`month`（1–12） |

要点：

- 所有工具都要求当前用户先登录随州业务系统。平台调用必须携带**当前用户自己的**随州登录态；无登录态、失效或查不到当前用户时统一拒绝，不返回数据。本服务不保存、不使用管理员 token 代操作。
- 数据范围：管理员（随州 `administratorFlag`）为全部；其他人只能看本人供电所（优先）或本人县公司及下辖供电所。没有组织信息、或某数据集/指标无法按本人范围过滤时拒绝，**不回落全量**。
- `workorder_get` 默认只返回摘要（编号、名称、状态+中文、供电所/县公司、台区/线路、项目类型、预算、当前节点、时间等），不含 72 字段、附件、图片、坐标等。需要流程或验收时用 `include`。
- 流程历史和验收记录在随州侧还有额外的设备归属校验：当前账号能看摘要但读不到流程/验收时，`workorder_get` 返回摘要并标注 `historyUnavailable`/`acceptanceUnavailable`；`workorder_flow` 返回清晰的受限说明。这属于源系统限制，不是把数据回落给无权账号。
- `workorder_search` 的组织条件用**业务名称**，服务端在本范围内解析；只会匹配本人范围内的单位。不传任何条件时默认查当前年份第一页（避免一次拉全量），结果里会注明。名称关键词只匹配工单名称，不按工单编号搜索。
- `my_approvals` 只返回本人节点角色匹配、申请人在本人部门子树内、且尚未分配给具体办理人的当前待办；不含已分配任务；不按日期筛选，也不是全局待审批列表。工单名称可用 `workName` 过滤。
- `station_line_loss` 年度值取供电所年度汇总；`month` 取当月线损率（`month_loss_rate`，单位 %），不是累计值。未发布的月份返回 `found=false` 并说明最近可用月份。查不到不会编造。
- 业务数据集与指标口径见资源；`query_metric` 可用的 8 个指标：
  - 原有：`wo_count`、`wo_budget_total`、`budget_amount_total`、`ai_wo_count`
  - 新增：`pending_acceptance_count`、`accepted_count`、`rejected_count`、`budget_allocation_total`
  - 2026 年参考值（管理员口径，2026-12-27 核对）：1,225 / 38,576,592.35 / 27,500,000 / 1,150 / 4 / 0 / 24 / 27,500,000。
- 指标范围规则：工单类指标可按供电所过滤，不能按县公司过滤（工单没有县字段）；`budget_allocation_total` 只能按县公司过滤；不满足时拒绝。

### 写（2 个，只有平台完成本人确认后才调用）

| 工具 | 动作 | 允许范围 |
|---|---|---|
| `workorder_audit` | 单笔审批通过/驳回 | 只处理当前节点、当前轮次、待处理/处理中的当前任务；一次一条；不批量、不代他人、不自动重试；验收节点不可用 |
| `workorder_update_status` | 登记施工进度 | 只允许 3→6（审核通过待施工→施工中）或 6→7（施工中→施工完成待验收）；同状态 no-op；其他一律拒绝 |

- `workorder_audit` 参数：`workOrderId`、`taskId`、`decision`（`approve`/`reject`）、`opinion`（驳回必填）、可选 `nextAssigneeId` + `nextAssigneeName`（必须同时提供）。服务端始终使用当前登录用户，不发送 `userId`，不提供代办/批量。
- `workorder_update_status` 参数：`id`、`workStatus`（仅 6 或 7）。7 只表示施工完成待验收，**不是验收完成**；本服务不提供验收写工具，也不提供 7→10。验收按业务流程由验收人处理。
- 两个写工具写前做可做的校验（工单范围、任务/当前节点/轮次/验收节点、状态迁移等），写后读回并返回摘要；“已提交但回读异常”不会自动重试。
- 不开放：全量工单更新、新增/删除、批量审批、预算调剂（源系统缺少所需迁移）、结算导入、主数据/模板/成本/中台同步写、验收写（v1.1 再开）。

## 资源

- `suizhou://package`：业务包摘要（系统、数据集业务名、指标、文档、工具；**不含** host/port/db、API 方法/路径、`credential_ref`、内部表名）。
- `suizhou://dict/work-status`：工单状态字典及施工进度/验收提示。
- `suizhou://metrics`：8 个指标的编码、名称、单位、口径、维度、周期、范围支持，以及线损查询说明。
- `suizhou://docs/{id}`：随州业务知识库（KB id=23）的 6 篇业务文档：87 系统说明、88 工单状态/审批与验收流程、89 数据口径与字典、90 权限与数据范围、91 典型问法与答复示例、92 变更记录。
- 资源读取不需要登录态；工具调用需要。

## 身份与凭证

- 工具调用时，HTTP 请求头 `Authorization: Bearer <当前用户随州登录态>` 会转给随州业务接口；本服务不打印、不落盘、不把登录信息放进工具结果。
- 服务端不读取 `ad_chat.suizhou_token`；该表仅由验证脚本用来读取验证用登录态（不打印）。
- 只读业务数据凭据来源：环境变量 `SUZHOU_DB_DSN`/`SUZHOU_DB_RO` 等，或平台库 `office.access_credential` 的 `PKG_suizhou_SUZHOU_DB_RO`（加密存储，沿用平台同一派生方式）。`package.yaml` 只写 `credential_ref`，不回显明文。
- `package.yaml` 的 `connections/apis/tables/metrics/docs` 仅供服务内部使用；`suizhou://package` 输出的是脱敏后的业务摘要。内部表名/SQL/公式不进入模型可见结果。

## 数据来源与已知源系统限制

- 工单、审批任务、验收记录、预算、指标等优先走随州业务接口；指标和线损可按数据包白名单从只读库查询。
- **我的待办**：仅未分配任务；已分配给具体办理人的任务不在其中；不按日期筛选；不是全局列表。
- **流程历史/验收**：随州额外按设备归属校验；部分仅能看摘要的账号读不到历史，已在工具返回中说明。
- **我的待办性能**：县公司范围下源系统汇总可能较慢（本次实测约 30 秒级），工具已给足等待时间；超时会明确报超时且不返回数据。
- **验收数据**：当前没有验收写工具，验收详情只读（且可能受上述设备归属限制）。
- **预算调剂**：源库缺少调剂相关表，不开放；指标中也没有预算执行率，执行情况以看板为准。
- **AI 工单数**：`ai_wo_count` 是 AI 口径镜像，不是官方工单数；官方工单数、审批、状态一律用业务工单口径。
- **写操作**：没有找到可安全还原的测试对象，验证脚本未执行任何成功写；只验证了拒绝/无操作路径及测试对象状态未变。真实审批必须由平台本人确认闸门触发。

## 验证

```powershell
# 可选：指向临时/正式 MCP 地址，默认 http://127.0.0.1:8310/mcp
$env:MCP_SUIZHOU_URL='http://127.0.0.1:8322/mcp'
# 演示账号登录用；不写入文件。已存演示 token 有效时不需要；没有设置则跳过 live 演示。
$env:MCP_DEMO_PASSWORD='<演示账号口令>'
py -X utf8 verify_mcp.py
```

- 标准 MCP 客户端：`list_tools`、`read_resource`、工具调用。
- 管理员：只使用已存 `ad_chat.suizhou_token` 中的 admin 登录态；失效时**不重新登录 admin**，改用演示账号，并用合成 `loginInfo` 覆盖全量指标口径。
- 演示账号：已存登录态失效时，每个账号只尝试登录一次；不重试、不猜密码。
- 验证内容：工具名/注解/枚举、资源脱敏、无登录/无效登录无数据、10 个工具的范围与读结果、指标 4 个已知值（管理员合成口径 + 演示账号的本人范围对照）、线损年度/月度、预算看板、写工具拒绝/同状态 no-op、测试工单状态前后不变。
- 验证脚本会打印 PASS 行；输出不包含 token、口令或 Authorization 值。
