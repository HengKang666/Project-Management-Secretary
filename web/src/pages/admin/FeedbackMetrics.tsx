import { useCallback, useEffect, useMemo, useState } from 'react'
import { Alert, Button, Card, Input, Select, Space, Table, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import PageState from '../../components/ui/PageState'
import {
  feedbackMetricsApi,
  type FeedbackMetrics,
  type FeedbackMetricsQuery,
} from '../../api/admin/corrections'

const { Text } = Typography
const pct = (v: any) => (v === null || v === undefined ? '—' : `${(Number(v) * 100).toFixed(2)}%`)
const hrs = (v: any) => (v === null || v === undefined ? '—' : `${Number(v).toFixed(2)} h`)
const num = (v: any) => (v === null || v === undefined ? '—' : String(v))

function MetricCard({
  title,
  main,
  rows,
  testId,
  hint,
}: {
  title: string
  main: string
  rows: string[]
  testId: string
  hint?: string
}) {
  return (
    <Card size="small" data-testid={testId} title={title}>
      <div style={{ fontSize: 24, fontWeight: 600, lineHeight: 1.3 }}>{main}</div>
      {rows.map((r, i) => (
        <div key={i} style={{ color: '#8c8c8c', fontSize: 12, marginTop: 2 }}>
          {r}
        </div>
      ))}
      {hint ? <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 6 }}>{hint}</div> : null}
    </Card>
  )
}

