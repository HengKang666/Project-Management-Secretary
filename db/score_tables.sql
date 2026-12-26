-- 考评分数三个工作流 · 三张评分表
-- 库：预警业务库 dlj_data（47.121.183.81:3306，MySQL 8.0）
-- 设计见 docs/specs/2026-12-01-三张评分表设计.md
-- 一项目一行（表一、表二，评过不再评）；一单位一期一行（表三，市/县/所三层）
-- 评分标准的常数写在三个工作流的文档里，不建标准表
-- 库里同名旧表是空表，重建前先 DROP 再执行本文件

DROP TABLE IF EXISTS `t_power_project_eff_score`;
DROP TABLE IF EXISTS `t_power_project_roi_score`;
DROP TABLE IF EXISTS `t_power_unit_budget_roi_score`;

-- 表一：项目执行效率（发起审批 → 验收完成的天数，按金额分档）
CREATE TABLE IF NOT EXISTS `t_power_project_eff_score` (
  `id`           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
  `project_id`   BIGINT          NOT NULL COMMENT '工单ID',
  `work_code`    VARCHAR(50)     DEFAULT NULL COMMENT '工单编号',
  `work_name`    VARCHAR(200)    DEFAULT NULL COMMENT '工单名称',
  `station_id`   BIGINT          DEFAULT NULL COMMENT '供电所ID',
  `station_name` VARCHAR(100)    DEFAULT NULL COMMENT '供电所名称',
  `county_name`  VARCHAR(200)    DEFAULT NULL COMMENT '县公司名称',
  `apply_time`   DATETIME        DEFAULT NULL COMMENT '发起审批时间（状态1那条流转记录的时间）',
  `accept_time`  DATETIME        DEFAULT NULL COMMENT '验收完成时间（状态10那条流转记录的时间）',
  `eff_days`     INT             DEFAULT NULL COMMENT '效率天数：验收时间减发起审批时间',
  `budget_total` DECIMAL(14,2)   DEFAULT NULL COMMENT '项目预算（元）',
  `budget_band`  VARCHAR(8)      DEFAULT NULL COMMENT '金额档：A/B/C/D',
  `base_days`    INT             DEFAULT NULL COMMENT '本档基准天数',
  `eff_score`    DECIMAL(6,2)    DEFAULT NULL COMMENT '效率分 0-100',
  `eff_grade`    VARCHAR(8)      DEFAULT NULL COMMENT '档位：优/良/合格/不合格',
  `scored_at`    DATETIME        DEFAULT NULL COMMENT '评分时间，非空 = 已评过',
  `create_time`  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time`  DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_project_id` (`project_id`),
  KEY `idx_station` (`station_id`),
  KEY `idx_scored` (`scored_at`),
  KEY `idx_score` (`eff_score`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='项目执行效率评分（一项目一行，评过不再评）';

-- 表二：项目执行投产比（验收月前后三个月的 8 项变化率）
CREATE TABLE IF NOT EXISTS `t_power_project_roi_score` (
  `id`               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
  `project_id`       BIGINT          NOT NULL COMMENT '工单ID',
  `work_code`        VARCHAR(50)     DEFAULT NULL COMMENT '工单编号',
  `work_name`        VARCHAR(200)    DEFAULT NULL COMMENT '工单名称',
  `station_id`       BIGINT          DEFAULT NULL COMMENT '供电所ID',
  `station_name`     VARCHAR(100)    DEFAULT NULL COMMENT '供电所名称',
  `county_name`      VARCHAR(200)    DEFAULT NULL COMMENT '县公司名称',
  `area_id`          BIGINT          DEFAULT NULL COMMENT '台区ID',
  `area_name`        VARCHAR(200)    DEFAULT NULL COMMENT '台区名称',
  `accept_month`     CHAR(6)         DEFAULT NULL COMMENT '验收月 YYYYMM（窗口中心）',
  `invest_amount`    DECIMAL(14,2)   DEFAULT NULL COMMENT '投入（元）：项目预算',
  `area_sales_rate`  DECIMAL(12,6)   DEFAULT NULL COMMENT '台区售电量变化率（涨为正）',
  `area_loss_rate`   DECIMAL(12,6)   DEFAULT NULL COMMENT '台区线损率变化率（降为正）',
  `area_sales_mid`   DECIMAL(20,2)   DEFAULT NULL COMMENT '台区售电量：验收月当月',
  `area_loss_mid`    DECIMAL(12,4)   DEFAULT NULL COMMENT '台区线损率：验收月当月',
  `st_sales_mid`     DECIMAL(20,2)   DEFAULT NULL COMMENT '所售电量：验收月当月',
  `st_loss_mid`      DECIMAL(12,4)   DEFAULT NULL COMMENT '所线损率：验收月当月',
  `st_feedback_mid`  DECIMAL(12,4)   DEFAULT NULL COMMENT '所意见工单：验收月当月',
  `st_repair_mid`    DECIMAL(12,4)   DEFAULT NULL COMMENT '所故障报修：验收月当月',
  `st_outage_mid`    DECIMAL(12,4)   DEFAULT NULL COMMENT '所停电时长：验收月当月',
  `st_trip_mid`      DECIMAL(12,4)   DEFAULT NULL COMMENT '所跳闸次数：验收月当月',
  `st_sales_rate`    DECIMAL(12,6)   DEFAULT NULL COMMENT '所售电量变化率（涨为正）',
  `st_loss_rate`     DECIMAL(12,6)   DEFAULT NULL COMMENT '所线损率变化率（降为正）',
  `st_feedback_rate` DECIMAL(12,6)   DEFAULT NULL COMMENT '所意见工单变化率（减为正）',
  `st_repair_rate`   DECIMAL(12,6)   DEFAULT NULL COMMENT '所故障报修工单变化率（减为正）',
  `st_outage_rate`   DECIMAL(12,6)   DEFAULT NULL COMMENT '所平均停电时长变化率（减为正）',
  `st_trip_rate`     DECIMAL(12,6)   DEFAULT NULL COMMENT '所故障跳闸次数变化率（减为正）',
  `valid_count`      INT             DEFAULT NULL COMMENT '有效项数（基期为 0 或空的项不计）',
  `prod_rate`        DECIMAL(12,6)   DEFAULT NULL COMMENT '产出率：8 项变化率带符号平均',
  `roi_ratio`        DECIMAL(16,8)   DEFAULT NULL COMMENT '投产比：产出率 ÷ 投入（万元）',
  `roi_score`        DECIMAL(6,2)    DEFAULT NULL COMMENT '投产比分 0-100',
  `roi_grade`        VARCHAR(8)      DEFAULT NULL COMMENT '档位',
  `data_note`        VARCHAR(200)    DEFAULT NULL COMMENT '缺月份 / 有效项不足 等说明',
  `scored_at`        DATETIME        DEFAULT NULL COMMENT '评分时间，非空 = 已评过',
  `create_time`      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time`      DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_project_id` (`project_id`),
  KEY `idx_station` (`station_id`),
  KEY `idx_scored` (`scored_at`),
  KEY `idx_score` (`roi_score`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='项目执行投产比评分（台区2项 + 供电所6项变化率）';

-- 表三：预算投入与指标提升投产比（市/4县/47所，每月一期）
CREATE TABLE IF NOT EXISTS `t_power_unit_budget_roi_score` (
  `id`              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键',
  `level`           VARCHAR(16)     NOT NULL COMMENT '层级：city/county/station',
  `unit_key`        VARCHAR(64)     NOT NULL COMMENT '单位唯一键（所写所ID，县写县名）',
  `unit_name`       VARCHAR(120)    NOT NULL COMMENT '单位名称',
  `parent_name`     VARCHAR(120)    DEFAULT NULL COMMENT '上级单位名称',
  `year`            CHAR(4)         NOT NULL COMMENT '年份',
  `period_key`      CHAR(6)         NOT NULL COMMENT '期间 YYYYMM（累计口径）',
  `spent_amount`    DECIMAL(20,2)   DEFAULT NULL COMMENT '已花（元）：当年状态7工单预算合计',
  `alloc_amount`    DECIMAL(20,2)   DEFAULT NULL COMMENT '分配额（元），对照用',
  `exec_rate`       DECIMAL(8,4)    DEFAULT NULL COMMENT '执行率：已花 ÷ 分配',
  `m_sales_rate`    DECIMAL(12,6)   DEFAULT NULL COMMENT '售电量变化率（涨为正）',
  `m_loss_rate`     DECIMAL(12,6)   DEFAULT NULL COMMENT '线损率变化率（降为正）',
  `m_feedback_rate` DECIMAL(12,6)   DEFAULT NULL COMMENT '意见工单变化率（减为正）',
  `m_repair_rate`   DECIMAL(12,6)   DEFAULT NULL COMMENT '故障报修工单变化率（减为正）',
  `m_outage_rate`   DECIMAL(12,6)   DEFAULT NULL COMMENT '平均停电时长变化率（减为正）',
  `m_trip_rate`     DECIMAL(12,6)   DEFAULT NULL COMMENT '故障跳闸次数变化率（减为正）',
  `valid_count`     INT             DEFAULT NULL COMMENT '有效项数',
  `prod_rate`       DECIMAL(12,6)   DEFAULT NULL COMMENT '产出率：6 项变化率带符号平均',
  `roi_ratio`       DECIMAL(16,8)   DEFAULT NULL COMMENT '投产比：产出率 ÷ 已花（万元）',
  `base_roi`        DECIMAL(16,8)   DEFAULT NULL COMMENT '本层基准投产比',
  `score`           DECIMAL(6,2)    DEFAULT NULL COMMENT '分数 0-100',
  `grade`           VARCHAR(8)      DEFAULT NULL COMMENT '档位',
  `rank_no`         INT             DEFAULT NULL COMMENT '同层名次',
  `scored_at`       DATETIME        DEFAULT NULL COMMENT '评分时间',
  `create_time`     DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `update_time`     DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_unit_period` (`level`, `unit_key`, `year`, `period_key`),
  KEY `idx_period` (`year`, `period_key`),
  KEY `idx_score` (`score`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='预算投入与指标提升投产比评分（市/县/所三层）';
