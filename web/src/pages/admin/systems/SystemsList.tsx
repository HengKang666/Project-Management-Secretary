import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { App, Drawer, Modal, Skeleton, Switch } from 'antd'
import {
  ApiOutlined,
  DatabaseOutlined,
  ExclamationCircleOutlined,
  EyeOutlined,
  InfoCircleOutlined,
  PlusOutlined,
  ReloadOutlined,
  StopOutlined,
} from '@ant-design/icons'
import {
  accessPackagesApi,
  apiErrInfo,
  bizSystemsApi,
  CONNECTION_TYPE_LABEL,
  errLine,
  fmtTime,
  IMPORT_STATUS_LABEL,
  SCAN_STATUS_LABEL,
  SYSTEM_STATUS_LABEL,
  type ApiErrInfo,
  type BizSystem,
  type BizSystemDetail,
  type PackageDetail,
  type PackageSummary,
} from '../../../api/admin/packages'

type RowStatus = { cls: string; text: string }

const ITEM_TYPE_LABEL: Record<string, string> = {
  source: '数据源',
  dataset: '数据集',
  metric: '指标',
  rule: '规则',
  case: '事项',
  api: '接口',
  doc: '文档',
}

const rowStatus = (s: BizSystem, latest: PackageSummary | undefined, scanning: boolean): RowStatus => {
  if (!s.enabled || s.status === 'disabled') return { cls: 'amber', text: '已停用' }
  if (scanning || latest?.scan_status === 'pending') return { cls: 'blue', text: '扫描中' }
  if (latest?.scan_status === 'failed') return { cls: 'danger', text: '扫描失败' }
  if (latest?.import_status === 'imported') return { cls: 'green', text: '已接入' }
  if (latest?.import_status === 'partial') return { cls: 'amber', text: '部分接入' }
  if (latest?.import_status === 'pending' && latest?.scan_status === 'done') return { cls: 'amber', text: '待确认接入' }
  if (s.status === 'active') return { cls: 'green', text: '已接入' }
  return { cls: 'amber', text: SYSTEM_STATUS_LABEL[s.status] ?? (s.status || '草稿') }
}

