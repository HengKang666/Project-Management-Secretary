-- 项目结算与决算预警 · 项目明细台账
-- 源表：各单位「项目完成情况表」的 `明细表` 页（2026年1-10月各单位决算转资完成情况-随州.xlsx，432 行 × 49 列）
-- 库：业务库 dlj_data（47.121.183.81:3306，MySQL 8.0）
-- 一项目一行，按「项目编码」去重更新；需求见 项目结算与决算预警_需求清单_V1.2.docx
-- 字段顺序与 Excel 列 A..AV 一致（AW 列无表头、全空，不建）
-- 勾选列取值：1=√，0=×，NULL=未填（原表 '√'/'×' 在异月文件里可能换成别的码位，故落成数字）

CREATE TABLE IF NOT EXISTS `t_power_project_settle` (
  `id`                        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
  -- A..O 立项与投资
  `source_seq`                INT             DEFAULT NULL COMMENT '序号（A 原表序号，不连续）',
  `task_source`               VARCHAR(64)     DEFAULT NULL COMMENT '任务来源（B）',
  `task_update_time`          VARCHAR(32)     DEFAULT NULL COMMENT '任务更新时间（C 原表混有“2025年”字样，不做日期）',
  `city_company`              VARCHAR(64)     DEFAULT NULL COMMENT '地市公司（D 原表与 E 列取值全同）',
  `county_company`            VARCHAR(64)     DEFAULT NULL COMMENT '县公司（E 市公司项目此列直接写部门名，如 建设部）',
  `project_code`              VARCHAR(32)     DEFAULT NULL COMMENT '项目编码（F 一项目一行，去重键）',
  `project_name`              VARCHAR(255)    DEFAULT NULL COMMENT '项目名称（G）',
  `project_type`              VARCHAR(64)     DEFAULT NULL COMMENT '项目类型（H）',
  `project_type_ext`          VARCHAR(64)     DEFAULT NULL COMMENT '项目类型第二列（I 原表同名，与 H 多数相同、19 行写“迁改”）',
  `project_sub_type`          VARCHAR(64)     DEFAULT NULL COMMENT '项目细分类（J）',
  `duty_dept`                 VARCHAR(64)     DEFAULT NULL COMMENT '责任部门（K）',
  `project_class`             VARCHAR(16)     DEFAULT NULL COMMENT '项目归类编码（L 如 18 / 21 / C1 / 6F）',
  `voltage_level`             VARCHAR(16)     DEFAULT NULL COMMENT '电压等级（M 原样，含“/”与 10kV/10KV 混写）',
  `first_plan_year`           VARCHAR(16)     DEFAULT NULL COMMENT '首次下达投资计划年份（N 含“综合计划外项目”非年份值）',
  `total_invest_plan`         DECIMAL(14,2)   DEFAULT NULL COMMENT '总投资计划(万元)（O）',
  -- P..AD 时间轴
  `start_date`                DATE            DEFAULT NULL COMMENT '开工时间（网上电网）（P）',
  `produce_date_erp`          DATE            DEFAULT NULL COMMENT '投产时间（ERP）（Q 结算 70 天口径的完工日）',
  `produce_date_online`       DATE            DEFAULT NULL COMMENT '投产时间（网上电网）（R 284 行为空）',
  `first_capitalize_date`     DATE            DEFAULT NULL COMMENT '首次转资时间（S）',
  `settle_audit_date`         DATE            DEFAULT NULL COMMENT '结算审计报告出具时间（T）',
  `last_booking_date`         DATE            DEFAULT NULL COMMENT '最后一次入账时间（U）',
  `settle_finish_date`        DATE            DEFAULT NULL COMMENT '结算完成日期（V）',
  `final_audit_date`          DATE            DEFAULT NULL COMMENT '决算审计报告出具日期（W）',
  `last_capitalize_date`      DATE            DEFAULT NULL COMMENT '最后一次转资日期（X）',
  `last_close_date`           DATE            DEFAULT NULL COMMENT '最后一次项目关闭日期（Y）',
  `final_capitalize_date`     DATE            DEFAULT NULL COMMENT '决算转资完成日期（Z）',
  `settle_due_date`           DATE            DEFAULT NULL COMMENT '应完成结算时间（AA 结算时间轴的截止点）',
  `final_due_date`            DATE            DEFAULT NULL COMMENT '应完成决算时间（AB 决算时间轴的截止点，逐项目不同）',
  `erp_final_date`            DATE            DEFAULT NULL COMMENT 'ERP系统实际决算日期（AC）',
  `approval_finish_date`      DATE            DEFAULT NULL COMMENT '分级审批系统审批完成日期（AD）',
  -- AE..AO 阶段与八步状态
  `latest_stage`              VARCHAR(32)     DEFAULT NULL COMMENT '最新阶段（AE 1-结算编制中 … 9-项目完结，原表 4 缺号）',
  `settle_submitted`          TINYINT         DEFAULT NULL COMMENT '结算①是否送审（AF）',
  `settle_audit_issued`       TINYINT         DEFAULT NULL COMMENT '结算②审计报告是否出具（AG）',
  `settle_material_ok`        TINYINT         DEFAULT NULL COMMENT '结算③物资与结算审计报告是否一致（AH）',
  `settle_cost_ok`            TINYINT         DEFAULT NULL COMMENT '结算④施工费等与结算审计报告是否一致（AI）',
  `settle_in_time`            TINYINT         DEFAULT NULL COMMENT '结算完成是否及时（AJ）',
  `final_submitted`           TINYINT         DEFAULT NULL COMMENT '决算①是否送审（AK）',
  `final_audit_issued`        TINYINT         DEFAULT NULL COMMENT '决算②审计报告是否出具（AL）',
  `final_cost_ok`             TINYINT         DEFAULT NULL COMMENT '决算③成本与决算审计报告一致（AM）',
  `project_closed`            TINYINT         DEFAULT NULL COMMENT '决算④项目状态（关闭）（AN）',
  `final_in_time`             TINYINT         DEFAULT NULL COMMENT '决算转资是否及时（AO）',
  -- AP..AV 说明与总部字段
  `other_remark`              VARCHAR(500)    DEFAULT NULL COMMENT '各单位其他说明（AP 样本全空）',
  `settle_delay_reason`       VARCHAR(64)     DEFAULT NULL COMMENT '结算不及时原因（AQ）',
  `settle_delay_reason_other` VARCHAR(500)    DEFAULT NULL COMMENT '其它原因（AR AQ 填“其它”时填）',
  `final_delay_reason`        VARCHAR(64)     DEFAULT NULL COMMENT '决算不及时原因（AS）',
  `final_delay_reason_other`  VARCHAR(500)    DEFAULT NULL COMMENT '其它原因（AT AS 填“其它”时填）',
  `hq_final_date`             DATE            DEFAULT NULL COMMENT '总部逻辑-应决算日期（AU）',
  `need_approval_system`      VARCHAR(4)      DEFAULT NULL COMMENT '是否应在分级审核审批系统录入（AV 是/否）',
  -- 预警状态（每日定时任务按 docs 规则重算写入，前端只读）
  `settle_color`              VARCHAR(2)      DEFAULT NULL COMMENT '结算颜色：绿/黄/橙/红',
  `settle_days_left`          INT             DEFAULT NULL COMMENT '结算剩余天数（负数=逾期，绝对值即逾期天数）',
  `settle_node`               VARCHAR(4)      DEFAULT NULL COMMENT '结算节点：T0未到/T1/T2/T3/T4/OVER逾期/DONE已完成',
  `final_color`               VARCHAR(2)      DEFAULT NULL COMMENT '决算颜色：绿/黄/橙/红',
  `final_days_left`           INT             DEFAULT NULL COMMENT '决算剩余天数（负数=逾期，绝对值即逾期天数）',
  `final_node`                VARCHAR(4)      DEFAULT NULL COMMENT '决算节点：T0未到/T1/T2/T3/T4/OVER逾期/DONE已完成',
  `status_updated_at`         DATETIME        DEFAULT NULL COMMENT '预警状态最后计算时间',
  -- 系统字段
  `import_batch`              VARCHAR(32)     DEFAULT NULL COMMENT '导入批次（文件标识 + 年月）',
  `create_time`               DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time`               DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_project_code` (`project_code`),
  KEY `idx_settle_due_date` (`settle_due_date`),
  KEY `idx_final_due_date` (`final_due_date`),
  KEY `idx_county_company` (`county_company`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='项目结算与决算台账（源：项目完成情况表-明细表）';