export function FeedbackMetricsTab() {
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [groupBy, setGroupBy] = useState<string | undefined>()
  const [category, setCategory] = useState('')
  const [applied, setApplied] = useState<FeedbackMetricsQuery>({})
  const [data, setData] = useState<FeedbackMetrics | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await feedbackMetricsApi.get(applied)
      setData(r)
    } catch (e: any) {
      let msg = e?.message || '请稍后再试'
      if (e?.status === 422 && (!msg || /status code 422/.test(msg))) {
        msg = '查询参数格式不正确（422）'
      }
      setError({ msg, status: e?.status })
      setData(null)
    } finally {
      setLoading(false)
    }
  }, [applied])
  useEffect(() => {
    void load()
  }, [load, tick])

  const query = () => {
    const q: FeedbackMetricsQuery = {}
    if (from.trim()) q.from = from.trim()
    if (to.trim()) q.to = to.trim()
    if (groupBy) q.group_by = groupBy
    if (category.trim()) q.category = category.trim()
    setApplied(q)
  }

  const seriesCols = useMemo<ColumnsType<{ bucket: string; values: Record<string, number> }>>(() => {
    const keys: string[] = []
    for (const s of data?.series || []) {
      for (const k of Object.keys(s.values || {})) {
        if (!keys.includes(k)) keys.push(k)
      }
    }
    return [
      { title: 'bucket', dataIndex: 'bucket', width: 180 },
      ...keys.map((k) => ({
        title: k,
        key: k,
        render: (_: unknown, r: { values: Record<string, number> }) => num(r.values?.[k] ?? 0),
      })),
    ]
  }, [data])

  if (error?.status === 403) {
    return (
      <div data-testid="feedback-metrics">
        <div data-testid="feedback-metrics-forbidden">
          <PageState
            kind="forbidden"
            text="没有权限查看反馈度量"
            hint="需要功能码 office.admin.feedback；请联系管理员。"
          />
        </div>
      </div>
    )
  }

  const cards = data?.cards || {}
  const adoption = cards.adoption_rate || {}
  const repeat = cards.repeat_error_rate || {}
  const mttr = cards.case_mttr || {}
  const triage = cards.time_to_triage || {}
  const sla = cards.sla_overdue_rate || {}
  const corr = cards.correction_publish_rate || {}
  const rollback = cards.rollback_rate || {}
  const gate = cards.eval_gate || {}
  const implicit = cards.implicit_quality || {}
  const counts = cards.counts || {}

  return (
    <div data-testid="feedback-metrics">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Input
            type="date"
            style={{ width: 170 }}
            aria-label="度量开始日期 from"
            value={from}
            onChange={(e) => setFrom(e.target.value)}
          />
          <Input
            type="date"
            style={{ width: 170 }}
            aria-label="度量结束日期 to"
            value={to}
            onChange={(e) => setTo(e.target.value)}
          />
          <span data-testid="feedback-metrics-groupby">
            <Select
              allowClear
              placeholder="group_by"
              style={{ width: 150 }}
              aria-label="度量分组"
              value={groupBy}
              onChange={(v) => setGroupBy(v)}
              options={[
                { value: 'day', label: 'day' },
                { value: 'channel', label: 'channel' },
                { value: 'category', label: 'category' },
                { value: 'target', label: 'target' },
              ]}
            />
          </span>
          <Input
            style={{ width: 140 }}
            placeholder="category（可选）"
            aria-label="度量 category"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
          />
          <Button type="primary" onClick={query} loading={loading}>
            查询
          </Button>
          <Button
            onClick={() => {
              setFrom('')
              setTo('')
              setGroupBy(undefined)
              setCategory('')
              setApplied({})
            }}
          >
            重置
          </Button>
          <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            实算指标：分母为 0 时显示 —；数据来自 office.feedback_event / feedback_case / correction_candidate / config_change。
          </Text>
        </Space>
      </Card>

      {error ? (
        <div data-testid="feedback-metrics-error">
          <PageState kind="error" text="反馈度量没加载出来" hint={error.msg} onRetry={() => void load()} />
        </div>
      ) : loading && !data ? (
        <PageState kind="loading" text="加载反馈度量…" />
      ) : data ? (
        <>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))',
              gap: 10,
            }}
          >
            <MetricCard
              testId="feedback-metric-adoption_rate"
              title="采纳率 adoption_rate"
              main={pct(adoption.value)}
              rows={[`useful=${num(adoption.useful)} · useless=${num(adoption.useless)}`]}
              hint="useful / (useful + useless)"
            />
            <MetricCard
              testId="feedback-metric-repeat_error_rate"
              title="重复错误率 repeat_error_rate"
              main={pct(repeat.value)}
              rows={[`repeated_cases=${num(repeat.repeated_cases)} · published_cases=${num(repeat.published_cases)}`]}
            />
            <MetricCard
              testId="feedback-metric-case_mttr"
              title="处理时长 case_mttr"
              main={`中位 ${hrs(mttr.median_hours)}`}
              rows={[`P90=${hrs(mttr.p90_hours)} · n=${num(mttr.n)}`, `by_priority=${JSON.stringify(mttr.by_priority || {})}`]}
            />
            <MetricCard
              testId="feedback-metric-time_to_triage"
              title="首次分诊 time_to_triage"
              main={`中位 ${hrs(triage.median_hours)}`}
              rows={[`P90=${hrs(triage.p90_hours)} · n=${num(triage.n)}`]}
            />
            <MetricCard
              testId="feedback-metric-sla_overdue_rate"
              title="SLA 超时率 sla_overdue_rate"
              main={pct(sla.value)}
              rows={[`overdue=${num(sla.overdue)} · open_cases=${num(sla.open_cases)}`]}
            />
            <MetricCard
              testId="feedback-metric-correction_publish_rate"
              title="纠错发布率 correction_publish_rate"
              main={pct(corr.value)}
              rows={[`published=${num(corr.published)} · submitted_or_later=${num(corr.submitted_or_later)} · total=${num(corr.total)}`]}
            />
            <MetricCard
              testId="feedback-metric-rollback_rate"
              title="回滚率 rollback_rate"
              main={pct(rollback.value)}
              rows={[`rolled_back=${num(rollback.rolled_back)} · published_base_changes=${num(rollback.published_base_changes)}`]}
            />
            <MetricCard
              testId="feedback-metric-eval_gate"
              title="评测门 eval_gate"
              main={`passed=${num(gate.passed)} / failed=${num(gate.failed)}`}
              rows={[`not_run=${num(gate.not_run)}`]}
            />
            <MetricCard
              testId="feedback-metric-implicit_quality"
              title="隐式质量 implicit_quality"
              main={`implicit_total=${num(implicit.implicit_total)}`}
              rows={[
                `tool_failure_rate=${pct(implicit.tool_failure_rate)} · no_result_rate=${pct(implicit.no_result_rate)}`,
                `reask_rate=${pct(implicit.reask_rate)} · rephrase_rate=${pct(implicit.rephrase_rate)}`,
                `draft_edit_rate=${pct(implicit.draft_edit_rate)} · repeat_question_rate=${pct(implicit.repeat_question_rate)}`,
                `copy_rate=${pct(implicit.copy_rate)} · adopt_rate=${pct(implicit.adopt_rate)}`,
                `by_signal=${JSON.stringify(implicit.by_signal || {})}`,
              ]}
            />
            <MetricCard
              testId="feedback-metric-counts"
              title="计数 counts"
              main={`处理单 ${num(counts.feedback_cases)}`}
              rows={[`feedback_events=${num(counts.feedback_events)} · explicit_events=${num(counts.explicit_events)}`]}
            />
          </div>

          <Card
            size="small"
            title={`分组序列 series（group_by=${data.group_by || '—'}，${data.series?.length ?? 0} 行）`}
            style={{ marginTop: 12 }}
            data-testid="feedback-metrics-series"
          >
            {!data.series || data.series.length === 0 ? (
              <Alert
                type="info"
                showIcon
                message={data.group_by ? '这个分组下没有数据' : '未选择 group_by，series 为空（可分组查看趋势）'}
              />
            ) : (
              <Table
                size="small"
                rowKey="bucket"
                columns={seriesCols}
                dataSource={data.series}
                pagination={false}
                scroll={{ x: 800 }}
              />
            )}
          </Card>
          <div style={{ marginTop: 8, color: '#8c8c8c', fontSize: 12 }} data-testid="feedback-metrics-range">
            range：from={data.range?.from || '—'} · to={data.range?.to || '—'} · category={data.category || '—'}
          </div>
        </>
      ) : null}
    </div>
  )
}
