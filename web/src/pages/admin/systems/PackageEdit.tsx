import { useCallback, useEffect, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import { App, Modal, Skeleton } from 'antd'
import {
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  InfoCircleOutlined,
  LeftOutlined,
  LockOutlined,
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
  type ApiErrInfo,
  type BizSystemDetail,
  type ImportResult,
  type PackageCase,
  type PackageConnection,
  type PackageDetail,
  type PackageMetric,
  type PackageParsed,
  type SystemPackageVersion,
} from '../../../api/admin/packages'

type TabKey = 'connections' | 'apis' | 'tables' | 'metrics' | 'cases' | 'permissions' | 'yaml'
type RemoveTarget = { kind: 'api' | 'table' | 'metric' | 'case'; index: number; label: string }

const TABS: { key: TabKey; label: string }[] = [
  { key: 'connections', label: '连接' },
  { key: 'apis', label: '接口' },
  { key: 'tables', label: '数据表' },
  { key: 'metrics', label: '指标口径' },
  { key: 'cases', label: '事项' },
  { key: 'permissions', label: '权限' },
  { key: 'yaml', label: 'YAML 文本' },
]

const REMOVE_LABEL: Record<RemoveTarget['kind'], string> = {
  api: '接口',
  table: '数据表',
  metric: '指标口径',
  case: '事项',
}

const cloneParsed = (p: PackageParsed): PackageParsed => JSON.parse(JSON.stringify(p)) as PackageParsed

const emptyParsed = (code: string, name: string): PackageParsed => ({
  package_version: 1,
  system: { code, name },
  connections: [],
  apis: [],
  tables: [],
  metrics: [],
  cases: [],
  rules: [],
  permissions: { functions: [], data_policies: [] },
  acceptance_questions: [],
  docs: [],
})

/** 表单保存时把规范化后的包序列化成 YAML（字符串一律 JSON 双引号转义，避免中文/特殊字符歧义）。 */
const yamlScalar = (v: unknown): string => {
  if (v === null || v === undefined) return 'null'
  if (typeof v === 'boolean' || typeof v === 'number') return String(v)
  const s = String(v)
  if (s === '') return "''"
  if (
    /^[A-Za-z0-9_][A-Za-z0-9_./@+-]*$/.test(s) &&
    !/^(true|false|null|yes|no|on|off|~)$/i.test(s) &&
    !/^[-+]?[0-9.]+$/.test(s)
  ) {
    return s
  }
  return JSON.stringify(s)
}
const isNonEmptyContainer = (v: unknown): boolean =>
  Array.isArray(v) ? v.length > 0 : !!v && typeof v === 'object' && Object.keys(v as object).length > 0
const dumpYaml = (value: unknown, indent = 0): string => {
  const pad = ' '.repeat(indent)
  if (Array.isArray(value)) {
    if (!value.length) return `${pad}[]`
    return value
      .map((item) => {
        if (isNonEmptyContainer(item)) return `${pad}-\n${dumpYaml(item, indent + 2)}`
        return `${pad}- ${yamlScalar(item)}`
      })
      .join('\n')
  }
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
    if (!entries.length) return `${pad}{}`
    return entries
      .map(([k, v]) => {
        const key = /^[A-Za-z0-9_]+$/.test(k) ? k : JSON.stringify(k)
        if (v && typeof v === 'object') {
          if (isNonEmptyContainer(v)) return `${pad}${key}:\n${dumpYaml(v, indent + 2)}`
          return `${pad}${key}: ${Array.isArray(v) ? '[]' : '{}'}`
        }
        return `${pad}${key}: ${yamlScalar(v)}`
      })
      .join('\n')
  }
  return `${pad}${yamlScalar(value)}`
}
const splitList = (s: string) =>
  s
    .split(/[,，、\n]/)
    .map((x) => x.trim())
    .filter(Boolean)

const ErrCallout = ({ label, err, testid }: { label: string; err: ApiErrInfo; testid?: string }) => (
  <div className="callout danger mb-4" data-testid={testid}>
    <ExclamationCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
    <div>
      <div>
        <b>{label}：</b>
        {err.message}
        {err.code ? `（${err.code}）` : ''}
      </div>
      {err.errors.length > 0 && (
        <ul style={{ margin: '6px 0 0', paddingLeft: 18 }} data-testid={testid ? `${testid}-list` : undefined}>
          {err.errors.map((x, i) => (
            <li key={i}>{x}</li>
          ))}
        </ul>
      )}
    </div>
  </div>
)

function TextField({
  label,
  value,
  onChange,
  testid,
  type = 'text',
  placeholder,
  style,
}: {
  label: ReactNode
  value: string | number | undefined
  onChange: (v: string) => void
  testid?: string
  type?: string
  placeholder?: string
  style?: CSSProperties
}) {
  return (
    <div className="field" style={style}>
      <span className="label">{label}</span>
      <input
        className="input"
        type={type}
        value={value ?? ''}
        placeholder={placeholder}
        data-testid={testid}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  )
}

function SelectField({
  label,
  value,
  options,
  onChange,
  testid,
}: {
  label: ReactNode
  value: string | undefined
  options: { value: string; label: string }[]
  onChange: (v: string) => void
  testid?: string
}) {
  return (
    <div className="field">
      <span className="label">{label}</span>
      <select className="input" value={value ?? ''} data-testid={testid} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  )
}

function TextAreaField({
  label,
  value,
  onChange,
  rows = 3,
  testid,
  style,
}: {
  label: ReactNode
  value: string
  onChange: (v: string) => void
  rows?: number
  testid?: string
  style?: CSSProperties
}) {
  return (
    <div className="field" style={style}>
      <span className="label">{label}</span>
      <textarea
        className="input"
        rows={rows}
        value={value}
        data-testid={testid}
        style={{ resize: 'vertical', minHeight: 74 }}
        onChange={(e) => onChange(e.target.value)}
      />
    </div>
  )
}

