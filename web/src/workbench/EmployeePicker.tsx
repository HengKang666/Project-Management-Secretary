import { useEffect, useRef, useState } from 'react'
import { Avatar, Button, Checkbox, Input, Spin, Tag } from 'antd'
import { SearchOutlined, UserOutlined } from '@ant-design/icons'
import { employeeApi, type ApiEmployee } from './chatApi'

/**
 * 从业务库搜人（`GET /api/chat/employees`）。
 *
 * - 输入 ≥1 个字，防抖 300ms 再发请求；空输入不发
 * - 结果行显示「姓名 + 登录名 + 部门」，底部留**手输登录名回车添加**的兜底，
 *   接口挂了也能加人（后端会校验工号是否存在）
 * - 部门名直接用接口返回的 `dept_name`；暂时为空就显示 `#部门id`，不再调已下线接口
 */
export default function EmployeePicker({
  mode,
  exclude = [],
  selected = [],
  busy = false,
  onAddLogin,
  onToggle,
}: {
  mode: 'single' | 'multi'
  /** 已在本群的人：置灰 / 显示「已在群」 */
  exclude?: string[]
  /** multi 模式下已勾选的人 */
  selected?: string[]
  busy?: boolean
  /** 单选用：点「添加」或手输回车后回调；也用于兜底输入 */
  onAddLogin: (login: string) => void
  /** 多选用：勾选/取消 */
  onToggle?: (emp: ApiEmployee, on: boolean) => void
}) {
  const [q, setQ] = useState('')
  const [rows, setRows] = useState<ApiEmployee[]>([])
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [direct, setDirect] = useState('')
  const seqRef = useRef(0)

  useEffect(() => {
    const kw = q.trim()
    if (!kw) {
      setRows([])
      setErr('')
      setLoading(false)
      return
    }
    const id = ++seqRef.current
    setLoading(true)
    const timer = window.setTimeout(() => {
      employeeApi
        .search(kw, 20)
        .then((r) => {
          if (id !== seqRef.current) return
          setRows(r.items ?? [])
          setErr('')
        })
        .catch((e: any) => {
          if (id !== seqRef.current) return
          setRows([])
          setErr(e?.status === 503 ? '员工库不可用，稍后再试' : e?.message || '搜索失败')
        })
        .finally(() => {
          if (id === seqRef.current) setLoading(false)
        })
    }, 300)
    return () => window.clearTimeout(timer)
  }, [q])

  const deptLabel = (emp: ApiEmployee) => {
    if (emp.dept_name) return emp.dept_name
    if (emp.dept_id != null) return `#${emp.dept_id}`
    return '部门未知'
  }

  const addDirect = () => {
    const v = direct.trim()
    if (!v) return
    onAddLogin(v)
    setDirect('')
  }

  return (
    <div className="wb-emp">
      <Input
        allowClear
        size="small"
        prefix={<SearchOutlined style={{ color: '#bfbfbf' }} />}
        placeholder="搜姓名或登录名，输入即搜"
        aria-label="搜索员工"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />

      {loading && (
        <div className="wb-emp-hint">
          <Spin size="small" /> 搜索中…
        </div>
      )}
      {!loading && !!err && <div className="wb-emp-err">{err}</div>}
      {!loading && !!q.trim() && !err && rows.length === 0 && (
        <div className="wb-emp-hint">没有匹配的员工</div>
      )}

      <div className="wb-emp-list">
        {rows.map((emp) => {
        const inGroup = exclude.includes(emp.login)
        const checked = selected.includes(emp.login)
        return (
          <div className="wb-emp-row" key={emp.login}>
            <Avatar size={26} icon={<UserOutlined />} style={{ background: '#d6e4ff', color: '#1677ff' }} />
            <div className="wb-emp-main">
              <div className="wb-emp-name">{emp.name || emp.login}</div>
              <div className="wb-emp-sub">
                {emp.login} · {deptLabel(emp)}
              </div>
            </div>
            {mode === 'single' ? (
              inGroup ? (
                <Tag style={{ marginInlineEnd: 0 }}>已在群</Tag>
              ) : (
                <Button size="small" type="primary" disabled={busy} onClick={() => onAddLogin(emp.login)}>
                  添加
                </Button>
              )
            ) : (
              <Checkbox
                checked={inGroup || checked}
                disabled={inGroup || busy}
                onChange={(e) => onToggle?.(emp, e.target.checked)}
              />
            )}
          </div>
        )
      })}
      </div>

      <div className="wb-emp-direct">
        <Input
          size="small"
          value={direct}
          onChange={(e) => setDirect(e.target.value)}
          onPressEnter={addDirect}
          placeholder="或直接输入登录名，回车添加"
          aria-label="直接输入登录名"
        />
      </div>
    </div>
  )
}
