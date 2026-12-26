import { Fragment, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { App, Modal } from 'antd'
import {
  CheckCircleOutlined,
  CheckOutlined,
  ExclamationCircleOutlined,
  FileExcelOutlined,
  FileTextOutlined,
  InfoCircleOutlined,
  LeftOutlined,
  LockOutlined,
  ReloadOutlined,
  SearchOutlined,
  UploadOutlined,
} from '@ant-design/icons'
import {
  accessPackagesApi,
  apiErrInfo,
  CONNECTION_TYPE_LABEL,
  errLine,
  type ApiErrInfo,
  type ImportResult,
  type PackageDetail,
  type ScanReport,
} from '../../../api/admin/packages'

type Step = 1 | 2 | 3

const fmtSize = (n: number) => {
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

const ErrCallout = ({ label, err, testid }: { label: string; err: ApiErrInfo; testid?: string }) => (
  <div className="callout danger mt-4" data-testid={testid}>
    <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
    <div>
      <div>
        <b>{label}：</b>
        {err.message}
        {err.code ? `（${err.code}）` : ''}
      </div>
      {err.errors.length > 0 && (
        <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
          {err.errors.map((x, i) => (
            <li key={i}>{x}</li>
          ))}
        </ul>
      )}
    </div>
  </div>
)

export default function Onboarding() {
  const navigate = useNavigate()
  const { message } = App.useApp()
  const mainInputRef = useRef<HTMLInputElement>(null)
  const attInputRef = useRef<HTMLInputElement>(null)

  const [step, setStep] = useState<Step>(1)
  const [file, setFile] = useState<File | null>(null)
  const [content, setContent] = useState('')
  const [fileFormat, setFileFormat] = useState<'yaml' | 'json'>('yaml')
  const [fileErr, setFileErr] = useState('')
  const [attachment, setAttachment] = useState<{ filename: string; content_base64: string; size: number } | null>(
    null
  )
  const [attErr, setAttErr] = useState('')

  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<ApiErrInfo | null>(null)

  const [pkg, setPkg] = useState<PackageDetail | null>(null)
  const [cred, setCred] = useState<Record<string, string>>({})
  const [credSaving, setCredSaving] = useState(false)
  const [credErr, setCredErr] = useState<ApiErrInfo | null>(null)
  const [scanning, setScanning] = useState(false)
  const [scanError, setScanError] = useState<ApiErrInfo | null>(null)

  const [importing, setImporting] = useState(false)
  const [importError, setImportError] = useState<ApiErrInfo | null>(null)
  const [importResult, setImportResult] = useState<ImportResult | null>(null)
  const [confirmOpen, setConfirmOpen] = useState(false)

  const pickMain = async (f: File) => {
    setFileErr('')
    setUploadError(null)
    const ok = /\.(ya?ml|json)$/i.test(f.name)
    if (!ok) {
      setFileErr('只支持 .yaml / .yml / .json 接入包文件')
      return
    }
    let text = ''
    try {
      text = await f.text()
    } catch {
      setFileErr('文件读取失败，请重新选择')
      return
    }
    if (!text.trim()) {
      setFileErr('文件内容为空，请检查后再选')
      return
    }
    setFile(f)
    setContent(text)
    setFileFormat(/\.json$/i.test(f.name) ? 'json' : 'yaml')
    setUploadError(null)
  }

  const pickAttachment = async (f: File) => {
    setAttErr('')
    if (!/\.(xlsx|xlsm)$/i.test(f.name)) {
      setAttErr('Excel 口径表只支持 .xlsx / .xlsm')
      return
    }
    if (f.size > 5 * 1024 * 1024) {
      setAttErr(`Excel 口径表不能超过 5MB（当前 ${fmtSize(f.size)}）`)
      return
    }
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const fr = new FileReader()
        fr.onload = () => resolve(String(fr.result || ''))
        fr.onerror = () => reject(fr.error || new Error('读取失败'))
        fr.readAsDataURL(f)
      })
      const b64 = dataUrl.split(',')[1] || ''
      if (!b64) {
        setAttErr('Excel 口径表读取失败，请重新选择')
        return
      }
      setAttachment({ filename: f.name, content_base64: b64, size: f.size })
    } catch {
      setAttErr('Excel 口径表读取失败，请重新选择')
    }
  }

  const resetUpload = () => {
    setStep(1)
    setFile(null)
    setContent('')
    setFileErr('')
    setAttachment(null)
    setAttErr('')
    setPkg(null)
    setCred({})
    setCredErr(null)
    setScanError(null)
    setImportError(null)
    setImportResult(null)
    setUploadError(null)
  }

  const startScan = async () => {
    if (!content.trim()) {
      setFileErr('请先选择接入包文件')
      return
    }
    setUploading(true)
    setUploadError(null)
    setImportError(null)
    setImportResult(null)
    setScanError(null)
    try {
      const created = await accessPackagesApi.create({
        content,
        format: fileFormat,
        filename: file?.name || `接入包.${fileFormat}`,
        attachments: attachment
          ? [{ filename: attachment.filename, content_base64: attachment.content_base64 }]
          : undefined,
        note: '',
        auto_scan: true,
      })
      setPkg(created)
      setCred({})
      setStep(2)
      if (created.scan_status === 'done' && created.scan_result?.ok) {
        message.success('上传并扫描通过，请核对扫描报告后确认接入')
      } else {
        message.warning('接入包已保存，扫描未通过：请查看错误与警告并补全凭证')
      }
    } catch (e) {
      setUploadError(apiErrInfo(e))
    } finally {
      setUploading(false)
    }
  }

  const refreshPkg = async (cur: PackageDetail): Promise<PackageDetail> => {
    try {
      return await accessPackagesApi.get(cur.id)
    } catch {
      return cur
    }
  }

  const saveCredsAndScan = async () => {
    if (!pkg) return
    const refs = pkg.credential_refs ?? []
    const payload: Record<string, string> = {}
    for (const ref of refs) {
      const v = (cred[ref] ?? '').trim()
      if (v) payload[ref] = v
    }
    if (Object.keys(payload).length === 0) {
      setCredErr({ message: '请先填写要保存的凭证值（输入框不会回显已保存值）', errors: [] })
      return
    }
    setCredSaving(true)
    setCredErr(null)
    setScanError(null)
    try {
      const saved = await accessPackagesApi.saveCredentials(pkg.id, payload)
      message.success(`凭证已保存（不回显）：${saved.saved.join('、') || '无'}`)
      setCred((prev) => {
        const next = { ...prev }
        for (const k of Object.keys(payload)) delete next[k]
        return next
      })
      let current = await refreshPkg(pkg)
      setPkg(current)
      // 保存凭证后自动重新扫描（只读），让连通结果与扫描报告反映新凭证
      setScanning(true)
      try {
        const r = await accessPackagesApi.scan(pkg.id)
        if (r.package) {
          current = r.package
          setPkg(r.package)
        } else {
          current = await refreshPkg(pkg)
          setPkg(current)
        }
        if (r.scan_result?.ok) message.success('重新扫描通过，可确认接入')
        else message.warning(`重新扫描仍有错误：${(r.scan_result?.errors ?? [])[0] || '请查看扫描报告'}`)
      } catch (e) {
        setScanError(apiErrInfo(e))
      } finally {
        setScanning(false)
      }
    } catch (e) {
      setCredErr(apiErrInfo(e))
    } finally {
      setCredSaving(false)
    }
  }

  const rescan = async () => {
    if (!pkg) return
    setScanning(true)
    setScanError(null)
    try {
      const r = await accessPackagesApi.scan(pkg.id)
      setPkg(r.package ?? (await refreshPkg(pkg)))
      if (r.scan_result?.ok) message.success('重新扫描通过')
      else message.warning(`重新扫描仍有错误：${(r.scan_result?.errors ?? [])[0] || '请查看扫描报告'}`)
    } catch (e) {
      setScanError(apiErrInfo(e))
    } finally {
      setScanning(false)
    }
  }

  const doImport = async () => {
    if (!pkg) return
    setConfirmOpen(false)
    setImporting(true)
    setImportError(null)
    try {
      const r = await accessPackagesApi.importPackage(pkg.id)
      setImportResult(r.import)
      setPkg(r.package ?? pkg)
      setStep(3)
      message.success(r.import.deferred_cases?.length ? '已确认接入（部分事项待处理）' : '已确认接入')
    } catch (e) {
      setImportError(apiErrInfo(e))
    } finally {
      setImporting(false)
    }
  }

  const report: ScanReport | null = (pkg?.scan_result as ScanReport | null) ?? null
  const scanOk = pkg?.scan_status === 'done' && !!report?.ok
  const summary = report?.summary ?? {}
  const connections = report?.connections ?? []
  const tables = report?.tables ?? []
  const apis = report?.apis ?? []
  const metrics = report?.metrics ?? []
  const cases = report?.cases ?? []
  const rules = report?.rules ?? []
  const questions = report?.acceptance_questions ?? []
  const docs = report?.docs ?? []
  const errors = report?.errors ?? []
  const warnings = report?.warnings ?? []
  const credRefs = pkg?.credential_refs ?? []
  const configured = pkg?.credentials_configured ?? []
  const missingRefs = credRefs.filter((r) => !configured.includes(r))
  const connOk = connections.filter((c) => c.ok).length
  const canImport = scanOk && !importing && !scanning && !credSaving
  const deferred = importResult?.deferred_cases ?? pkg?.import_result?.deferred_cases ?? []

  const steps = (
    <div className="steps">
      {[
        { n: 1 as Step, label: '上传接入包' },
        { n: 2 as Step, label: '扫描并确认' },
        { n: 3 as Step, label: '完成' },
      ].map((s, i) => (
        <Fragment key={s.n}>
          {i > 0 && <span className="step-line" />}
          <div className={`step-item ${step > s.n ? 'done' : ''} ${step === s.n ? 'active' : ''}`}>
            <span className="step-num">{step > s.n ? <CheckOutlined /> : s.n}</span>
            <span>{s.label}</span>
          </div>
        </Fragment>
      ))}
    </div>
  )

  return (
    <div className="console-page wizard-page" data-testid="onboarding-page">
      <Link className="back-link" to="/admin/systems">
        <LeftOutlined /> 业务系统
      </Link>
      <div className="page-head">
        <div>
          <h1>接入新系统</h1>
          <p className="page-sub">上传一份接入包，平台会先扫描；扫描只读，不会改业务数据。</p>
        </div>
      </div>

      {step === 1 && (
        <div className="wizard-panel" data-testid="onboarding-upload-panel">
          {steps}
          <div className="wizard-grid">
            <section className="sheet">
              <div className="detail-section" style={{ padding: '22px 24px' }}>
                <div
                  className="drop"
                  role="button"
                  tabIndex={0}
                  style={{ cursor: 'pointer' }}
                  data-testid="onboarding-drop"
                  onClick={() => mainInputRef.current?.click()}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      mainInputRef.current?.click()
                    }
                  }}
                  onDragOver={(e) => e.preventDefault()}
                  onDrop={(e) => {
                    e.preventDefault()
                    const f = e.dataTransfer.files?.[0]
                    if (f) void pickMain(f)
                  }}
                >
                  <div className="drop-ic">
                    <UploadOutlined style={{ fontSize: 28 }} />
                  </div>
                  <h3>把接入包拖到这里</h3>
                  <p>或点击选择文件。支持 .yaml / .yml / .json，可附一份 Excel 口径表。</p>
                </div>
                <input
                  ref={mainInputRef}
                  type="file"
                  accept=".yaml,.yml,.json"
                  style={{ display: 'none' }}
                  data-testid="onboarding-file-input"
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    if (f) void pickMain(f)
                    e.target.value = ''
                  }}
                />
                {fileErr && (
                  <div className="callout danger mt-4" data-testid="onboarding-file-error">
                    <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
                    <div>{fileErr}</div>
                  </div>
                )}
                {file && (
                  <div className="file-row" data-testid="onboarding-file-row">
                    <span className="file-ic">
                      <FileTextOutlined style={{ fontSize: 18 }} />
                    </span>
                    <div className="file-body">
                      <div className="file-name">{file.name}</div>
                      <div className="file-meta">
                        {fileFormat.toUpperCase()} · {fmtSize(file.size)} · 上传后自动扫描
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn-link"
                      onClick={() => {
                        setFile(null)
                        setContent('')
                        setFileErr('')
                      }}
                    >
                      移除
                    </button>
                  </div>
                )}

                {attErr && (
                  <div className="callout danger mt-3" data-testid="onboarding-attachment-error">
                    <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
                    <div>{attErr}</div>
                  </div>
                )}
                {attachment && (
                  <div className="file-row" data-testid="onboarding-attachment-row">
                    <span className="file-ic sheet">
                      <FileExcelOutlined style={{ fontSize: 18 }} />
                    </span>
                    <div className="file-body">
                      <div className="file-name">{attachment.filename}</div>
                      <div className="file-meta">
                        附件 · {fmtSize(attachment.size)} · 将随接入包一起保存
                      </div>
                    </div>
                    <button type="button" className="btn-link" onClick={() => setAttachment(null)}>
                      移除
                    </button>
                  </div>
                )}
                <div className="upload-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={!file || uploading}
                    data-testid="onboarding-start"
                    onClick={() => void startScan()}
                  >
                    <SearchOutlined /> {uploading ? '正在上传并扫描…' : '开始扫描'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    data-testid="onboarding-attach-btn"
                    onClick={() => attInputRef.current?.click()}
                  >
                    <FileExcelOutlined /> 选择 Excel 口径表（可选）
                  </button>
                  <span className="help" style={{ marginLeft: 'auto' }}>
                    扫描只读，不会改业务数据
                  </span>
                </div>
                <input
                  ref={attInputRef}
                  type="file"
                  accept=".xlsx,.xlsm"
                  style={{ display: 'none' }}
                  data-testid="onboarding-attachment-input"
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    if (f) void pickAttachment(f)
                    e.target.value = ''
                  }}
                />
                <div className="upload-note">
                  <span>
                    <CheckOutlined /> 上传后自动只读扫描
                  </span>
                  <span>
                    <LockOutlined /> 包里不写凭证；真实值下一步单独填，加密保存不回显
                  </span>
                </div>
                {uploadError && <ErrCallout label="上传或解析失败" err={uploadError} testid="onboarding-upload-error" />}
              </div>
            </section>
            <aside>
              <div className="side-card">
                <h4>接入包里有什么</h4>
                <ul className="checklist" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                  <li>
                    <CheckOutlined /> 系统信息：名称、编码、负责人
                  </li>
                  <li>
                    <CheckOutlined /> 连接：API、只读数据库
                  </li>
                  <li>
                    <CheckOutlined /> 接口、表与字段
                  </li>
                  <li>
                    <CheckOutlined /> 指标口径、事项与规则
                  </li>
                  <li>
                    <CheckOutlined /> 权限、验收问题与文档清单
                  </li>
                </ul>
                <p className="help mt-4">
                  接入包模板见 <span className="mono">docs/06-口径与数据/2026-12-23-业务系统接入包模板.yaml</span>，接入包规范见{' '}
                  <span className="mono">docs/03-设计/specs</span>。
                </p>
              </div>
              <div className="side-card">
                <h4>凭证怎么填</h4>
                <p className="help" style={{ lineHeight: 1.7 }}>
                  接入包里只写引用名，例如 <span className="mono">MYBIZ_DB_RO</span>。真实账号密码在扫描后的「凭证补全」里填写，
                  平台加密保存、不回显、不进日志。
                </p>
              </div>
            </aside>
          </div>
        </div>
      )}

      {step === 2 && pkg && (
        <div className="wizard-panel" data-testid="onboarding-scan-panel">
          {steps}
          <div className="wizard-grid">
            <section className="sheet">
              <div className="detail-section" style={{ padding: '22px 24px' }}>
                <div className="row-flex" style={{ justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 2 }}>
                  <div>
                    <div className="section-title">扫描结果</div>
                    <div className="help">
                      {pkg.filename || '接入包'} · {pkg.system?.name || '—'}（{pkg.system?.code || '—'}） · 负责人{' '}
                      {pkg.system?.owner_login || '—'}
                    </div>
                  </div>
                  <span className={`tag ${scanOk ? 'green' : report ? 'danger' : 'amber'}`} data-testid="onboarding-scan-tag">
                    {scanOk ? (
                      <>
                        <CheckCircleOutlined /> 校验通过
                      </>
                    ) : report ? (
                      '扫描未通过'
                    ) : (
                      '尚未扫描'
                    )}
                  </span>
                </div>

                <div className="scan-stats" data-testid="onboarding-scan-stats">
                  <div>
                    <div className="k">接口</div>
                    <div className="v">{summary.apis ?? 0}</div>
                  </div>
                  <div>
                    <div className="k">数据表</div>
                    <div className="v">{summary.tables ?? 0}</div>
                  </div>
                  <div>
                    <div className="k">字段</div>
                    <div className="v">{summary.fields ?? 0}</div>
                  </div>
                  <div>
                    <div className="k">指标</div>
                    <div className="v">{summary.metrics ?? 0}</div>
                  </div>
                  <div>
                    <div className="k">事项</div>
                    <div className="v">{summary.cases ?? 0}</div>
                  </div>
                  <div>
                    <div className="k">验收问题</div>
                    <div className="v">{summary.acceptance_questions ?? 0}</div>
                  </div>
                </div>

                {report && (
                  <>
                    <div className="scan-section">
                      <h4>
                        连通结果{' '}
                        <span className={`tag ${connections.length && connOk === connections.length ? 'green' : connections.length ? 'danger' : 'line'}`}>
                          {connOk} / {connections.length} 通过
                        </span>
                      </h4>
                      <div data-testid="scan-connections">
                        {connections.length === 0 && <p className="help">接入包没有配置连接（仅登记内容）。</p>}
                        {connections.map((c) => (
                          <div className="check-row" key={c.key}>
                            <span className={`cr-ic ${c.ok ? '' : 'warn'}`}>
                              {c.ok ? <CheckOutlined /> : <ExclamationCircleOutlined />}
                            </span>
                            <div className="cr-main">
                              <div className="cr-title">
                                {CONNECTION_TYPE_LABEL[c.type] ?? c.type} · {c.key}
                              </div>
                              <div className="cr-sub">
                                {c.ok ? '' : '失败：'}
                                {c.message || '—'}
                                {typeof c.elapsed_ms === 'number' ? ` · 响应 ${c.elapsed_ms} ms` : ''}
                              </div>
                            </div>
                            <span className={`tag ${c.ok ? 'green' : 'danger'}`}>{c.ok ? '通过' : '失败'}</span>
                          </div>
                        ))}
                      </div>
                    </div>

                    {missingRefs.length > 0 && (
                      <div className="scan-section" data-testid="scan-missing">
                        <h4>
                          待补全 <span className="tag amber">{missingRefs.length} 项</span>
                        </h4>
                        <div className="issue-list">
                          {missingRefs.map((ref) => (
                            <div className="issue" key={ref}>
                              <ExclamationCircleOutlined style={{ fontSize: 16, color: 'var(--amber)' }} />
                              <div>
                                <b>
                                  凭证 <span className="mono">{ref}</span> 未填写
                                </b>
                                ：连接要等填完凭证才能测试；请在下方「凭证补全」里填写后保存并重新扫描。{' '}
                                <span className="muted">必填</span>
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    <div className="scan-section">
                      <h4>
                        识别到的内容 <span className="tag line">草案，可改</span>
                      </h4>
                      <div data-testid="scan-tables">
                        <div className="t-sub" style={{ marginBottom: 6 }}>
                          数据表（{tables.length}）
                        </div>
                        {tables.length === 0 && <p className="help">没有登记数据表。</p>}
                        {tables.map((t) => (
                          <div className="check-row" key={t.name}>
                            <span className={`cr-ic ${t.ok ? '' : 'warn'}`}>
                              {t.ok ? <CheckOutlined /> : <ExclamationCircleOutlined />}
                            </span>
                            <div className="cr-main">
                              <div className="cr-title">
                                {t.name}{' '}
                                {t.dataset_code ? <span className="mono t-sub">→ {t.dataset_code}</span> : null}
                              </div>
                              <div className="cr-sub">
                                {t.ok
                                  ? `连接 ${t.connection ?? '—'} · ${(t.fields ?? []).length} 个字段：${(t.fields ?? [])
                                      .map((f) => f.source_name)
                                      .join('、')}`
                                  : t.error || '未能读取表结构'}
                              </div>
                            </div>
                            <span className={`tag ${t.ok ? 'green' : 'danger'}`}>{t.ok ? '已读出' : '失败'}</span>
                          </div>
                        ))}
                      </div>

                      <div data-testid="scan-apis" style={{ marginTop: 12 }}>
                        <div className="t-sub" style={{ marginBottom: 6 }}>
                          接口（{apis.length}）
                        </div>
                        {apis.length === 0 ? (
                          <p className="help">没有登记接口。</p>
                        ) : (
                          <table className="table" style={{ border: '1px solid var(--line)', borderRadius: 10, overflow: 'hidden' }}>
                            <thead>
                              <tr>
                                <th>接口</th>
                                <th>路径</th>
                                <th>类型</th>
                                <th>风险与确认</th>
                              </tr>
                            </thead>
                            <tbody>
                              {apis.map((a) => (
                                <tr key={a.key}>
                                  <td>
                                    <div className="t-main">{a.name || a.key}</div>
                                    <div className="t-sub mono">{a.key}</div>
                                  </td>
                                  <td className="mono" style={{ fontSize: 13 }}>
                                    {a.method || 'GET'} {a.path || ''}
                                  </td>
                                  <td>
                                    <span className="tag line">{a.mode === 'write' ? '写' : '读'}</span>
                                  </td>
                                  <td>
                                    {a.mode === 'write' ? (
                                      <span className="tag amber">
                                        {a.risk || 'L2'} · {a.confirm === false ? '无需确认' : '需确认'}
                                      </span>
                                    ) : (
                                      <span className="t-sub">—</span>
                                    )}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </div>

                      <div data-testid="scan-metrics" style={{ marginTop: 12 }}>
                        <div className="t-sub" style={{ marginBottom: 6 }}>
                          指标口径（{metrics.length}）
                        </div>
                        {metrics.length === 0 ? (
                          <p className="help">没有识别到指标口径。</p>
                        ) : (
                          <table className="table" style={{ border: '1px solid var(--line)', borderRadius: 10, overflow: 'hidden' }}>
                            <thead>
                              <tr>
                                <th>指标</th>
                                <th>口径</th>
                                <th>维度</th>
                                <th>来源表</th>
                              </tr>
                            </thead>
                            <tbody>
                              {metrics.map((m) => (
                                <tr key={m.code}>
                                  <td>
                                    <div className="t-main">{m.name || m.code}</div>
                                    <div className="t-sub mono">{m.code}</div>
                                  </td>
                                  <td className="mono" style={{ fontSize: 13 }}>
                                    {m.formula || '—'}
                                  </td>
                                  <td className="t-sub">{(m.dimensions ?? []).join('、') || '—'}</td>
                                  <td className="t-sub">{m.table || '—'}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </div>

                      <div data-testid="scan-cases" style={{ marginTop: 12 }}>
                        <div className="t-sub" style={{ marginBottom: 6 }}>
                          事项（{cases.length}）
                        </div>
                        {cases.length === 0 ? (
                          <p className="help">没有登记事项。</p>
                        ) : (
                          cases.map((c) => (
                            <div className="check-row" key={c.code}>
                              <span className="cr-ic">
                                <CheckOutlined />
                              </span>
                              <div className="cr-main">
                                <div className="cr-title">
                                  {c.name || c.code} <span className="t-sub mono">{c.code}</span>
                                </div>
                                <div className="cr-sub">
                                  {c.description || '—'} · 读 {c.read?.action_id || '—'} · 写 {c.write?.action_id || '—'}
                                </div>
                              </div>
                              <span className="tag line">草案</span>
                            </div>
                          ))
                        )}
                      </div>

                      {rules.length > 0 && (
                        <div data-testid="scan-rules" style={{ marginTop: 12 }}>
                          <div className="t-sub" style={{ marginBottom: 6 }}>
                            规则（{rules.length}）
                          </div>
                          {rules.map((r) => (
                            <div className="check-row" key={r.code}>
                              <span className="cr-ic">
                                <CheckOutlined />
                              </span>
                              <div className="cr-main">
                                <div className="cr-title">
                                  {r.name || r.code} <span className="t-sub mono">{r.code}</span>
                                </div>
                                <div className="cr-sub">
                                  {r.kind || '—'} · {r.severity || '—'} · {r.message || '—'}
                                </div>
                              </div>
                              <span className="tag line">草案</span>
                            </div>
                          ))}
                        </div>
                      )}

                      <div data-testid="scan-acceptance" style={{ marginTop: 12 }}>
                        <div className="t-sub" style={{ marginBottom: 6 }}>
                          验收问题（{questions.length}）
                        </div>
                        {questions.length === 0 ? (
                          <p className="help">没有登记验收问题。</p>
                        ) : (
                          questions.map((q, i) => (
                            <div className="check-row" key={`${q.ref || q.scope_type}-${i}`}>
                              <span className={`cr-ic ${q.pending ? 'warn' : ''}`}>
                                {q.pending ? <ExclamationCircleOutlined /> : <CheckOutlined />}
                              </span>
                              <div className="cr-main">
                                <div className="cr-title">{q.question}</div>
                                <div className="cr-sub">
                                  {q.scope_type || '—'} · {q.ref || q.target_code || '—'}
                                  {q.pending ? ` · ${q.pending_note || '待管理员填写期望值'}` : ' · 已提供期望值'}
                                </div>
                              </div>
                              <span className={`tag ${q.pending ? 'amber' : 'green'}`}>{q.pending ? '待填期望' : '已带期望'}</span>
                            </div>
                          ))
                        )}
                      </div>

                      {docs.length > 0 && (
                        <div data-testid="scan-docs" style={{ marginTop: 12 }}>
                          <div className="t-sub" style={{ marginBottom: 6 }}>
                            文档清单（{docs.length}，只登记）
                          </div>
                          {docs.map((d, i) => (
                            <div className="t-sub" key={`${d.name}-${i}`}>
                              {d.name || d.path || '—'} {d.path ? <span className="mono">· {d.path}</span> : null}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    {(errors.length > 0 || warnings.length > 0) && (
                      <div className="scan-section" data-testid="scan-errors-warnings">
                        <h4>
                          错误与警告{' '}
                          {errors.length > 0 && <span className="tag danger">{errors.length} 个错误</span>}{' '}
                          {warnings.length > 0 && <span className="tag amber">{warnings.length} 个警告</span>}
                        </h4>
                        <div className="issue-list">
                          {errors.map((x, i) => (
                            <div className="issue" key={`e-${i}`}>
                              <ExclamationCircleOutlined style={{ fontSize: 16, color: 'var(--cinnabar)' }} />
                              <div>
                                <b>错误：</b>
                                {x}
                              </div>
                            </div>
                          ))}
                          {warnings.map((x, i) => (
                            <div className="issue" key={`w-${i}`}>
                              <InfoCircleOutlined style={{ fontSize: 16, color: 'var(--amber)' }} />
                              <div>
                                <b>警告：</b>
                                {x}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </>
                )}
                {!report && (
                  <div className="callout amber mt-4">
                    <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
                    <div>这个版本还没有扫描报告，请点右侧「重新扫描」。</div>
                  </div>
                )}

                {credRefs.length > 0 && (
                  <div className="scan-section" data-testid="onboarding-credentials">
                    <h4>
                      凭证补全{' '}
                      <span className={`tag ${missingRefs.length ? 'amber' : 'green'}`}>
                        {configured.length} / {credRefs.length} 已配置
                      </span>
                    </h4>
                    <p className="help" style={{ marginBottom: 8 }}>
                      包里只写引用名；已保存的值不回显，输入新值可替换。保存后会只读重新扫描。
                    </p>
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 12 }}>
                      {credRefs.map((ref) => {
                        const isOk = configured.includes(ref)
                        return (
                          <div className="field" key={ref}>
                            <span className="label">
                              <span className="mono">{ref}</span>{' '}
                              {isOk ? (
                                <span className="status green">
                                  <span className="dot" />
                                  已配置
                                </span>
                              ) : (
                                <span className="status amber">
                                  <span className="dot" />
                                  未配置
                                </span>
                              )}
                            </span>
                            <input
                              className="input"
                              type="password"
                              autoComplete="new-password"
                              value={cred[ref] ?? ''}
                              aria-label={`凭证 ${ref}`}
                              data-testid={`onboarding-cred-${ref}`}
                              placeholder={isOk ? '已保存 · 输入新值可替换' : '请输入凭证值（不回显）'}
                              onChange={(e) => setCred((prev) => ({ ...prev, [ref]: e.target.value }))}
                            />
                          </div>
                        )
                      })}
                    </div>
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ marginTop: 12 }}
                      disabled={credSaving || scanning || !credRefs.some((r) => (cred[r] ?? '').trim())}
                      data-testid="onboarding-save-cred"
                      onClick={() => void saveCredsAndScan()}
                    >
                      <LockOutlined /> {credSaving ? '正在保存并重新扫描…' : '保存凭证并重新扫描'}
                    </button>
                    {(credSaving || scanning) && (
                      <span className="help" style={{ marginLeft: 10 }}>
                        正在保存凭证 / 重新扫描…
                      </span>
                    )}
                    {credErr && <ErrCallout label="凭证保存失败" err={credErr} testid="onboarding-cred-error" />}
                  </div>
                )}

                {scanError && <ErrCallout label="扫描请求失败" err={scanError} testid="onboarding-scan-error" />}
                {importError && <ErrCallout label="确认接入失败" err={importError} testid="onboarding-import-error" />}
              </div>
            </section>

            <aside>
              <div className="side-card" data-testid="onboarding-package-card">
                <div className="row-flex" style={{ justifyContent: 'space-between' }}>
                  <h4 style={{ margin: 0 }}>接入包</h4>
                  <span className="tag line">v{pkg.version_no}</span>
                </div>
                <div className="file-row" style={{ padding: '8px 10px', marginTop: 8 }}>
                  <span className="file-ic">
                    <FileTextOutlined style={{ fontSize: 18 }} />
                  </span>
                  <div className="file-body">
                    <div className="file-name" style={{ fontSize: 14 }}>
                      {pkg.filename || '接入包'}
                    </div>
                    <div className="file-meta">
                      {pkg.scan_status === 'done' && scanOk ? '已扫描通过' : pkg.scan_status === 'failed' ? '扫描未通过' : '待扫描'}
                    </div>
                  </div>
                </div>
                {pkg.attachments && pkg.attachments.length > 0 && (
                  <div className="t-sub" data-testid="onboarding-package-attachments">
                    附件：{pkg.attachments.map((a) => a.filename).filter(Boolean).join('、')}
                  </div>
                )}
                <div className="mt-4">
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ width: '100%' }}
                    disabled={!canImport}
                    data-testid="onboarding-import"
                    onClick={() => setConfirmOpen(true)}
                  >
                    {importing ? '正在确认接入…' : '确认接入'}
                  </button>
                  {!scanOk && (
                    <p className="help mt-2" data-testid="onboarding-import-hint">
                      {report ? '扫描报告还有错误，先处理错误/补全凭证并通过扫描后才能确认接入。' : '尚未扫描，先点「重新扫描」。'}
                    </p>
                  )}
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ width: '100%', marginTop: 8 }}
                    disabled={scanning || credSaving}
                    data-testid="onboarding-rescan"
                    onClick={() => void rescan()}
                  >
                    <ReloadOutlined /> {scanning ? '扫描中…' : '重新扫描'}
                  </button>
                </div>
                <p className="help mt-3">确认后会创建业务系统、数据集、指标与事项；不会修改业务数据。</p>
                <button
                  type="button"
                  className="btn-link mt-3"
                  data-testid="onboarding-restart"
                  onClick={resetUpload}
                >
                  重新上传接入包
                </button>
              </div>
              <div className="side-card">
                <h4>扫描后你还可以改</h4>
                <ul className="checklist" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                  <li>
                    <CheckOutlined /> 指标口径与中文名
                  </li>
                  <li>
                    <CheckOutlined /> 事项的触发说法、槽位与确认单
                  </li>
                  <li>
                    <CheckOutlined /> 权限范围与验收问题
                  </li>
                </ul>
                <p className="help mt-3">在「编辑接入包」里改，保存为新版本，旧版本仍可回看。</p>
              </div>
            </aside>
          </div>
        </div>
      )}

      {step === 3 && pkg && (
        <div className="wizard-panel" data-testid="onboarding-done-panel">
          {steps}
          <div className="wizard-grid">
            <section className="sheet">
              <div className="detail-section" style={{ padding: '22px 24px' }}>
                <div className="section-head">
                  <div>
                    <div className="section-title">已确认接入</div>
                    <div className="section-sub">
                      {pkg.system?.name || '业务系统'}（{pkg.system?.code || '—'}） · 接入包 v
                      {pkg.version_no}
                    </div>
                  </div>
                  <span className={`tag ${deferred.length ? 'amber' : 'green'}`} data-testid="onboarding-done-tag">
                    {deferred.length ? '部分接入' : '接入完成'}
                  </span>
                </div>
                {importResult || pkg.import_result ? (
                  <div className="scan-stats" data-testid="onboarding-import-stats">
                    {[
                      ['数据源', 'sources'],
                      ['数据集', 'datasets'],
                      ['指标', 'metrics'],
                      ['规则', 'rules'],
                      ['验收问题', 'acceptance_questions'],
                      ['事项', 'cases'],
                    ].map(([label, key]) => {
                      const created = (importResult ?? pkg.import_result)?.created?.[key] ?? []
                      const updated = (importResult ?? pkg.import_result)?.updated?.[key] ?? []
                      return (
                        <div key={key}>
                          <div className="k">{label}</div>
                          <div className="v">{created.length}</div>
                          <div className="t-sub">更新 {updated.length}</div>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <p className="help">没有导入结果明细。</p>
                )}
                {deferred.length > 0 && (
                  <div className="callout amber mt-4" data-testid="onboarding-deferred">
                    <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
                    <div>
                      <div>
                        <b>部分事项未能写入事项定义</b>，其余已完成。原因如下：
                      </div>
                      <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                        {deferred.map((d, i) => (
                          <li key={`${d.code}-${i}`}>
                            {d.code || '—'} {d.name ? `（${d.name}）` : ''}：{d.reason || '—'}
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}
                {(importResult ?? pkg.import_result)?.domains?.length ? (
                  <div className="callout pine mt-4" data-testid="onboarding-import-domains">
                    <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
                    <div>
                      已发布配置域：{((importResult ?? pkg.import_result)?.domains ?? []).join('、')}
                      {(importResult ?? pkg.import_result)?.batch_id
                        ? ` · 发布批次 #${(importResult ?? pkg.import_result)?.batch_id}`
                        : ''}
                      。导入后即可问数；业务数据没有被修改。
                    </div>
                  </div>
                ) : null}
                <div className="row-flex mt-5" style={{ gap: 10, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn btn-primary"
                    data-testid="onboarding-goto-list"
                    onClick={() => navigate('/admin/systems')}
                  >
                    查看业务系统
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    data-testid="onboarding-goto-package"
                    onClick={() =>
                      navigate(`/admin/systems/${encodeURIComponent(pkg.system?.code || '')}/package`)
                    }
                  >
                    编辑接入包
                  </button>
                </div>
              </div>
            </section>
            <aside>
              <div className="side-card">
                <h4>接下来</h4>
                <ul className="checklist" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                  <li>
                    <CheckOutlined /> 到业务系统列表查看状态、重新扫描
                  </li>
                  <li>
                    <CheckOutlined /> 在「编辑接入包」补全中文名、口径与事项
                  </li>
                  <li>
                    <CheckOutlined /> 在指标口径/验收问题里补齐期望值后试跑
                  </li>
                </ul>
                <p className="help mt-3">扫描与导入都不执行写接口，也不改业务数据。</p>
              </div>
            </aside>
          </div>
        </div>
      )}

      <Modal
        open={confirmOpen}
        title="确认接入这个业务系统？"
        okText="确认接入"
        cancelText="取消"
        confirmLoading={importing}
        onCancel={() => (importing ? undefined : setConfirmOpen(false))}
        onOk={() => void doImport()}
        data-testid="onboarding-import-modal"
      >
        <div data-testid="onboarding-import-confirm" style={{ lineHeight: 1.9 }}>
          <p style={{ marginTop: 0 }}>
            确认后会创建/更新业务系统、数据源、数据集、字段、指标、规则与验收问题，并发布平台配置（导入后即可问数）。
          </p>
          <p>不会修改业务数据；重复导入是幂等的；验收问题未填写期望值的会保留为待填。</p>
          {pkg && (
            <p className="help" style={{ marginBottom: 0 }}>
              接入包 v{pkg.version_no} · {connOk}/{connections.length} 个连接通过 · {summary.tables ?? 0} 张表 ·{' '}
              {summary.metrics ?? 0} 个指标
            </p>
          )}
        </div>
      </Modal>
    </div>
  )
}
