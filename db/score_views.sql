-- 考评分数工作流 · 两张取数视图
-- 为什么用视图：
--   1) 工作流算式没有日期格式化（造不出 YYYYMM 去对月份）；
--   2) 不能在分组里做「先按所汇总、再按县汇总」的两层聚合；
--   3) 线上容器里的算式把 DECIMAL 当空（expr._num 只认 int/float/str），所以数值列一律 CAST 成 DOUBLE。
-- 库：dlj_data

DROP VIEW IF EXISTS `v_project_roi_input`;
CREATE VIEW `v_project_roi_input` AS
SELECT
  o.id                                   AS project_id,
  o.work_code                            AS work_code,
  o.work_name                            AS work_name,
  o.power_company_id                     AS station_id,
  o.power_company_name                   AS station_name,
  CAST(o.budget_total AS DOUBLE)         AS budget_total,
  t.accept_time                          AS accept_time,
  DATE_FORMAT(t.accept_time, '%Y%m')     AS accept_month,
  MAX(ae.power_area_id)                  AS area_id,
  MAX(ae.power_area_name)                AS area_name,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ae.sales_volume END) AS DOUBLE)     AS area_sales_before,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ae.sales_volume END) AS DOUBLE)     AS area_sales_after,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ae.line_loss_rate END) AS DOUBLE)   AS area_loss_before,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ae.line_loss_rate END) AS DOUBLE)   AS area_loss_after,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ae.sales_volume END) AS DOUBLE)     AS area_sales_mid,
  CAST(MAX(CASE WHEN ae.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ae.line_loss_rate END) AS DOUBLE)   AS area_loss_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.sales_volume END) AS DOUBLE)     AS st_sales_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.loss_rate END) AS DOUBLE)        AS st_loss_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.feedback_work_order END) AS DOUBLE) AS st_feedback_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.fault_repair_work_order END) AS DOUBLE) AS st_repair_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.average_outage_duration END) AS DOUBLE) AS st_outage_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(t.accept_time, '%Y%m')
           THEN ss.trip_count END) AS DOUBLE)       AS st_trip_mid,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.sales_volume END) AS DOUBLE)     AS st_sales_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.sales_volume END) AS DOUBLE)     AS st_sales_after,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.loss_rate END) AS DOUBLE)        AS st_loss_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.loss_rate END) AS DOUBLE)        AS st_loss_after,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.feedback_work_order END) AS DOUBLE) AS st_feedback_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.feedback_work_order END) AS DOUBLE) AS st_feedback_after,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.fault_repair_work_order END) AS DOUBLE) AS st_repair_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.fault_repair_work_order END) AS DOUBLE) AS st_repair_after,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.average_outage_duration END) AS DOUBLE) AS st_outage_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.average_outage_duration END) AS DOUBLE) AS st_outage_after,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_SUB(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.trip_count END) AS DOUBLE)       AS st_trip_before,
  CAST(MAX(CASE WHEN ss.stat_month = DATE_FORMAT(DATE_ADD(t.accept_time, INTERVAL 1 MONTH), '%Y%m')
           THEN ss.trip_count END) AS DOUBLE)       AS st_trip_after
FROM t_power_work_order o
JOIN (
  SELECT work_order_id, MIN(create_time) AS accept_time
  FROM t_power_work_order_status
  WHERE work_status = 10 AND is_deleted = 0
  GROUP BY work_order_id
) t ON t.work_order_id = o.id
LEFT JOIN t_power_ai_area_effect ae
       ON ae.work_order_id = o.id AND ae.deleted_flag = 0
LEFT JOIN t_power_push_station_month_summary ss
       ON ss.station_name COLLATE utf8mb4_general_ci = o.power_company_name COLLATE utf8mb4_general_ci
      AND ss.summary_type = 'currentMonth' AND ss.deleted_flag = 0
WHERE o.work_status = '10' AND (o.deleted_flag = '0' OR o.deleted_flag IS NULL)
GROUP BY o.id, o.work_code, o.work_name, o.power_company_id, o.power_company_name,
         o.budget_total, t.accept_time;