export default function SystemsList() {
  const navigate = useNavigate()
  const { message } = App.useApp()

  const [systems, setSystems] = useState<BizSystem[]>([])
  const [total, setTotal] = useState(0)
  const [latestBySystem, setLatestBySystem] = useState<Record<number, PackageSummary>>({})
  const [pkgDetails, setPkgDetails] = useState<Record<number, PackageDetail>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiErrInfo | null>(null)
  const [forbidden, setForbidden] = useState(false)
  const [packagesWarning, setPackagesWarning] = useState('')
  const [scanningIds, setScanningIds] = useState<number[]>([])
  const [toggleTarget, setToggleTarget] = useState<BizSystem | null>(null)
  const [toggleBusy, setToggleBusy] = useState<number | null>(null)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<BizSystemDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<ApiErrInfo | null>(null)
  const [detailForId, setDetailForId] = useState<number | null>(null)

  const load = useCallback(async (opts?: { silent?: boolean }) => {
    if (!opts?.silent) setLoading(true)
    setError(null)
    setForbidden(false)
    setPackagesWarning('')
    try {
      const [sysRes, pkgRes] = await Promise.allSettled([
        bizSystemsApi.list({ limit: 100 }),
        accessPackagesApi.list({ limit: 100 }),
      ])
      if (sysRes.status === 'rejected') throw sysRes.reason
      const items = sysRes.value.items ?? []

      let latest: Record<number, PackageSummary> = {}
      if (pkgRes.status === 'fulfilled') {
        for (const p of pkgRes.value.items ?? []) {
          const cur = latest[p.system_id]
          if (!cur || p.version_no > cur.version_no || (p.version_no === cur.version_no && p.id > cur.id)) {
            latest[p.system_id] = p
          }
        }
      } else {
        setPackagesWarning(`接入包版本没加载出来：${errLine(apiErrInfo(pkgRes.reason))}`)
      }

      const details: Record<number, PackageDetail> = {}
      await Promise.all(
        items.map(async (s) => {
          const pid = s.current_package_id ?? latest[s.id]?.id
          if (!pid) return
          try {
            details[s.id] = await accessPackagesApi.get(Number(pid))
          } catch {
            /* 单个版本详情失败不影响列表；类型列显示 — */
          }
        })
      )
      // 等连接类型一起就绪再上屏，避免列表先显示“无连接”再跳成类型标签
      setLatestBySystem(latest)
      setPkgDetails(details)
      setSystems(items)
      setTotal(sysRes.value.total ?? items.length)
    } catch (e) {
      const info = apiErrInfo(e)
      if (info.status === 403) setForbidden(true)
      else setError(info)
    } finally {
      if (!opts?.silent) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const stats = useMemo(() => {
    const enabled = systems.filter((s) => !!s.enabled).length
    const datasets = systems.reduce((n, s) => n + Number(s.dataset_count ?? 0), 0)
    const metrics = systems.reduce((n, s) => n + Number(s.metric_count ?? 0), 0)
    const cases = systems.reduce((n, s) => n + Number(s.case_count ?? 0), 0)
    const need = systems.filter((s) => {
      const l = latestBySystem[s.id]
      return (
        !!s.enabled &&
        (!l || l.scan_status !== 'done' || l.import_status === 'pending' || l.import_status === 'partial')
      )
    }).length
    return { enabled, datasets, metrics, cases, need }
  }, [systems, latestBySystem])

  const rescan = async (s: BizSystem) => {
    const pid = s.current_package_id ?? latestBySystem[s.id]?.id
    if (!pid) {
      message.warning('该系统还没有接入包版本，请先接入新系统')
      return
    }
    setScanningIds((prev) => (prev.includes(s.id) ? prev : [...prev, s.id]))
    try {
      const r = await accessPackagesApi.scan(Number(pid))
      const report = r.scan_result ?? {}
      if (report.ok) {
        const sm = report.summary ?? {}
        message.success(`扫描通过：${sm.tables ?? 0} 张表 / ${sm.metrics ?? 0} 个指标`)
      } else {
        message.error(`扫描有错误：${(report.errors ?? [])[0] || '请到编辑接入包查看扫描报告'}`)
      }
      await load({ silent: true })
    } catch (e) {
      message.error(errLine(apiErrInfo(e)))
    } finally {
      setScanningIds((prev) => prev.filter((id) => id !== s.id))
    }
  }

  const confirmToggle = async () => {
    if (!toggleTarget) return
    const s = toggleTarget
    const next = !s.enabled
    setToggleBusy(s.id)
    try {
      await bizSystemsApi.patch(s.id, next
        ? { enabled: true, ...(s.status === 'disabled' ? { status: 'active' } : {}) }
        : { enabled: false })
      message.success(next ? `已启用「${s.name}」` : `已停用「${s.name}」`)
      setToggleTarget(null)
      await load({ silent: true })
    } catch (e) {
      message.error(errLine(apiErrInfo(e)))
    } finally {
      setToggleBusy(null)
    }
  }

  const openDetail = async (s: BizSystem) => {
    setDetailOpen(true)
    setDetailForId(s.id)
    setDetail(null)
    setDetailError(null)
    setDetailLoading(true)
    try {
      setDetail(await bizSystemsApi.get(s.id))
    } catch (e) {
      setDetailError(apiErrInfo(e))
    } finally {
      setDetailLoading(false)
    }
  }

  const head = (
    <div className="page-head">
      <div>
        <h1>业务系统</h1>
        <p className="page-sub">
          {systems.length
            ? `${stats.enabled} 个启用 · 共 ${total} 个业务系统。秘书回答时会标注来源系统。`
            : '接入你的业务系统和数据，秘书才能按你单位的规则查数、办事。'}
        </p>
      </div>
      <div className="page-actions">
        <Link className="btn btn-primary" to="/admin/systems/new" data-testid="systems-add">
          <PlusOutlined /> 接入新系统
        </Link>
      </div>
    </div>
  )

  let body: React.ReactNode
  if (forbidden) {
    body = (
      <section className="sheet" data-testid="systems-forbidden">
        <div className="empty">
          <div className="empty-mark">
            <StopOutlined style={{ fontSize: 34 }} />
          </div>
          <h3>没有权限查看业务系统</h3>
          <p>需要功能码 office.admin.config；请联系管理员授权后再访问。</p>
        </div>
      </section>
    )
  } else if (error) {
    body = (
      <section className="sheet" data-testid="systems-error">
        <div className="empty">
          <div className="empty-mark">
            <ExclamationCircleOutlined style={{ fontSize: 34 }} />
          </div>
          <h3>业务系统没加载出来</h3>
          <p>{errLine(error)}</p>
          <div className="empty-actions">
            <button type="button" className="btn btn-secondary" onClick={() => void load()}>
              重试
            </button>
          </div>
        </div>
      </section>
    )
  } else if (loading && systems.length === 0) {
    body = (
      <section className="sheet" style={{ padding: 28 }} data-testid="systems-loading">
        <Skeleton active paragraph={{ rows: 5 }} />
      </section>
    )
  } else if (systems.length === 0) {
    body = (
      <section className="sheet sys-empty" data-testid="systems-empty">
        <div className="empty">
          <div className="empty-mark">
            <DatabaseOutlined style={{ fontSize: 34 }} />
          </div>
          <h3>还没有接入业务系统</h3>
          <p>
            上传一份《接入包》，平台会先扫描、测试连通、读出接口和表，确认后才接入。扫描和接入都不会改动业务数据。
          </p>
          <div className="empty-actions">
            <Link className="btn btn-primary" to="/admin/systems/new">
              <PlusOutlined /> 接入新系统
            </Link>
          </div>
          <p className="help mt-4" style={{ marginBottom: 0 }}>
            接入包模板：<span className="mono">docs/06-口径与数据/2026-12-23-业务系统接入包模板.yaml</span>
          </p>
        </div>
        <div className="flow-hint">
          <span>
            <span className="n">1</span> 准备接入包
          </span>
          <span>›</span>
          <span>
            <span className="n">2</span> 上传并扫描
          </span>
          <span>›</span>
          <span>
            <span className="n">3</span> 核对并确认
          </span>
          <span>›</span>
          <span>
            <span className="n">4</span> 开始查数和办事
          </span>
        </div>
      </section>
    )
  } else {
    body = (
      <>
        <div className="stat-strip mb-5" data-testid="systems-stats">
          <div className="stat-cell">
            <div className="lab">已接入系统</div>
            <div className="val">{systems.length}</div>
            <div className="sub">{stats.enabled} 个启用</div>
          </div>
          <div className="stat-cell">
            <div className="lab">数据集 / 指标</div>
            <div className="val">
              {stats.datasets}
              <small>/</small>
              {stats.metrics}
            </div>
            <div className="sub">来自已导入的接入包</div>
          </div>
          <div className="stat-cell">
            <div className="lab">事项</div>
            <div className="val">{stats.cases}</div>
            <div className="sub">已挂到业务系统的事项</div>
          </div>
          <div className="stat-cell">
            <div className="lab">需要处理</div>
            <div className="val" style={{ color: stats.need ? 'var(--amber)' : undefined }}>
              {stats.need}
            </div>
            <div className="sub">{stats.need ? '扫描失败 / 未确认接入 / 部分接入' : '没有待处理项'}</div>
          </div>
        </div>

        <section className="sheet">
          <table className="table" data-testid="systems-table">
            <thead>
              <tr>
                <th>系统</th>
                <th>类型</th>
                <th>内容</th>
                <th>最近扫描</th>
                <th>状态</th>
                <th>启停</th>
                <th style={{ textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {systems.map((s) => {
                const latest = latestBySystem[s.id]
                const scanning = scanningIds.includes(s.id)
                const rs = rowStatus(s, latest, scanning)
                const conns = pkgDetails[s.id]?.parsed?.connections ?? []
                const types = Array.from(new Set(conns.map((c) => c.type).filter(Boolean)))
                return (
                  <tr key={s.id} data-testid={`system-row-${s.code}`} data-code={s.code}>
                    <td>
                      <div className="t-main">{s.name}</div>
                      <div className="t-sub mono">
                        {s.code}
                        {s.env ? ` · ${s.env}` : ''} · 负责人 {s.owner_login || '—'}
                      </div>
                    </td>
                    <td>
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {types.length ? (
                          types.map((t) => (
                            <span className="tag line" key={t}>
                              {CONNECTION_TYPE_LABEL[t] ?? t}
                            </span>
                          ))
                        ) : (
                          <span className="t-sub">—</span>
                        )}
                        {conns.length === 0 && latest ? <span className="t-sub">（无连接）</span> : null}
                      </div>
                    </td>
                    <td>
                      <div className="tnum">
                        数据集 {s.dataset_count ?? 0} · 指标 {s.metric_count ?? 0} · 事项 {s.case_count ?? 0}
                      </div>
                      <div className="t-sub">
                        接口 {s.api_count ?? 0} · 规则 {s.rule_count ?? 0}
                      </div>
                    </td>
                    <td>
                      <div className="tnum">{latest?.scanned_at ? fmtTime(latest.scanned_at) : latest ? `v${latest.version_no}` : '—'}</div>
                      <div className="t-sub">
                        {[
                          latest ? `v${latest.version_no}` : '',
                          latest?.scan_status ? SCAN_STATUS_LABEL[latest.scan_status] ?? latest.scan_status : '',
                          latest?.import_status ? IMPORT_STATUS_LABEL[latest.import_status] ?? latest.import_status : '',
                        ]
                          .filter(Boolean)
                          .join(' · ') || '—'}
                      </div>
                    </td>
                    <td>
                      <span className={`status ${rs.cls}`}>
                        <span className="dot" />
                        {rs.text}
                      </span>
                    </td>
                    <td>
                      <Switch
                        size="small"
                        checked={!!s.enabled}
                        loading={toggleBusy === s.id}
                        onChange={() => setToggleTarget(s)}
                        aria-label={`启用状态 ${s.name}`}
                        data-testid={`system-switch-${s.code}`}
                      />
                    </td>
                    <td>
                      <div className="t-actions" style={{ justifyContent: 'flex-end' }}>
                        <button
                          type="button"
                          className="btn-link"
                          data-testid={`system-edit-${s.code}`}
                          onClick={() => navigate(`/admin/systems/${encodeURIComponent(s.code)}/package`)}
                        >
                          <ApiOutlined style={{ fontSize: 13 }} /> 编辑接入包
                        </button>
                        <button
                          type="button"
                          className="btn-link"
                          style={{ opacity: scanning ? 0.5 : 1 }}
                          disabled={scanning}
                          data-testid={`system-rescan-${s.code}`}
                          onClick={() => void rescan(s)}
                        >
                          <ReloadOutlined style={{ fontSize: 13 }} /> {scanning ? '扫描中…' : '重新扫描'}
                        </button>
                        <button
                          type="button"
                          className="btn-link"
                          data-testid={`system-view-${s.code}`}
                          onClick={() => void openDetail(s)}
                        >
                          <EyeOutlined style={{ fontSize: 13 }} /> 查看
                        </button>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <div className="ledger-foot">
            <span>接入包版本与扫描记录都会保留，可回看。</span>
            <span>{total > systems.length ? `共 ${total} 条，显示 ${systems.length} 条` : ''}</span>
          </div>
        </section>
        <div className="callout pine mt-5">
          <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          <div>
            重新扫描不会改已有数据与事项；只有点「确认接入」才会新增版本。指标与事项都挂在系统下，回答会标注来源系统。
          </div>
        </div>
      </>
    )
  }

  return (
    <div className="console-page systems-page" data-testid="systems-list-page">
      {head}
      {packagesWarning && (
        <div className="callout amber mb-4" data-testid="systems-packages-warning">
          <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          <div>{packagesWarning}</div>
        </div>
      )}
      {body}

      <Modal
        open={!!toggleTarget}
        title={toggleTarget?.enabled ? '停用业务系统' : '启用业务系统'}
        onCancel={() => (toggleBusy ? undefined : setToggleTarget(null))}
        onOk={() => void confirmToggle()}
        confirmLoading={!!toggleBusy}
        okText={toggleTarget?.enabled ? '停用系统' : '启用系统'}
        cancelText="取消"
        okButtonProps={toggleTarget?.enabled ? { danger: true } : undefined}
        data-testid="system-toggle-modal"
      >
        <p style={{ margin: 0, lineHeight: 1.8 }}>
          {toggleTarget?.enabled
            ? `停用「${toggleTarget?.name}」后，秘书不会再把该系统的数据与事项作为已接入来源；已生成的数据集、指标和事务不会被删除，可随时重新启用。`
            : `启用「${toggleTarget?.name}」后恢复可用；已接入的配置不受影响。`}
        </p>
      </Modal>

      <Drawer
        open={detailOpen}
        width={560}
        title="系统详情"
        onClose={() => setDetailOpen(false)}
        destroyOnClose
      >
        <div data-testid="system-detail">
          {detailLoading && <Skeleton active paragraph={{ rows: 5 }} />}
          {!detailLoading && detailError && (
            <div className="callout danger" data-testid="system-detail-error">
              <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
              <div>
                <div>系统详情没加载出来：{errLine(detailError)}</div>
                <button
                  type="button"
                  className="btn btn-secondary mt-3"
                  onClick={() => {
                    if (!detailForId) return
                    const s = systems.find((x) => x.id === detailForId)
                    if (s) void openDetail(s)
                  }}
                >
                  重试
                </button>
              </div>
            </div>
          )}
          {!detailLoading && detail && (
            <>
              <div className="section-head">
                <div>
                  <div className="section-title">{detail.name}</div>
                  <div className="section-sub mono">{detail.code}</div>
                </div>
                <span className={`tag ${detail.enabled ? 'green' : 'amber'}`}>
                  {detail.enabled ? SYSTEM_STATUS_LABEL[detail.status] ?? detail.status : '已停用'}
                </span>
              </div>
              <div className="conn-card" style={{ marginBottom: 14 }}>
                <div className="conn-head">
                  <span className="conn-name">基础信息</span>
                </div>
                <div className="conn-grid">
                  <div className="field">
                    <span className="label">负责人</span>
                    <input className="input" value={detail.owner_login || '—'} readOnly />
                  </div>
                  <div className="field">
                    <span className="label">环境</span>
                    <input className="input" value={detail.env || '—'} readOnly />
                  </div>
                  <div className="field" style={{ gridColumn: '1 / -1' }}>
                    <span className="label">说明</span>
                    <input className="input" value={detail.description || '—'} readOnly />
                  </div>
                  <div className="field">
                    <span className="label">创建时间</span>
                    <input className="input" value={fmtTime(detail.created_at)} readOnly />
                  </div>
                  <div className="field">
                    <span className="label">更新时间</span>
                    <input className="input" value={fmtTime(detail.updated_at)} readOnly />
                  </div>
                </div>
              </div>

              <div className="pkg-stats mb-4">
                <div>
                  <div className="k">数据集</div>
                  <div className="v">{(detail.items?.dataset ?? []).length}</div>
                </div>
                <div>
                  <div className="k">指标</div>
                  <div className="v">{(detail.items?.metric ?? []).length}</div>
                </div>
                <div>
                  <div className="k">事项</div>
                  <div className="v">{(detail.items?.case ?? []).length}</div>
                </div>
                <div>
                  <div className="k">接口</div>
                  <div className="v">{(detail.items?.api ?? []).length}</div>
                </div>
                <div>
                  <div className="k">规则</div>
                  <div className="v">{(detail.items?.rule ?? []).length}</div>
                </div>
              </div>

              <div className="section-head" style={{ marginBottom: 6 }}>
                <div className="section-title">接入包版本</div>
              </div>
              {(detail.packages ?? []).length ? (
                <table className="table compact" data-testid="system-detail-versions">
                  <thead>
                    <tr>
                      <th>版本</th>
                      <th>扫描</th>
                      <th>接入</th>
                      <th>时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(detail.packages ?? []).map((p) => (
                      <tr key={p.id}>
                        <td className="mono">v{p.version_no}</td>
                        <td>{SCAN_STATUS_LABEL[p.scan_status] ?? p.scan_status}</td>
                        <td>{IMPORT_STATUS_LABEL[p.import_status] ?? p.import_status}</td>
                        <td>{fmtTime(p.scanned_at ?? p.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="help">还没有接入包版本。</p>
              )}

              <div className="section-head" style={{ margin: '18px 0 6px' }}>
                <div className="section-title">已挂关联项</div>
              </div>
              {Object.keys(detail.items ?? {}).length ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {Object.entries(detail.items ?? {}).map(([k, list]) => (
                    <div key={k}>
                      <span className="label">
                        {ITEM_TYPE_LABEL[k] ?? k}（{(list ?? []).length}）
                      </span>
                      <div className="t-sub mono" style={{ marginTop: 2, wordBreak: 'break-all' }}>
                        {(list ?? []).map((it) => it.item_key).join('、') || '—'}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="help">该系统还没有挂关联项；确认接入接入包后会出现在这里。</p>
              )}

              <div className="mt-5">
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    setDetailOpen(false)
                    navigate(`/admin/systems/${encodeURIComponent(detail.code)}/package`)
                  }}
                >
                  编辑接入包
                </button>
              </div>
            </>
          )}
        </div>
      </Drawer>
    </div>
  )
}