export default function PackageEdit() {
  const { code = '' } = useParams<{ code: string }>()
  const { message } = App.useApp()

  const [system, setSystem] = useState<BizSystemDetail | null>(null)
  const [packages, setPackages] = useState<SystemPackageVersion[]>([])
  const [pkg, setPkg] = useState<PackageDetail | null>(null)
  const [parsed, setParsed] = useState<PackageParsed | null>(null)
  const [yamlText, setYamlText] = useState('')
  const [yamlDirty, setYamlDirty] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [tab, setTab] = useState<TabKey>('connections')

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiErrInfo | null>(null)
  const [forbidden, setForbidden] = useState(false)
  const [notFound, setNotFound] = useState(false)

  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<ApiErrInfo | null>(null)
  const [confirmSave, setConfirmSave] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [scanError, setScanError] = useState<ApiErrInfo | null>(null)
  const [importing, setImporting] = useState(false)
  const [importError, setImportError] = useState<ApiErrInfo | null>(null)
  const [confirmImport, setConfirmImport] = useState(false)
  const [importResult, setImportResult] = useState<ImportResult | null>(null)
  const [switchingId, setSwitchingId] = useState<number | null>(null)
  const [pendingVersionId, setPendingVersionId] = useState<number | null>(null)
  const [removeTarget, setRemoveTarget] = useState<RemoveTarget | null>(null)

  const [credValues, setCredValues] = useState<Record<string, string>>({})
  const [credSavingRef, setCredSavingRef] = useState<string | null>(null)
  const [credError, setCredError] = useState<{ ref: string; err: ApiErrInfo } | null>(null)

  const applyPkg = useCallback((p: PackageDetail, reset: boolean) => {
    setPkg(p)
    if (!reset) return
    const fallback = emptyParsed(p.system?.code || code, p.system?.name || p.system?.code || code)
    setParsed(p.parsed ? cloneParsed(p.parsed) : fallback)
    setYamlText(p.raw_content || dumpYaml(p.parsed ?? fallback))
    setDirty(false)
    setYamlDirty(false)
    setSaveError(null)
    setCredValues({})
    setCredError(null)
    setImportError(null)
    setImportResult(null)
    setConfirmImport(false)
  }, [code])

  const loadSystem = useCallback(async () => {
    setLoading(true)
    setError(null)
    setForbidden(false)
    setNotFound(false)
    setImportError(null)
    setImportResult(null)
    setConfirmImport(false)
    if (!code) {
      setNotFound(true)
      setLoading(false)
      return
    }
    try {
      const list = await bizSystemsApi.list({ limit: 100 })
      const sys = (list.items ?? []).find((s) => s.code === code)
      if (!sys) {
        setNotFound(true)
        return
      }
      const detail = await bizSystemsApi.get(sys.id)
      setSystem(detail)
      setPackages(detail.packages ?? [])
      const pid = detail.current_package_id ?? detail.packages?.[0]?.id
      if (!pid) {
        setError({ message: '该系统还没有接入包版本，请先接入新系统', errors: [] })
        return
      }
      const p = await accessPackagesApi.get(Number(pid))
      applyPkg(p, true)
      setTab('connections')
    } catch (e) {
      const info = apiErrInfo(e)
      if (info.status === 403) setForbidden(true)
      else setError(info)
    } finally {
      setLoading(false)
    }
  }, [code, applyPkg])

  useEffect(() => {
    void loadSystem()
  }, [loadSystem])

  const refreshSystem = async (sysId: number) => {
    try {
      const d = await bizSystemsApi.get(sysId)
      setSystem(d)
      setPackages(d.packages ?? [])
    } catch {
      /* 版本列表刷新失败不挡编辑 */
    }
  }

  const touch = () => {
    setDirty(true)
    setSaveError(null)
  }
  const updateParsed = (fn: (p: PackageParsed) => PackageParsed) => {
    setParsed((prev) => (prev ? fn(prev) : prev))
    touch()
  }
  const patchConn = (idx: number, patch: Partial<PackageConnection>) => {
    updateParsed((p) => ({
      ...p,
      connections: p.connections.map((c, i) => (i === idx ? { ...c, ...patch } : c)),
    }))
  }

  const switchTab = (next: TabKey) => {
    if (next === tab) return
    if (next === 'yaml') {
      if (parsed && dirty) setYamlText(dumpYaml(parsed))
      setYamlDirty(false)
    } else if (tab === 'yaml' && yamlDirty) {
      if (pkg && parsed) {
        setYamlText(dirty ? dumpYaml(parsed) : pkg.raw_content || dumpYaml(parsed))
      }
      setYamlDirty(false)
      message.info('已切回表单；YAML 里未保存的文本改动已丢弃')
    }
    setTab(next)
  }

  const saveRefCred = async (ref: string) => {
    if (!pkg) return
    const val = (credValues[ref] ?? '').trim()
    if (!val) return
    setCredSavingRef(ref)
    setCredError(null)
    try {
      const r = await accessPackagesApi.saveCredentials(pkg.id, { [ref]: val })
      setPkg((prev) =>
        prev
          ? {
              ...prev,
              credentials_configured: r.configured,
              credential_refs: prev.credential_refs ?? r.saved,
            }
          : prev
      )
      setCredValues((prev) => {
        const n = { ...prev }
        delete n[ref]
        return n
      })
      message.success(`凭证 ${ref} 已保存（不回显），请重新扫描验证连通`)
    } catch (e) {
      setCredError({ ref, err: apiErrInfo(e) })
    } finally {
      setCredSavingRef(null)
    }
  }

  const saveNewVersion = async () => {
    if (!pkg || !parsed) return
    setConfirmSave(false)
    setSaving(true)
    setSaveError(null)
    try {
      const isJson = String(pkg.raw_format || '').toLowerCase() === 'json'
      let content: string
      let format: string
      if (tab === 'yaml') {
        content = yamlText
        format = isJson ? 'json' : 'yaml'
      } else {
        content = isJson ? JSON.stringify(parsed, null, 2) : dumpYaml(parsed)
        format = isJson ? 'json' : 'yaml'
      }
      const creds: Record<string, string> = {}
      for (const [k, v] of Object.entries(credValues)) {
        if (v.trim()) creds[k] = v.trim()
      }
      const res = await accessPackagesApi.update(pkg.id, {
        content,
        format,
        filename: pkg.filename || `${system?.code || code}.${format}`,
        credentials: Object.keys(creds).length ? creds : undefined,
        note: pkg.note || '',
        auto_scan: true,
      })
      setPkg(res)
      setParsed(res.parsed ? cloneParsed(res.parsed) : parsed)
      setYamlText(res.raw_content || content)
      setDirty(false)
      setYamlDirty(false)
      setCredValues({})
      setCredError(null)
      setImportError(null)
      setImportResult(null)
      setConfirmImport(false)
      await refreshSystem(res.system_id ?? system?.id ?? pkg.system_id)
      if (res.scan_status === 'done' && res.scan_result?.ok) {
        message.success(`已保存为 v${res.version_no}，重新扫描通过`)
      } else {
        message.warning(
          `已保存为 v${res.version_no}，但重新扫描有错误：${
            (res.scan_result?.errors ?? [])[0] || '请查看扫描报告'
          }`
        )
      }
    } catch (e) {
      setSaveError(apiErrInfo(e))
    } finally {
      setSaving(false)
    }
  }

  const rescan = async () => {
    if (!pkg) return
    setScanning(true)
    setScanError(null)
    try {
      const r = await accessPackagesApi.scan(pkg.id)
      if (r.package) setPkg((prev) => (prev ? { ...prev, ...r.package } : r.package))
      if (r.scan_result?.ok) {
        message.success(dirty || yamlDirty ? '重新扫描通过；表单里的未保存修改仍在' : '重新扫描通过')
      } else {
        message.warning(`重新扫描有错误：${(r.scan_result?.errors ?? [])[0] || '请查看扫描报告'}`)
      }
      if (system) await refreshSystem(system.id)
    } catch (e) {
      setScanError(apiErrInfo(e))
    } finally {
      setScanning(false)
    }
  }

  const doImport = async () => {
    if (!pkg || importing) return
    setConfirmImport(false)
    setImporting(true)
    setImportError(null)
    try {
      const r = await accessPackagesApi.importPackage(pkg.id)
      setImportResult(r.import ?? r.package?.import_result ?? null)
      if (r.package) {
        setPkg(r.package)
      } else {
        const p = await accessPackagesApi.get(pkg.id)
        setPkg(p)
      }
      await refreshSystem(system?.id ?? pkg.system_id)
      const imp = r.import
      const createdTotal = imp?.created
        ? Object.values(imp.created).reduce<number>(
            (a, b) => a + (Array.isArray(b) ? b.length : 0),
            0
          )
        : 0
      message.success(
        imp?.deferred_cases?.length
          ? `已导入 v${pkg.version_no}（部分事项待处理）`
          : `已导入 v${pkg.version_no}，共新建 ${createdTotal} 项`
      )
    } catch (e) {
      const info = apiErrInfo(e)
      setImportError(info)
      // 409 SCAN_REQUIRED / SCAN_FAILED：刷新包状态，让按钮与提示跟实际扫描结果一致
      if (info.status === 409) {
        try {
          const p = await accessPackagesApi.get(pkg.id)
          setPkg(p)
        } catch {
          /* 刷新失败不挡错误展示 */
        }
      }
    } finally {
      setImporting(false)
    }
  }

  const reloadCurrent = async () => {
    if (!pkg) return
    try {
      const p = await accessPackagesApi.get(pkg.id)
      applyPkg(p, true)
      message.info('已恢复为服务器上的版本内容')
    } catch (e) {
      message.error(errLine(apiErrInfo(e)))
    }
  }

  const loadPackageVersion = async (id: number) => {
    setSwitchingId(id)
    try {
      const p = await accessPackagesApi.get(id)
      applyPkg(p, true)
      setTab('connections')
      message.info(`已加载 v${p.version_no}`)
    } catch (e) {
      message.error(errLine(apiErrInfo(e)))
    } finally {
      setSwitchingId(null)
    }
  }

  const requestLoadVersion = (id: number) => {
    if (!pkg || id === pkg.id) return
    if (dirty || yamlDirty) setPendingVersionId(id)
    else void loadPackageVersion(id)
  }

  const addApi = () => {
    updateParsed((p) => ({
      ...p,
      apis: [
        ...p.apis,
        {
          key: '',
          name: '',
          method: 'GET',
          path: '',
          mode: 'read',
          connection: p.connections.find((c) => c.type === 'api')?.key || '',
          risk: 'L0',
          confirm: false,
          object: '',
          permission: '',
          timeout: 10,
          description: '',
        },
      ],
    }))
  }
  const addTable = () => {
    updateParsed((p) => ({
      ...p,
      tables: [
        ...p.tables,
        {
          name: '',
          connection: p.connections.find((c) => c.type === 'mysql' || c.type === 'postgres')?.key || '',
          schema: '',
          object: '',
          time_field: '',
          org_fields: {},
          description: '',
          dataset_code: '',
        },
      ],
    }))
  }
  const addMetric = () => {
    updateParsed((p) => ({
      ...p,
      metrics: [
        ...p.metrics,
        {
          code: '',
          name: '',
          formula: '',
          table: p.tables[0]?.name || '',
          dimensions: [],
          time_field: '',
          unit: '',
          synonyms: [],
          owner: '',
          definition: '',
          filters: [],
          description: '',
        },
      ],
    }))
  }
  const addCase = () => {
    updateParsed((p) => ({
      ...p,
      cases: [
        ...p.cases,
        {
          code: '',
          name: '',
          description: '',
          system: p.system.code,
          enabled: true,
          trigger: { examples: [] },
          slots: [],
          identity: { tell: true, function: 'office.module.action' },
          knowledge: [],
          read: { action_id: '', params: {} },
          validate: [],
          write: { action_id: '', params: {} },
          confirm: {},
          follow_up: {},
        },
      ],
    }))
  }

  const doRemove = () => {
    if (!removeTarget) return
    const { kind, index } = removeTarget
    updateParsed((p) => {
      if (kind === 'api') return { ...p, apis: p.apis.filter((_, i) => i !== index) }
      if (kind === 'table') return { ...p, tables: p.tables.filter((_, i) => i !== index) }
      if (kind === 'metric') return { ...p, metrics: p.metrics.filter((_, i) => i !== index) }
      return { ...p, cases: p.cases.filter((_, i) => i !== index) }
    })
    setRemoveTarget(null)
  }

  // ── 加载 / 错误 / 空态 ──────────────────────────────────────────────
  const back = (
    <Link className="back-link" to="/admin/systems">
      <LeftOutlined /> 业务系统
    </Link>
  )
  if (loading) {
    return (
      <div className="console-page wizard-page" data-testid="pkg-page">
        {back}
        <div className="page-head">
          <div>
            <h1>编辑接入包</h1>
            <p className="page-sub">正在加载 {code}…</p>
          </div>
        </div>
        <section className="sheet" style={{ padding: 28 }} data-testid="pkg-loading">
          <Skeleton active paragraph={{ rows: 8 }} />
        </section>
      </div>
    )
  }
  if (forbidden) {
    return (
      <div className="console-page wizard-page" data-testid="pkg-page">
        {back}
        <section className="sheet" data-testid="pkg-forbidden">
          <div className="empty">
            <div className="empty-mark">
              <StopOutlined style={{ fontSize: 34 }} />
            </div>
            <h3>没有权限编辑接入包</h3>
            <p>需要功能码 office.admin.config；请联系管理员授权后再访问。</p>
          </div>
        </section>
      </div>
    )
  }
  if (notFound) {
    return (
      <div className="console-page wizard-page" data-testid="pkg-page">
        {back}
        <section className="sheet" data-testid="pkg-not-found">
          <div className="empty">
            <div className="empty-mark">
              <ExclamationCircleOutlined style={{ fontSize: 34 }} />
            </div>
            <h3>没有找到业务系统「{code}」</h3>
            <p>请确认系统编码是否正确，或从业务系统列表进入。</p>
            <div className="empty-actions">
              <Link className="btn btn-primary" to="/admin/systems">
                返回业务系统
              </Link>
            </div>
          </div>
        </section>
      </div>
    )
  }
  if (error) {
    return (
      <div className="console-page wizard-page" data-testid="pkg-page">
        {back}
        <section className="sheet" data-testid="pkg-error">
          <div className="empty">
            <div className="empty-mark">
              <ExclamationCircleOutlined style={{ fontSize: 34 }} />
            </div>
            <h3>接入包没加载出来</h3>
            <p>{errLine(error)}</p>
            <div className="empty-actions">
              <button type="button" className="btn btn-secondary" onClick={() => void loadSystem()}>
                重试
              </button>
              <Link className="btn btn-secondary" to="/admin/systems">
                返回业务系统
              </Link>
            </div>
          </div>
        </section>
      </div>
    )
  }
  if (!system || !pkg || !parsed) {
    return (
      <div className="console-page wizard-page" data-testid="pkg-page">
        {back}
        <section className="sheet" style={{ padding: 28 }}>
          <Skeleton active paragraph={{ rows: 6 }} />
        </section>
      </div>
    )
  }

  const report = pkg.scan_result ?? null
  const scanOk = pkg.scan_status === 'done' && !!report?.ok
  const scanErrors = report?.errors ?? []
  const scanConnections = report?.connections ?? []
  const credRefs = pkg.credential_refs ?? []
  const configured = pkg.credentials_configured ?? []
  const permissions = parsed.permissions ?? { functions: [], data_policies: [] }
  const permFns = permissions.functions ?? []
  const permPols = permissions.data_policies ?? []
  const apiConnOptions = parsed.connections
    .filter((c) => c.type === 'api')
    .map((c) => ({ value: c.key, label: `${c.key}（API）` }))
  const dbConnOptions = parsed.connections
    .filter((c) => c.type === 'mysql' || c.type === 'postgres')
    .map((c) => ({ value: c.key, label: `${c.key}（${CONNECTION_TYPE_LABEL[c.type] ?? c.type}）` }))
  const tableOptions = parsed.tables.map((t) => ({
    value: t.name || t.dataset_code || '',
    label: t.name || t.dataset_code || '（未命名）',
  }))
  const nextVersion = Math.max(0, ...packages.map((p) => p.version_no), pkg.version_no) + 1
  const hasCredInput = Object.values(credValues).some((v) => v.trim())
  const dirtyAny = dirty || yamlDirty
  const importResultShown = (() => {
    const r = importResult ?? pkg.import_result ?? null
    if (!r) return null
    // 未导入的包 import_result 是 {}（后端默认值），不能当已导入明细展示
    return r.package_id != null || r.system_id != null ? r : null
  })()
  const alreadyImported =
    !!pkg.imported_at || pkg.import_status === 'imported' || pkg.import_status === 'partial'
  const canImport = scanOk && !dirtyAny && !importing && !scanning && !saving

  // ── 各标签内容 ────────────────────────────────────────────────────
  const connectionsPanel = (
    <>
      {credRefs.length > 0 && (
        <section className="sheet" data-testid="package-credentials">
          <div className="detail-section">
            <div className="section-head">
              <div>
                <div className="section-title">凭证</div>
                <div className="section-sub">已保存的值不回显；输入新值后单独提交，提交后请重新扫描验证连通。</div>
              </div>
            </div>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
                gap: 12,
              }}
            >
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
                    <div className="row-flex" style={{ gap: 8 }}>
                      <input
                        className="input"
                        type="password"
                        autoComplete="new-password"
                        style={{ flex: 1 }}
                        value={credValues[ref] ?? ''}
                        placeholder={isOk ? '已保存 · 输入新值可替换' : '请输入凭证值（不回显）'}
                        aria-label={`凭证 ${ref}`}
                        data-testid={`pkg-cred-${ref}`}
                        onChange={(e) => setCredValues((prev) => ({ ...prev, [ref]: e.target.value }))}
                      />
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={!credValues[ref]?.trim() || credSavingRef === ref}
                        data-testid={`pkg-cred-save-${ref}`}
                        onClick={() => void saveRefCred(ref)}
                      >
                        <LockOutlined /> {credSavingRef === ref ? '保存中…' : '保存凭证'}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
            {credError && (
              <div className="mt-3">
                <ErrCallout label={`凭证 ${credError.ref} 保存失败`} err={credError.err} testid="pkg-cred-error" />
              </div>
            )}
            <p className="help mt-3">凭证保存后只返回逻辑名；已保存的值不会出现在页面、扫描报告或日志里。</p>
          </div>
        </section>
      )}

      <section className="sheet" data-testid="pkg-panel-connections">
        <div className="detail-section">
          <div className="section-head">
            <div>
              <div className="section-title">连接</div>
              <div className="section-sub">凭证只保存加密引用，页面不回显真实值；新增/删除连接请用 YAML 文本。</div>
            </div>
            <span className={`tag ${scanConnections.length && scanConnections.every((c) => c.ok) ? 'green' : 'line'}`}>
              {scanConnections.filter((c) => c.ok).length} / {scanConnections.length} 已测试通过
            </span>
          </div>
          {parsed.connections.length === 0 && <p className="help">接入包没有配置连接（仅登记内容）。</p>}
          {parsed.connections.map((conn, i) => {
            const st = scanConnections.find((c) => c.key === conn.key)
            const refOk = !conn.credential_ref || configured.includes(conn.credential_ref)
            const statusCls = st ? (st.ok ? 'green' : 'danger') : 'amber'
            const statusText = st
              ? st.ok
                ? `已连通 · ${st.elapsed_ms ?? 0} ms`
                : '连通失败'
              : refOk
                ? '未扫描'
                : '凭证未配置'
            const isApi = conn.type === 'api' || conn.type === 'http'
            return (
              <div className="conn-card" key={`${conn.key}-${i}`} data-testid={`pkg-conn-${i}`}>
                <div className="conn-head">
                  <span className="conn-name">{CONNECTION_TYPE_LABEL[conn.type] ?? conn.type}</span>
                  <span className="conn-key mono">{conn.key}</span>
                  <span className={`status ${statusCls}`}>
                    <span className="dot" />
                    {statusText}
                  </span>
                </div>
                {isApi ? (
                  <div className="conn-grid">
                    <TextField
                      label="地址 base_url"
                      value={conn.base_url}
                      testid={`pkg-conn-base-url-${i}`}
                      onChange={(v) => patchConn(i, { base_url: v })}
                    />
                    <TextField
                      label="连通测试路径 test_path"
                      value={conn.test_path}
                      onChange={(v) => patchConn(i, { test_path: v })}
                    />
                    <TextField
                      label="OpenAPI 路径 openapi_path"
                      value={conn.openapi_path}
                      onChange={(v) => patchConn(i, { openapi_path: v })}
                    />
                    <SelectField
                      label="认证方式 auth.mode"
                      value={conn.auth?.mode || 'none'}
                      options={[
                        { value: 'none', label: 'none（匿名只读）' },
                        { value: 'bearer', label: 'bearer（令牌）' },
                        { value: 'header', label: 'header（自定义头）' },
                        { value: 'user_sso', label: 'user_sso（用户单点登录）' },
                      ]}
                      onChange={(v) => patchConn(i, { auth: { ...(conn.auth ?? {}), mode: v } })}
                    />
                    <TextField
                      label="provider（user_sso）"
                      value={conn.auth?.provider}
                      onChange={(v) => patchConn(i, { auth: { ...(conn.auth ?? {}), provider: v } })}
                    />
                    <TextField
                      label="header"
                      value={conn.auth?.header}
                      onChange={(v) => patchConn(i, { auth: { ...(conn.auth ?? {}), header: v } })}
                    />
                    <TextField
                      label="scheme"
                      value={conn.auth?.scheme}
                      onChange={(v) => patchConn(i, { auth: { ...(conn.auth ?? {}), scheme: v } })}
                    />
                    <TextField
                      label="timeout_s"
                      type="number"
                      value={conn.timeout_s}
                      onChange={(v) => patchConn(i, { timeout_s: v === '' ? 10 : Number(v) })}
                    />
                  </div>
                ) : (
                  <div className="conn-grid">
                    <TextField
                      label="host"
                      value={conn.host}
                      onChange={(v) => patchConn(i, { host: v })}
                    />
                    <TextField
                      label="port"
                      type="number"
                      value={conn.port}
                      onChange={(v) => patchConn(i, { port: v === '' ? undefined : Number(v) })}
                    />
                    <TextField
                      label="database"
                      value={conn.database}
                      onChange={(v) => patchConn(i, { database: v })}
                    />
                    <TextField
                      label="schema"
                      value={conn.schema}
                      onChange={(v) => patchConn(i, { schema: v })}
                    />
                    <div className="field">
                      <span className="label">只读</span>
                      <input className="input" value="是（必须 readonly: true）" readOnly />
                    </div>
                  </div>
                )}
                <div className="conn-grid">
                  <div className="field">
                    <span className="label">凭证引用 credential_ref</span>
                    <input className="input mono" value={conn.credential_ref || '—'} readOnly />
                  </div>
                  <div className="field">
                    <span className="label">凭证</span>
                    <div className="cred-row">
                      {!conn.credential_ref ? (
                        <span>不需要凭证</span>
                      ) : configured.includes(conn.credential_ref) ? (
                        <>
                          <LockOutlined /> 已配置 · 不回显
                        </>
                      ) : (
                        <span className="status amber">
                          <span className="dot" />
                          未配置
                        </span>
                      )}
                    </div>
                  </div>
                </div>
                {st && !st.ok && st.message && (
                  <div className="callout danger mt-3">
                    <ExclamationCircleOutlined style={{ fontSize: 16, flex: 'none' }} />
                    <div>连通失败：{st.message}</div>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </section>
    </>
  )

  const apisPanel = (
    <section className="sheet" data-testid="pkg-panel-apis">
      <div className="detail-section">
        <div className="section-head">
          <div>
            <div className="section-title">接口（{parsed.apis.length}）</div>
            <div className="section-sub">写接口单独标出风险级别与是否需要本人确认；扫描/导入不会调用写接口。</div>
          </div>
          <button type="button" className="btn-link" onClick={addApi} data-testid="pkg-add-api">
            + 新增接口
          </button>
        </div>
        {parsed.apis.length === 0 && <p className="help">还没有登记接口；接入事项前需要先登记读/写接口。</p>}
        {parsed.apis.map((a, i) => (
          <div className="conn-card" key={i} data-testid={`pkg-api-${i}`}>
            <div className="conn-head">
              <span className="conn-name">{a.name || a.key || `接口 ${i + 1}`}</span>
              <span className="conn-key mono">{a.key || '—'}</span>
              <button
                type="button"
                className="btn-link"
                onClick={() => setRemoveTarget({ kind: 'api', index: i, label: a.key || `接口 ${i + 1}` })}
              >
                移除
              </button>
            </div>
            <div className="conn-grid">
              <TextField label="接口 key" value={a.key} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, key: v } : x)) }))} testid={`pkg-api-key-${i}`} />
              <TextField label="名称" value={a.name} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, name: v } : x)) }))} />
              <SelectField
                label="method"
                value={a.method || 'GET'}
                options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))}
                onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, method: v } : x)) }))}
              />
              <TextField label="路径 path" value={a.path} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, path: v } : x)) }))} testid={`pkg-api-path-${i}`} />
              <SelectField
                label="类型 mode"
                value={a.mode || 'read'}
                options={[
                  { value: 'read', label: 'read（读）' },
                  { value: 'write', label: 'write（写）' },
                ]}
                onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, mode: v } : x)) }))}
              />
              <SelectField
                label="连接 connection"
                value={a.connection}
                options={[{ value: '', label: '（未选择）' }, ...apiConnOptions]}
                onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, connection: v } : x)) }))}
              />
              <SelectField
                label="风险 risk"
                value={a.risk || 'L0'}
                options={['L0', 'L1', 'L2', 'L3'].map((r) => ({ value: r, label: r }))}
                onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, risk: v } : x)) }))}
              />
              <div className="field">
                <span className="label">写接口需本人确认</span>
                <label className="row-flex" style={{ gap: 8, alignItems: 'center', height: 44 }}>
                  <input
                    type="checkbox"
                    checked={!!a.confirm}
                    onChange={(e) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, confirm: e.target.checked } : x)) }))}
                  />
                  <span>confirm = {String(!!a.confirm)}</span>
                </label>
              </div>
              <TextField label="业务对象 object" value={a.object} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, object: v } : x)) }))} />
              <TextField label="权限标识 permission" value={a.permission} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, permission: v } : x)) }))} />
              <TextField label="timeout" type="number" value={a.timeout} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, timeout: v === '' ? 10 : Number(v) } : x)) }))} />
              <TextField label="说明" value={a.description} onChange={(v) => updateParsed((p) => ({ ...p, apis: p.apis.map((x, j) => (j === i ? { ...x, description: v } : x)) }))} />
            </div>
            {(a.input || a.output) && (
              <p className="help mt-2">入参/出参结构已保留；在 YAML 文本里可继续编辑。</p>
            )}
          </div>
        ))}
      </div>
    </section>
  )

  const tablesPanel = (
    <section className="sheet" data-testid="pkg-panel-tables">
      <div className="detail-section">
        <div className="section-head">
          <div>
            <div className="section-title">数据表（{parsed.tables.length}）</div>
            <div className="section-sub">这里改表登记信息；字段由扫描从数据库只读结构生成。</div>
          </div>
          <button type="button" className="btn-link" onClick={addTable} data-testid="pkg-add-table">
            + 新增数据表
          </button>
        </div>
        {parsed.tables.length === 0 && <p className="help">还没有登记数据表；没有表的接入包只能登记接口/事项。</p>}
        {parsed.tables.map((t, i) => (
          <div className="conn-card" key={i} data-testid={`pkg-table-${i}`}>
            <div className="conn-head">
              <span className="conn-name">{t.name || `数据表 ${i + 1}`}</span>
              <span className="conn-key mono">{t.dataset_code || '自动生成 dataset_code'}</span>
              <button
                type="button"
                className="btn-link"
                onClick={() => setRemoveTarget({ kind: 'table', index: i, label: t.name || `数据表 ${i + 1}` })}
              >
                移除
              </button>
            </div>
            <div className="conn-grid">
              <TextField label="表名 name" value={t.name} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, name: v } : x)) }))} testid={`pkg-table-name-${i}`} />
              <SelectField
                label="连接 connection"
                value={t.connection}
                options={[{ value: '', label: '（未选择）' }, ...dbConnOptions]}
                onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, connection: v } : x)) }))}
              />
              <TextField label="schema" value={t.schema} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, schema: v } : x)) }))} />
              <TextField label="业务对象 object" value={t.object} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, object: v } : x)) }))} />
              <TextField label="默认时间字段 time_field" value={t.time_field} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, time_field: v } : x)) }))} />
              <TextField label="dataset_code（可空）" value={t.dataset_code} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, dataset_code: v } : x)) }))} />
              <TextField
                label="所级范围字段 org_fields.station"
                value={t.org_fields?.station}
                onChange={(v) =>
                  updateParsed((p) => ({
                    ...p,
                    tables: p.tables.map((x, j) => {
                      if (j !== i) return x
                      const of = { ...(x.org_fields ?? {}) }
                      if (v.trim()) of.station = v.trim()
                      else delete of.station
                      return { ...x, org_fields: of }
                    }),
                  }))
                }
              />
              <TextField
                label="县级范围字段 org_fields.county"
                value={t.org_fields?.county}
                onChange={(v) =>
                  updateParsed((p) => ({
                    ...p,
                    tables: p.tables.map((x, j) => {
                      if (j !== i) return x
                      const of = { ...(x.org_fields ?? {}) }
                      if (v.trim()) of.county = v.trim()
                      else delete of.county
                      return { ...x, org_fields: of }
                    }),
                  }))
                }
              />
              <TextField label="说明 description" value={t.description} onChange={(v) => updateParsed((p) => ({ ...p, tables: p.tables.map((x, j) => (j === i ? { ...x, description: v } : x)) }))} style={{ gridColumn: '1 / -1' }} />
            </div>
            {Object.keys(t.org_fields ?? {}).some((k) => k !== 'station' && k !== 'county') && (
              <p className="help mt-2">
                其它范围字段已保留：{Object.entries(t.org_fields ?? {}).filter(([k]) => k !== 'station' && k !== 'county').map(([k, v]) => `${k}=${v}`).join('、')}（YAML 里可改）
              </p>
            )}
          </div>
        ))}
      </div>
    </section>
  )

  const metricsPanel = (
    <section className="sheet" data-testid="pkg-panel-metrics">
      <div className="detail-section">
        <div className="section-head">
          <div>
            <div className="section-title">指标口径（{parsed.metrics.length}）</div>
            <div className="section-sub">公式、维度、时间与过滤条件会在重新扫描时按表字段校验；过滤条件在 YAML 文本里编辑。</div>
          </div>
          <button type="button" className="btn-link" onClick={addMetric} data-testid="pkg-add-metric">
            + 新增指标
          </button>
        </div>
        {parsed.metrics.length === 0 && <p className="help">还没有登记指标口径。</p>}
        {parsed.metrics.map((m, i) => (
          <div className="conn-card" key={i} data-testid={`pkg-metric-${i}`}>
            <div className="conn-head">
              <span className="conn-name">{m.name || m.code || `指标 ${i + 1}`}</span>
              <span className="conn-key mono">{m.code || '—'}</span>
              <button
                type="button"
                className="btn-link"
                onClick={() => setRemoveTarget({ kind: 'metric', index: i, label: m.code || `指标 ${i + 1}` })}
              >
                移除
              </button>
            </div>
            <div className="conn-grid">
              <TextField label="指标编码 code" value={m.code} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, code: v } : x)) }))} testid={`pkg-metric-code-${i}`} />
              <TextField label="名称 name" value={m.name} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, name: v } : x)) }))} testid={`pkg-metric-name-${i}`} />
              <TextField label="公式 formula" value={m.formula} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, formula: v } : x)) }))} testid={`pkg-metric-formula-${i}`} />
              <SelectField
                label="来源表 table"
                value={m.table}
                options={[{ value: '', label: '（未选择）' }, ...tableOptions]}
                onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, table: v } : x)) }))}
              />
              <TextField
                label="维度 dimensions（逗号分隔）"
                value={(m.dimensions ?? []).join(', ')}
                onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, dimensions: splitList(v) } : x)) }))}
                testid={`pkg-metric-dimensions-${i}`}
              />
              <TextField label="时间字段 time_field" value={m.time_field} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, time_field: v } : x)) }))} />
              <TextField label="单位 unit" value={m.unit} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, unit: v } : x)) }))} />
              <TextField
                label="同义词 synonyms（逗号分隔）"
                value={(m.synonyms ?? []).join(', ')}
                onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, synonyms: splitList(v) } : x)) }))}
              />
              <TextField label="负责人 owner" value={m.owner} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, owner: v } : x)) }))} />
              <TextField label="业务定义 definition" value={m.definition} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, definition: v } : x)) }))} style={{ gridColumn: '1 / -1' }} />
              <TextField label="说明 description" value={m.description} onChange={(v) => updateParsed((p) => ({ ...p, metrics: p.metrics.map((x, j) => (j === i ? { ...x, description: v } : x)) }))} style={{ gridColumn: '1 / -1' }} />
            </div>
            {(m.filters ?? []).length > 0 && (
              <p className="help mt-2 mono">过滤条件（YAML 里编辑）：{JSON.stringify(m.filters)}</p>
            )}
          </div>
        ))}
      </div>
    </section>
  )

  const casesPanel = (
    <section className="sheet" data-testid="pkg-panel-cases">
      <div className="detail-section">
        <div className="section-head">
          <div>
            <div className="section-title">事项（{parsed.cases.length}）</div>
            <div className="section-sub">槽位、校验与触发关键词等高级字段在 YAML 文本里编辑；这里改常用字段。</div>
          </div>
          <button type="button" className="btn-link" onClick={addCase} data-testid="pkg-add-case">
            + 新增事项
          </button>
        </div>
        {parsed.cases.length === 0 && <p className="help">还没有登记事项；只接数据和指标时可以不填。</p>}
        {parsed.cases.map((c: PackageCase, i) => (
          <div className="conn-card" key={i} data-testid={`pkg-case-${i}`}>
            <div className="conn-head">
              <span className="conn-name">{c.name || c.code || `事项 ${i + 1}`}</span>
              <span className="conn-key mono">{c.code || '—'}</span>
              <button
                type="button"
                className="btn-link"
                onClick={() => setRemoveTarget({ kind: 'case', index: i, label: c.code || c.name || `事项 ${i + 1}` })}
              >
                移除
              </button>
            </div>
            <div className="conn-grid">
              <TextField label="事项编码 code" value={c.code} onChange={(v) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, code: v } : x)) }))} testid={`pkg-case-code-${i}`} />
              <TextField label="名称 name" value={c.name} onChange={(v) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, name: v } : x)) }))} testid={`pkg-case-name-${i}`} />
              <TextField label="说明 description" value={c.description} onChange={(v) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, description: v } : x)) }))} style={{ gridColumn: '1 / -1' }} />
              <TextAreaField
                label="触发说法 examples（一行一条）"
                value={((c.trigger?.examples as string[] | undefined) ?? []).join('\n')}
                onChange={(v) =>
                  updateParsed((p) => ({
                    ...p,
                    cases: p.cases.map((x, j) =>
                      j === i ? { ...x, trigger: { ...(x.trigger ?? {}), examples: splitList(v.replace(/\n+/g, '\n')) } } : x
                    ),
                  }))
                }
                testid={`pkg-case-examples-${i}`}
              />
              <TextField label="读接口 read.action_id" value={c.read?.action_id} onChange={(v) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, read: { ...(x.read ?? {}), action_id: v } } : x)) }))} />
              <TextField label="写接口 write.action_id" value={c.write?.action_id} onChange={(v) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, write: { ...(x.write ?? {}), action_id: v } } : x)) }))} />
              <TextField
                label="确认单标题 confirm.title"
                value={typeof c.confirm?.title === 'string' ? c.confirm.title : ''}
                onChange={(v) =>
                  updateParsed((p) => ({
                    ...p,
                    cases: p.cases.map((x, j) => (j === i ? { ...x, confirm: { ...(x.confirm ?? {}), title: v } } : x)),
                  }))
                }
              />
              <div className="field">
                <span className="label">启用</span>
                <label className="row-flex" style={{ gap: 8, alignItems: 'center', height: 44 }}>
                  <input
                    type="checkbox"
                    checked={c.enabled !== false}
                    onChange={(e) => updateParsed((p) => ({ ...p, cases: p.cases.map((x, j) => (j === i ? { ...x, enabled: e.target.checked } : x)) }))}
                  />
                  <span>{c.enabled !== false ? '启用' : '停用'}</span>
                </label>
              </div>
            </div>
            <p className="help mt-2">
              槽位 {(c.slots ?? []).length} 个 · 校验 {(c.validate ?? []).length} 条 · 知识查询 {(c.knowledge ?? []).length} 条（YAML 里编辑）
            </p>
          </div>
        ))}
      </div>
    </section>
  )

  const permissionsPanel = (
    <section className="sheet" data-testid="pkg-panel-permissions">
      <div className="detail-section">
        <div className="section-head">
          <div>
            <div className="section-title">权限（只读）</div>
            <div className="section-sub">功能码授予与数据策略在 YAML 文本里编辑；导入后会 upsert 并发布 permissions 配置。</div>
          </div>
          <button type="button" className="btn-link" onClick={() => switchTab('yaml')}>
            切到 YAML 文本
          </button>
        </div>
        <div className="t-sub" style={{ marginBottom: 6 }}>
          功能码授予（{permFns.length}）
        </div>
        {permFns.length === 0 ? (
          <p className="help">没有配置功能码授予；不会改动现有权限。</p>
        ) : (
          <table className="table compact" data-testid="pkg-perm-functions">
            <thead>
              <tr>
                <th>角色</th>
                <th>功能码</th>
                <th>允许</th>
              </tr>
            </thead>
            <tbody>
              {permFns.map((f, i) => (
                <tr key={i}>
                  <td className="mono">{f.role_code ?? '—'}</td>
                  <td className="mono">{f.function_code ?? '—'}</td>
                  <td>{f.allowed === false ? '否' : '是'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <div className="t-sub" style={{ margin: '16px 0 6px' }}>
          数据策略（{permPols.length}）
        </div>
        {permPols.length === 0 ? (
          <p className="help">没有配置数据范围/脱敏策略。</p>
        ) : (
          <table className="table compact" data-testid="pkg-perm-policies">
            <thead>
              <tr>
                <th>主体</th>
                <th>表 / 数据集</th>
                <th>范围</th>
                <th>行上限</th>
                <th>启用</th>
              </tr>
            </thead>
            <tbody>
              {permPols.map((p, i) => (
                <tr key={i}>
                  <td>
                    {p.subject_type ?? '—'} · {p.subject_value || '—'}
                  </td>
                  <td className="mono">{p.table || '—'}</td>
                  <td>{p.scope_kind || '—'}</td>
                  <td>{p.row_limit ?? '—'}</td>
                  <td>{p.enabled === false ? '否' : '是'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  )

  const yamlPanel = (
    <section className="sheet" data-testid="pkg-panel-yaml">
      <div className="detail-section" style={{ padding: '16px 20px' }}>
        <div className="row-flex" style={{ justifyContent: 'space-between', marginBottom: 10 }}>
          <div className="section-title">
            {pkg.filename || '接入包'} <span className="tag line">{String(pkg.raw_format || 'yaml').toUpperCase()}</span>
          </div>
          <span className="tag line">{dirty ? '表单有未保存改动，已按表单内容重新生成' : '可编辑 · 保存时生效'}</span>
        </div>
        <textarea
          className="input"
          value={yamlText}
          spellCheck={false}
          aria-label="接入包文本"
          data-testid="pkg-yaml-text"
          style={{
            width: '100%',
            minHeight: 520,
            fontSize: 13,
            lineHeight: 1.72,
            fontFamily: 'var(--font-mono)',
            background: '#FBFCFA',
            resize: 'vertical',
          }}
          onChange={(e) => {
            setYamlText(e.target.value)
            setYamlDirty(true)
            setSaveError(null)
          }}
        />
        <p className="help mt-3">
          {String(pkg.raw_format || '').toLowerCase() === 'json'
            ? '当前版本原文是 JSON；保存按 JSON 校验。'
            : 'YAML 里凭证仍只写引用名（credential_ref）；真实账号密码只在「连接」标签单独提交，加密保存、不回显。'}
        </p>
        <div className="v-warn mt-2">
          <ExclamationCircleOutlined /> YAML 改动只在保存时生效；切回其他标签会丢弃未保存的文本改动。保存前会校验必填项、引用与接口路径。
        </div>
      </div>
    </section>
  )

  let activePanel: ReactNode
  if (tab === 'connections') activePanel = connectionsPanel
  else if (tab === 'apis') activePanel = apisPanel
  else if (tab === 'tables') activePanel = tablesPanel
  else if (tab === 'metrics') activePanel = metricsPanel
  else if (tab === 'cases') activePanel = casesPanel
  else if (tab === 'permissions') activePanel = permissionsPanel
  else activePanel = yamlPanel

  const contentCounts = {
    apis: parsed.apis.length,
    tables: parsed.tables.length,
    metrics: parsed.metrics.length,
    cases: parsed.cases.length,
    permissions: permFns.length + permPols.length,
    acceptance: (parsed.acceptance_questions ?? []).length,
  }

  return (
    <div className="console-page wizard-page" data-testid="pkg-page">
      {back}
      <div className="page-head">
        <div>
          <h1>编辑接入包</h1>
          <p className="page-sub">
            {system.name} · {system.code} · 当前查看 v{pkg.version_no}
            {pkg.import_status === 'imported' ? ' · 已接入' : pkg.import_status === 'partial' ? ' · 部分接入' : ' · 未接入/待导入'}
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn btn-secondary"
            disabled={scanning || saving}
            data-testid="pkg-rescan"
            onClick={() => void rescan()}
          >
            <ReloadOutlined /> {scanning ? '扫描中…' : '重新扫描'}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={saving || scanning}
            data-testid="pkg-save-top"
            onClick={() => setConfirmSave(true)}
          >
            {saving ? '正在保存…' : '保存为新版本'}
          </button>
        </div>
      </div>

      {saveError && <ErrCallout label="保存失败" err={saveError} testid="package-save-error" />}
      {scanError && <ErrCallout label="扫描请求失败" err={scanError} testid="package-scan-error" />}
      {importError && <ErrCallout label="导入失败" err={importError} testid="package-import-error" />}
      {pkg.attachments && pkg.attachments.length > 0 && (
        <div className="callout amber mb-4" data-testid="package-attachments-note">
          <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
          <div>
            当前版本带 {pkg.attachments.length} 个 Excel 附件。保存新版本不会保留附件原文件；附件里合并出的指标已在当前内容中，会保留。
          </div>
        </div>
      )}

      <div className="pkg-tabs" role="tablist">
        {TABS.map((t) => (
          <a
            key={t.key}
            href={`#${t.key}`}
            className={`pkg-tab ${tab === t.key ? 'active' : ''}`}
            role="tab"
            aria-selected={tab === t.key}
            data-testid={`pkg-tab-${t.key}`}
            onClick={(e) => {
              e.preventDefault()
              switchTab(t.key)
            }}
          >
            {t.label}
          </a>
        ))}
      </div>

      <div className="pkg-grid">
        <div className="stack">{activePanel}</div>
        <aside className="stack">
          <section className="side-card" style={{ background: '#fff' }}>
            <h4>保存与版本</h4>
            <div className="summary-list">
              <div className="summary-row">
                <span className="k">当前查看</span>
                <span className="v">
                  <span className="mono">v{pkg.version_no}</span> {String(pkg.raw_format || 'yaml').toUpperCase()}
                  <small>{dirty || yamlDirty ? '有未保存改动' : '未修改'}</small>
                </span>
              </div>
              <div className="summary-row">
                <span className="k">保存为新版本</span>
                <span className="v">
                  <span className="mono">v{nextVersion}</span>
                  <small>保存后自动重新扫描</small>
                </span>
              </div>
            </div>
            {scanOk ? (
              <div className="v-ok" data-testid="package-scan-ok">
                <CheckCircleOutlined /> 扫描通过：
                {report?.summary?.connections ?? 0} 个连接 / {report?.summary?.tables ?? 0} 张表 / {report?.summary?.metrics ?? 0} 个指标
              </div>
            ) : (
              <div className="v-warn" data-testid="package-scan-warn">
                <ExclamationCircleOutlined /> {scanErrors.length ? `扫描有 ${scanErrors.length} 个错误：${scanErrors[0]}` : '尚未扫描通过'}
              </div>
            )}
            <div className="callout pine" style={{ margin: '10px 0 12px' }}>
              <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
              <div>保存生成 v{nextVersion}；重新扫描只更新扫描报告，不会立即改变已接入的配置。</div>
            </div>
            <div className="cc-actions">
              <button
                type="button"
                className="btn btn-secondary"
                disabled={!dirtyAny || saving}
                data-testid="pkg-cancel"
                onClick={() => void reloadCurrent()}
              >
                取消修改
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={saving || scanning}
                data-testid="pkg-save-side"
                onClick={() => setConfirmSave(true)}
              >
                保存为新版本
              </button>
            </div>
          </section>

          <section className="side-card" data-testid="package-import-card">
            <h4>导入与生效</h4>
            <div className="summary-list">
              <div className="summary-row">
                <span className="k">导入状态</span>
                <span className="v">
                  <span
                    className={`tag ${
                      pkg.import_status === 'imported'
                        ? 'green'
                        : pkg.import_status === 'partial'
                          ? 'amber'
                          : 'line'
                    }`}
                    data-testid="pkg-import-status"
                  >
                    {IMPORT_STATUS_LABEL[pkg.import_status || 'pending'] ??
                      pkg.import_status ??
                      '待确认接入'}
                  </span>
                  {pkg.imported_at ? <small> {fmtTime(pkg.imported_at)} 导入</small> : null}
                </span>
              </div>
            </div>
            <div className="callout pine" style={{ margin: '10px 0 12px' }} data-testid="pkg-import-note">
              <InfoCircleOutlined style={{ fontSize: 18, flex: 'none' }} />
              <div>
                确认导入会把本版本（v{pkg.version_no}）的数据源、数据集、字段、指标口径、规则、事项与权限发布生效，并把系统的当前接入包切到本版本。
              </div>
            </div>
            {!scanOk && (
              <div className="v-warn" data-testid="pkg-import-hint">
                <ExclamationCircleOutlined />{' '}
                {report
                  ? `扫描报告还有 ${scanErrors.length || 1} 个错误：先补全凭证/修正错误并重新扫描，通过后才能导入。`
                  : '尚未扫描通过：先点「重新扫描」或「保存为新版本」，通过后才能导入。'}
              </div>
            )}
            {scanOk && dirtyAny && (
              <div className="v-warn" data-testid="pkg-import-hint-dirty">
                <ExclamationCircleOutlined /> 当前有未保存修改：先保存为新版本并重新扫描通过后再导入（导入只针对当前已保存的 v
                {pkg.version_no}）。
              </div>
            )}
            <button
              type="button"
              className={`btn ${alreadyImported ? 'btn-secondary' : 'btn-primary'}`}
              style={{ width: '100%', marginTop: 10 }}
              disabled={!canImport}
              data-testid="pkg-import"
              onClick={() => setConfirmImport(true)}
            >
              {importing ? '正在导入…' : alreadyImported ? '重新导入此版本' : '确认导入此版本'}
            </button>
            <p className="help mt-3">
              导入是幂等的：已存在的按包内容更新；不调用业务写接口，也不修改业务数据。导入后可在业务系统、指标口径等页面查看。
            </p>
            {importResultShown && (
              <div className="mt-3" data-testid="pkg-import-result">
                <div className="pkg-stats" data-testid="pkg-import-created">
                  {[
                    ['数据源', 'sources'],
                    ['数据集', 'datasets'],
                    ['指标', 'metrics'],
                    ['规则', 'rules'],
                    ['验收问题', 'acceptance_questions'],
                    ['事项', 'cases'],
                  ].map(([label, key]) => {
                    const created = importResultShown.created?.[key] ?? []
                    const updated = importResultShown.updated?.[key] ?? []
                    return (
                      <div key={key}>
                        <div className="k">{label}</div>
                        <div className="v">{created.length}</div>
                        <div className="t-sub">更新 {updated.length}</div>
                      </div>
                    )
                  })}
                </div>
                {importResultShown.domains && importResultShown.domains.length > 0 && (
                  <div className="callout pine mt-3" data-testid="pkg-import-domains">
                    <div>
                      已发布配置域：{importResultShown.domains.join('、')}
                      {importResultShown.batch_id ? ` · 发布批次 #${importResultShown.batch_id}` : ''}
                    </div>
                  </div>
                )}
                {(importResultShown.deferred_cases ?? []).length > 0 && (
                  <div className="callout amber mt-3" data-testid="pkg-import-deferred">
                    <div>
                      部分事项未写入：
                      {(importResultShown.deferred_cases ?? [])
                        .map((d) => `${d.code || '—'}：${d.reason || '—'}`)
                        .join('；')}
                    </div>
                  </div>
                )}
              </div>
            )}
          </section>

          <section className="side-card">
            <h4>包内内容</h4>
            <div className="pkg-stats" data-testid="pkg-stats">
              <div>
                <div className="k">接口</div>
                <div className="v">{contentCounts.apis}</div>
              </div>
              <div>
                <div className="k">数据表</div>
                <div className="v">{contentCounts.tables}</div>
              </div>
              <div>
                <div className="k">指标</div>
                <div className="v">{contentCounts.metrics}</div>
              </div>
              <div>
                <div className="k">事项</div>
                <div className="v">{contentCounts.cases}</div>
              </div>
              <div>
                <div className="k">权限</div>
                <div className="v">{contentCounts.permissions}</div>
              </div>
              <div>
                <div className="k">验收问题</div>
                <div className="v">{contentCounts.acceptance}</div>
              </div>
            </div>
            <button type="button" className="btn-link mt-3" onClick={() => switchTab('yaml')}>
              切到 YAML 文本
            </button>
          </section>

          <section className="side-card" data-testid="package-versions">
            <h4>版本列表</h4>
            {packages.length === 0 ? (
              <p className="help">还没有接入包版本。</p>
            ) : (
              <div className="summary-list">
                {packages.map((p) => (
                  <div className="summary-row" key={p.id}>
                    <span className="k">
                      <button
                        type="button"
                        className="btn-link"
                        disabled={switchingId === p.id || saving}
                        data-testid={`pkg-version-${p.version_no}`}
                        onClick={() => requestLoadVersion(p.id)}
                      >
                        v{p.version_no}
                      </button>
                    </span>
                    <span className="v">
                      {p.id === pkg.id ? '当前查看' : ''}
                      <small>
                        {SCAN_STATUS_LABEL[p.scan_status] ?? p.scan_status} ·{' '}
                        {IMPORT_STATUS_LABEL[p.import_status] ?? p.import_status} · {fmtTime(p.created_at)}
                      </small>
                    </span>
                  </div>
                ))}
              </div>
            )}
            <p className="help mt-3">点版本可切回查看；保存会生成系统内的新版本，旧版保留。</p>
          </section>
        </aside>
      </div>

      <Modal
        open={confirmImport}
        title={`确认导入此版本（v${pkg.version_no}）？`}
        okText="确认导入"
        cancelText="取消"
        confirmLoading={importing}
        onCancel={() => (importing ? undefined : setConfirmImport(false))}
        onOk={() => void doImport()}
        data-testid="package-import-modal"
      >
        <div data-testid="package-import-confirm" style={{ lineHeight: 1.9 }}>
          <p style={{ marginTop: 0 }}>
            确认导入会把本版本（v{pkg.version_no}）的数据源、数据集、字段、指标口径、规则、事项与权限发布生效，并把「
            {system.name}」的当前接入包切到本版本。
          </p>
          <p>不会调用业务写接口，也不会修改业务数据；重复导入是幂等的（已存在的按包内容更新）。</p>
          <p className="help" style={{ marginBottom: 0 }}>
            {system.code} · 扫描通过 · {report?.summary?.connections ?? 0} 个连接 /{' '}
            {report?.summary?.tables ?? 0} 张表 / {report?.summary?.metrics ?? 0} 个指标
          </p>
        </div>
      </Modal>

      <Modal
        open={confirmSave}
        title={`保存为 v${nextVersion} 新版本？`}
        okText="保存为新版本"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => (saving ? undefined : setConfirmSave(false))}
        onOk={() => void saveNewVersion()}
        data-testid="package-save-modal"
      >
        <div data-testid="package-save-confirm" style={{ lineHeight: 1.9 }}>
          <p style={{ marginTop: 0 }}>
            保存后会生成 v{nextVersion} 并自动重新扫描；旧版本保留。不会修改业务数据。
          </p>
          <p>已接入的配置不会立即改变；确认导入新版本后才会生效。</p>
          <p className="help" style={{ marginBottom: 0 }}>
            {tab === 'yaml' ? '本次保存采用 YAML/JSON 文本内容。' : '本次保存采用当前表单内容并自动生成文本。'}
            {hasCredInput ? ' 已填写的凭证会一并加密保存（不回显）。' : ''}
          </p>
        </div>
      </Modal>

      <Modal
        open={pendingVersionId !== null}
        title="放弃未保存的修改并切换版本？"
        okText="放弃修改并切换"
        cancelText="留在当前版本"
        onCancel={() => setPendingVersionId(null)}
        onOk={() => {
          const id = pendingVersionId
          setPendingVersionId(null)
          if (id) void loadPackageVersion(id)
        }}
        data-testid="package-version-switch-modal"
      >
        <p style={{ margin: 0, lineHeight: 1.8 }}>当前表单/YAML 有未保存修改，切换版本会丢弃这些修改；旧版本不会被改动。</p>
      </Modal>

      <Modal
        open={!!removeTarget}
        title={`从接入包中移除${removeTarget ? REMOVE_LABEL[removeTarget.kind] : ''}？`}
        okText="移除"
        cancelText="取消"
        okButtonProps={{ danger: true }}
        onCancel={() => setRemoveTarget(null)}
        onOk={doRemove}
        data-testid="package-remove-modal"
      >
        <p style={{ margin: 0, lineHeight: 1.8 }}>
          将移除{removeTarget ? REMOVE_LABEL[removeTarget.kind] : ''}「{removeTarget?.label ?? ''}」。只改当前表单，保存为新版本后才生效；旧版本仍保留。
        </p>
      </Modal>
    </div>
  )
}