DROP VIEW IF EXISTS `v_unit_budget_metric`;
CREATE VIEW `v_unit_budget_metric` AS
WITH cur AS (
  SELECT MAX(current_period_key) AS k
  FROM t_power_ai_metric_comparison
  WHERE deleted_flag = 0 AND period_type = 'yearToDate' AND comparison_type = 'yearOnYear'
),
yr AS (SELECT YEAR(CURDATE()) AS y),
spend AS (
  SELECT o.power_company_name AS nm, SUM(o.budget_total) AS amt
  FROM t_power_work_order o, yr
  WHERE o.work_status = '7' AND (o.deleted_flag = '0' OR o.deleted_flag IS NULL)
    AND YEAR(o.create_time) = yr.y
  GROUP BY o.power_company_name
),
alloc AS (
  SELECT b.power_station_id AS pid, b.power_station_name AS nm,
         b.county_company_name AS c, SUM(b.budget_amount) AS amt
  FROM t_power_company_budget_result b, yr
  WHERE b.deleted_flag = 0 AND b.year = yr.y
  GROUP BY b.power_station_id, b.power_station_name, b.county_company_name
),
met AS (
  SELECT m.scope_type AS st, m.scope_name AS nm,
    CAST(MAX(CASE WHEN m.metric_code = 'salesVolume' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS sales_rate,
    CAST(MAX(CASE WHEN m.metric_code = 'lossRate' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS loss_rate,
    CAST(MAX(CASE WHEN m.metric_code = 'feedbackWorkOrder' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS feedback_rate,
    CAST(MAX(CASE WHEN m.metric_code = 'faultRepairWorkOrder' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS repair_rate,
    CAST(MAX(CASE WHEN m.metric_code = 'averageOutageDuration' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS outage_rate,
    CAST(MAX(CASE WHEN m.metric_code = 'tripCount' THEN
        GREATEST(-1, LEAST(1, m.change_rate)) * (CASE WHEN m.better_direction = 'decrease_better' THEN -1 ELSE 1 END) END) AS DOUBLE) AS trip_rate
  FROM t_power_ai_metric_comparison m, cur
  WHERE m.deleted_flag = 0 AND m.period_type = 'yearToDate'
    AND m.comparison_type = 'yearOnYear' AND m.current_period_key = cur.k
  GROUP BY m.scope_type, m.scope_name
)
SELECT 'station' AS level, CAST(a.pid AS CHAR) AS unit_key, a.nm AS unit_name, a.c AS parent_name,
       (SELECT k FROM cur) AS period_key,
       CAST(LEFT((SELECT k FROM cur), 4) AS CHAR) AS year_key,
       CAST(COALESCE(s.amt, 0) AS DOUBLE) AS spent_amount,
       CAST(COALESCE(a.amt, 0) AS DOUBLE) AS alloc_amount,
       mt.sales_rate, mt.loss_rate, mt.feedback_rate, mt.repair_rate, mt.outage_rate, mt.trip_rate
FROM alloc a
LEFT JOIN spend s ON s.nm COLLATE utf8mb4_general_ci = a.nm COLLATE utf8mb4_general_ci
LEFT JOIN met mt ON mt.st = 'station' AND mt.nm COLLATE utf8mb4_general_ci = a.nm COLLATE utf8mb4_general_ci

UNION ALL

SELECT 'county', a.c, a.c, '随州市',
       (SELECT k FROM cur), CAST(LEFT((SELECT k FROM cur), 4) AS CHAR),
       CAST(COALESCE(SUM(s.amt), 0) AS DOUBLE), CAST(COALESCE(SUM(a.amt), 0) AS DOUBLE),
       mt.sales_rate, mt.loss_rate, mt.feedback_rate, mt.repair_rate, mt.outage_rate, mt.trip_rate
FROM alloc a
LEFT JOIN spend s ON s.nm COLLATE utf8mb4_general_ci = a.nm COLLATE utf8mb4_general_ci
LEFT JOIN met mt ON mt.st = 'district' AND mt.nm COLLATE utf8mb4_general_ci = a.c COLLATE utf8mb4_general_ci
GROUP BY a.c, mt.sales_rate, mt.loss_rate, mt.feedback_rate, mt.repair_rate, mt.outage_rate, mt.trip_rate

UNION ALL

SELECT 'city', '全市', '随州市', '随州市',
       (SELECT k FROM cur), CAST(LEFT((SELECT k FROM cur), 4) AS CHAR),
       CAST(COALESCE((SELECT SUM(amt) FROM spend), 0) AS DOUBLE),
       CAST(COALESCE((SELECT SUM(amt) FROM alloc), 0) AS DOUBLE),
       mt.sales_rate, mt.loss_rate, mt.feedback_rate, mt.repair_rate, mt.outage_rate, mt.trip_rate
FROM met mt
WHERE mt.st = 'city';
