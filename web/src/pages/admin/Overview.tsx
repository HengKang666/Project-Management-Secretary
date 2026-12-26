import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import type { ReactNode } from 'react'
import { Skeleton } from 'antd'
import {
  ApartmentOutlined,
  CheckCircleOutlined,
  ClockCircleOutlined,
  DatabaseOutlined,
  ExclamationCircleOutlined,
  FileSearchOutlined,
  FolderOutlined,
  FundOutlined,
  MessageOutlined,
  ReloadOutlined,
  RightOutlined,
  StopOutlined,
  SwapOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import {
  auditAdminApi,
  type AdminRunItem,
  type AdminSummary,
  type AuditItem,
} from '../../api/admin/audit'
import {
  accessPackagesApi,
  apiErrInfo,
  bizSystemsApi,
  errLine,
  fmtTime,
  type BizSystem,
  type PackageSummary,
} from '../../api/admin/packages'
import { metricAdminApi } from '../../api/admin/metrics'
import { ORG_NAME } from '../../theme/tokens'
import '../../styles/admin-console.css'

interface PanelErr {
  systems?: string
  packages?: string
  actions?: string
  runs?: string
  metrics?: string
}

interface NeedItem {
  key: string
  tone: 'amber' | 'pine'
  icon: ReactNode
  title: string
  sub: string
  href: string
  action: string
}

const statusOf = (status?: string): { cls: string; text: string } => {
  switch (String(status || '').toLowerCase()) {
    case 'success':
    case 'done':
      return { cls: 'green', text: '成功' }
    case 'failed':
      return { cls: 'danger', text: '失败' }
    case 'denied':
      return { cls: 'danger', text: '被拒绝' }
    case 'cancelled':
      return { cls: 'amber', text: '已取消' }
    case 'stopped':
      return { cls: 'amber', text: '已停止' }
    case 'running':
      return { cls: 'blue', text: '运行中' }
    default:
      return { cls: '', text: status || '—' }
  }
}

const systemState = (
  s: BizSystem,
  latest: PackageSummary | undefined
): { cls: string; text: string } => {
  if (!s.enabled || s.status === 'disabled') return { cls: 'amber', text: '已停用' }
  if (latest?.scan_status === 'failed') return { cls: 'danger', text: '扫描失败' }
  if (latest?.scan_status === 'pending') return { cls: 'blue', text: '扫描中' }
  if (!latest) return { cls: 'amber', text: '待接入' }
  if (latest.import_status === 'pending') return { cls: 'amber', text: '待确认接入' }
  if (latest.import_status === 'partial') return { cls: 'amber', text: '部分接入' }
  if (latest.import_status === 'imported') return { cls: 'green', text: '正常' }
  return { cls: 'amber', text: '待确认接入' }
}

const todayText = () => {
  const d = new Date()
  const w = ['日', '一', '二', '三', '四', '五', '六'][d.getDay()]
  return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日 星期${w}`
}

export default function AdminOverview() {
  const [summary, setSummary] = useState<AdminSummary | null>(null)
  const [systems, setSystems] = useState<BizSystem[]>([])
  const [pkgItems, setPkgItems] = useState<PackageSummary[]>([])
  const [actions, setActions] = useState<AuditItem[]>([])
  const [runs, setRuns] = useState<AdminRunItem[]>([])
  const [activeMetrics, setActiveMetrics] = useState<number | null>(null)
  const [panelErr, setPanelErr] = useState<PanelErr>({})

  const [loading, setLoading] = useState(true)
  const [forbidden, setForbidden] = useState(false)
  const [error, setError] = useState('')
  const [refreshKey, setRefreshKey] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    setForbidden(false)
    setPanelErr({})
    const results = await Promise.allSettled([
      auditAdminApi.summary(),
      bizSystemsApi.list({ limit: 100 }),
      accessPackagesApi.list({ limit: 100 }),
      auditAdminApi.audit({ source: 'action_run', limit: 6, offset: 0 }),
      auditAdminApi.runs({ limit: 6, offset: 0 }),
      metricAdminApi.list({ status: 'active', limit: 1, offset: 0 }),
    ])
    const [sm, sys, pkgs, acts, rns, am] = results
    if (sm.status === 'rejected') {
      const e: any = sm.reason
      if (e?.status === 403) setForbidden(true)
      else setError(errLine(apiErrInfo(e)))
      setLoading(false)
      return
    }
    setSummary(sm.value)
    const errs: PanelErr = {}
    if (sys.status === 'fulfilled') setSystems(sys.value.items ?? [])
    else errs.systems = errLine(apiErrInfo(sys.reason))
    if (pkgs.status === 'fulfilled') setPkgItems(pkgs.value.items ?? [])
    else errs.packages = errLine(apiErrInfo(pkgs.reason))
    if (acts.status === 'fulfilled') setActions(acts.value.items ?? [])
    else errs.actions = errLine(apiErrInfo(acts.reason))
    if (rns.status === 'fulfilled') setRuns(rns.value.items ?? [])
    else errs.runs = errLine(apiErrInfo(rns.reason))
    if (am.status === 'fulfilled') setActiveMetrics(am.value.total ?? 0)
    else errs.metrics = errLine(apiErrInfo(am.reason))
    setPanelErr(errs)
    setLoading(false)
  }, [])

  useEffect(() => {
    void load()
  }, [load, refreshKey])

  const latestBySystem = useMemo(() => {
    const out: Record<number, PackageSummary> = {}
    for (const p of pkgItems) {
      const cur = out[p.system_id]
      if (!cur || p.version_no > cur.version_no || (p.version_no === cur.version_no && p.id > cur.id)) {
        out[p.system_id] = p
      }
    }
    return out
  }, [pkgItems])

  const counts = summary?.counts ?? {}
  const health = summary?.health
  const gapOpen = summary?.gaps?.open ?? counts.config_gaps?.open ?? 0
  const unreconciled = summary?.unreconciled?.count ?? summary?.anomalies?.counts?.unreconciled ?? 0
  const alertUnread = summary?.alerts?.unread ?? 0
  const failedRuns = summary?.runs?.failed_last_24h ?? 0
  const feedbackCases = counts.feedback?.cases ?? 0
  const attentionSystems = systems.filter((s) => {
    const st = systemState(s, latestBySystem[s.id])
    return st.text !== '正常'
  })

  const needItems = useMemo<NeedItem[]>(() => {
    const out: NeedItem[] = []
    if (health && health.ok === false) {
      out.push({
        key: 'health',
        tone: 'amber',
        icon: <ExclamationCircleOutlined />,
        title: '平台健康检查未通过',
        sub: `缺失 ${(health.missing ?? []).length} 项${health.missing?.length ? `：${health.missing.slice(0, 3).join('、')}` : ''}`,
        href: '/admin/audit',
        action: '去查看',
      })
    }
    if (gapOpen > 0) {
      out.push({
        key: 'gaps',
        tone: 'amber',
        icon: <FileSearchOutlined />,
        title: `配置缺口 ${gapOpen} 个待处理`,
        sub: '未配置的指标 / 路由 / 数据集等查询留下的缺口',
        href: '/admin/audit',
        action: '去处理',
      })
    }
    if (unreconciled > 0) {
      out.push({
        key: 'unreconciled',
        tone: 'amber',
        icon: <SwapOutlined />,
        title: `未对账动作 ${unreconciled} 条`,
        sub: '执行结果需要到审计里核对',
        href: '/admin/audit',
        action: '去核对',
      })
    }
    if (alertUnread > 0) {
      out.push({
        key: 'alerts',
        tone: 'amber',
        icon: <ExclamationCircleOutlined />,
        title: `未读告警 ${alertUnread} 条`,
        sub: '动作失败 / 调用异常等告警',
        href: '/admin/audit',
        action: '去查看',
      })
    }
    if (failedRuns > 0) {
      out.push({
        key: 'failed-runs',
        tone: 'amber',
        icon: <ThunderboltOutlined />,
        title: `最近 24h 失败运行 ${failedRuns} 条`,
        sub: '可到审计的运行列表查看失败原因',
        href: '/admin/audit',
        action: '去查看',
      })
    }
    if (feedbackCases > 0) {
      out.push({
        key: 'feedback',
        tone: 'pine',
        icon: <MessageOutlined />,
        title: `反馈处理单 ${feedbackCases} 条`,
        sub: '反馈队列里的处理单',
        href: '/admin/feedback',
        action: '去处理',
      })
    }
    if (attentionSystems.length > 0) {
      out.push({
        key: 'systems',
        tone: 'pine',
        icon: <FolderOutlined />,
        title: `${attentionSystems.length} 个业务系统需要处理`,
        sub: '扫描失败 / 待确认接入 / 已停用',
        href: '/admin/systems',
        action: '去处理',
      })
    }
    return out
  }, [health, gapOpen, unreconciled, alertUnread, failedRuns, feedbackCases, attentionSystems.length])

  const head = (
    <div className="page-head">
      <div>
        <h1>运行概览</h1>
        <p className="page-sub">
          {todayText()} · {ORG_NAME} ·{' '}
          {health ? (health.ok ? '平台健康' : '平台健康需关注') : '加载中'} · 数据来自 admin summary / runs / audit / 业务系统
        </p>
      </div>
      <div className="page-actions">
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={() => setRefreshKey((k) => k + 1)}
          disabled={loading}
          data-testid="overview-refresh"
        >
          <ReloadOutlined /> {loading ? '刷新中…' : '刷新'}
        </button>
      </div>
    </div>
  )

  if (forbidden) {
    return (
      <div className="console-page" data-testid="admin-overview">
        {head}
        <section className="sheet" data-testid="overview-forbidden">
          <div className="empty">
            <div className="empty-mark">
              <StopOutlined style={{ fontSize: 34 }} />
            </div>
            <h3>没有权限查看运行概览</h3>
            <p>需要管理员身份（功能码 office.admin.config）；请联系管理员授权后再访问。</p>
          </div>
        </section>
      </div>
    )
  }

  if (error) {
    return (
      <div className="console-page" data-testid="admin-overview">
        {head}
        <section className="sheet" data-testid="overview-error">
          <div className="empty">
            <div className="empty-mark">
              <ExclamationCircleOutlined style={{ fontSize: 34 }} />
            </div>
            <h3>运行概览没加载出来</h3>
            <p>{error}</p>
            <div className="empty-actions">
              <button type="button" className="btn btn-secondary" onClick={() => setRefreshKey((k) => k + 1)}>
                重试
              </button>
            </div>
          </div>
        </section>
      </div>
    )
  }

  if (loading && !summary) {
    return (
      <div className="console-page" data-testid="admin-overview">
        {head}
        <section className="sheet" style={{ padding: 28 }} data-testid="overview-loading">
          <Skeleton active paragraph={{ rows: 8 }} />
        </section>
      </div>
    )
  }

  const metricsTotal = counts.metrics?.total
  const datasetsTotal = counts.datasets?.total
  const enabledSystems = systems.filter((s) => !!s.enabled).length
  const needSummary =
    needItems.length === 0
      ? '没有待处理项'
      : `配置缺口 ${gapOpen} · 未对账 ${unreconciled} · 告警 ${alertUnread} · 失败运行 ${failedRuns}`

  return (
    <div className="console-page" data-testid="admin-overview">
      {head}

      {(panelErr.systems || panelErr.packages || panelErr.actions || panelErr.runs || panelErr.metrics) && (
        <div className="callout amber mb-4" data-testid="overview-warnings">
          <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          <div>
            部分内容没加载出来：
            {[
              panelErr.systems ? `业务系统（${panelErr.systems}）` : '',
              panelErr.packages ? `接入包（${panelErr.packages}）` : '',
              panelErr.actions ? `最近动作（${panelErr.actions}）` : '',
              panelErr.runs ? `最近运行（${panelErr.runs}）` : '',
              panelErr.metrics ? `生效指标数（${panelErr.metrics}）` : '',
            ]
              .filter(Boolean)
              .join('；')}
            。可点右上角「刷新」重试。
          </div>
        </div>
      )}

      <div className="stat-strip" data-testid="overview-stats">
        <div className="stat-cell" data-testid="overview-stat-systems">
          <div className="lab">业务系统</div>
          <div className="val">
            {systems.length}
            <small>个</small>
          </div>
          <div className="sub">
            {enabledSystems} 个启用 · {attentionSystems.length} 个需关注
          </div>
        </div>
        <div className="stat-cell" data-testid="overview-stat-metrics">
          <div className="lab">生效指标口径</div>
          <div className="val">
            {activeMetrics === null ? '—' : activeMetrics}
            <small>个</small>
          </div>
          <div className="sub">
            共 {metricsTotal ?? '—'} 条（含草稿/退役） · 数据集 {datasetsTotal ?? '—'}
          </div>
        </div>
        <div className="stat-cell" data-testid="overview-stat-need">
          <div className="lab">需要你处理</div>
          <div className="val" style={{ color: needItems.length ? 'var(--amber)' : undefined }}>
            {needItems.length}
            <small>项</small>
          </div>
          <div className="sub">{needSummary}</div>
        </div>
        <div className="stat-cell" data-testid="overview-stat-runs">
          <div className="lab">最近 24h 运行</div>
          <div className="val">
            {summary?.runs?.last_24h ?? '—'}
            <small>次</small>
          </div>
          <div className="sub">
            失败 {summary?.runs?.failed_last_24h ?? 0} · 累计 {summary?.runs?.total ?? '—'}
          </div>
        </div>
      </div>

      <div className="dash-grid">
        <div className="stack">
          <section className="panel" data-testid="overview-systems">
            <div className="panel-head">
              <h3>业务系统健康</h3>
              <Link className="btn-link" to="/admin/systems">
                全部业务系统 <RightOutlined />
              </Link>
            </div>
            <div className="panel-body panel-list">
              {panelErr.systems ? (
                <div className="overview-empty">
                  <ExclamationCircleOutlined /> 业务系统没加载出来：{panelErr.systems}
                </div>
              ) : systems.length === 0 ? (
                <div className="overview-empty" data-testid="overview-systems-empty">
                  <DatabaseOutlined /> 还没有接入业务系统。
                  <Link className="btn-link" to="/admin/systems/new">
                    去接入 <RightOutlined />
                  </Link>
                </div>
              ) : (
                systems.slice(0, 6).map((s) => {
                  const latest = latestBySystem[s.id]
                  const st = systemState(s, latest)
                  return (
                    <div className="row" key={s.id}>
                      <span className={`row-ico${st.cls === 'amber' ? ' amber' : ''}`}>
                        <FolderOutlined />
                      </span>
                      <div className="row-body">
                        <div className="row-title">{s.name || s.code}</div>
                        <div className="row-sub">
                          {s.code} · 数据集 {s.dataset_count ?? 0} · 指标 {s.metric_count ?? 0} · 事项{' '}
                          {s.case_count ?? 0}
                        </div>
                      </div>
                      <div className="row-side">{latest?.scanned_at ? fmtTime(latest.scanned_at) : '—'}</div>
                      <span className={`status ${st.cls}`}>
                        <span className="dot" />
                        {st.text}
                      </span>
                    </div>
                  )
                })
              )}
              {systems.length > 6 && (
                <div className="t-sub" style={{ paddingTop: 10 }}>
                  还有 {systems.length - 6} 个系统，去「全部业务系统」查看。
                </div>
              )}
            </div>
          </section>

          <section className="panel" data-testid="overview-actions">
            <div className="panel-head">
              <h3>最近写操作</h3>
              <Link className="btn-link" to="/admin/audit">
                审计 <RightOutlined />
              </Link>
            </div>
            <div className="panel-body panel-list">
              {panelErr.actions ? (
                <div className="overview-empty">
                  <ExclamationCircleOutlined /> 最近动作没加载出来：{panelErr.actions}
                </div>
              ) : actions.length === 0 ? (
                <div className="overview-empty" data-testid="overview-actions-empty">
                  <ClockCircleOutlined /> 还没有动作执行记录。
                </div>
              ) : (
                actions.map((a) => {
                  const st = statusOf(a.status)
                  return (
                    <div className="row" key={`${a.source}-${a.id}`}>
                      <span className="row-ico">
                        <SwapOutlined />
                      </span>
                      <div className="row-body">
                        <div className="row-title">{a.action || '动作执行'}</div>
                        <div className="row-sub">
                          {a.actor || '—'}
                          {a.object_name ? ` · ${a.object_name}` : ''}
                          {typeof a.http_status === 'number' ? ` · HTTP ${a.http_status}` : ''}
                        </div>
                      </div>
                      <div className="row-side mono">{fmtTime(a.at)}</div>
                      <span className={`status ${st.cls}`}>
                        <span className="dot" />
                        {st.text}
                      </span>
                    </div>
                  )
                })
              )}
              {actions.length > 0 && (
                <div className="t-sub" style={{ paddingTop: 10 }}>
                  来自 action_run（含读/写动作执行）；完整记录见审计。
                </div>
              )}
            </div>
          </section>
        </div>

        <div className="stack">
          <section className="panel" data-testid="overview-needs">
            <div className="panel-head">
              <h3>需要你处理</h3>
              <span className={`tag ${needItems.length ? 'amber' : 'line'}`}>{needItems.length} 项</span>
            </div>
            <div className="panel-body">
              {needItems.length === 0 ? (
                <div className="overview-empty" data-testid="overview-needs-empty">
                  <CheckCircleOutlined /> 目前没有需要你处理的事项。
                </div>
              ) : (
                needItems.map((it) => (
                  <div className="need-item" key={it.key} data-testid={`overview-need-${it.key}`}>
                    <span className={`need-ico ${it.tone}`}>{it.icon}</span>
                    <div>
                      <div className="t">{it.title}</div>
                      <div className="s">{it.sub}</div>
                    </div>
                    <Link className="btn-link" to={it.href}>
                      {it.action}
                    </Link>
                  </div>
                ))
              )}
            </div>
          </section>

          <section className="panel" data-testid="overview-runs">
            <div className="panel-head">
              <h3>最近运行</h3>
              <Link className="btn-link" to="/admin/audit">
                全部运行 <RightOutlined />
              </Link>
            </div>
            <div className="panel-body panel-list">
              {panelErr.runs ? (
                <div className="overview-empty">
                  <ExclamationCircleOutlined /> 最近运行没加载出来：{panelErr.runs}
                </div>
              ) : runs.length === 0 ? (
                <div className="overview-empty" data-testid="overview-runs-empty">
                  <MessageOutlined /> 还没有运行记录。
                </div>
              ) : (
                runs.map((r) => {
                  const st = statusOf(r.status)
                  const intent = r.intent_code || r.route?.intent_code || r.route?.module || '未识别意图'
                  return (
                    <div className="row" key={r.id}>
                      <span className="row-ico">
                        <ApartmentOutlined />
                      </span>
                      <div className="row-body">
                        <div className="row-title">{intent}</div>
                        <div className="row-sub">
                          {r.user_login || '—'}
                          {typeof r.ms === 'number' ? ` · ${r.ms} ms` : ''}
                          {typeof r.citations_count === 'number' ? ` · 引用 ${r.citations_count}` : ''}
                        </div>
                      </div>
                      <div className="row-side mono">{fmtTime(r.created_at)}</div>
                      <span className={`status ${st.cls}`}>
                        <span className="dot" />
                        {st.text}
                      </span>
                    </div>
                  )
                })
              )}
            </div>
          </section>
        </div>
      </div>

      {health && (
        <div
          className={`callout ${health.ok ? 'pine' : 'danger'} mt-5`}
          data-testid="overview-health"
        >
          {health.ok ? (
            <CheckCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          ) : (
            <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          )}
          <div>
            平台健康：{health.ok ? '正常' : '需关注'} · office schema {health.tables ?? '—'}/
            {health.expected ?? '—'} 张表
            {health.missing?.length ? ` · 缺失 ${health.missing.join('、')}` : ' · 无缺失表'} · 功能授权{' '}
            {health.function_grants ?? '—'}
            {summary?.generated_at ? ` · 数据时间 ${fmtTime(summary.generated_at)}` : ''}
          </div>
        </div>
      )}
    </div>
  )
}
