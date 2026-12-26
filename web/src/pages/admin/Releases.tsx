import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  DOMAIN_LABEL,
  RELEASE_DOMAINS,
  releaseAdminApi,
  type ActiveRelease,
  type ReleaseRow,
} from '../../api/admin/releases'

const { Text } = Typography
const PAGE_SIZE = 20

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const shortId = (v: string, n = 8) => (v ? v.slice(0, n) : '—')
const shortHash = (v: string, n = 12) => (v ? v.slice(0, n) : '—')

export default function Releases() {
  const navigate = useNavigate()
  const { message } = App.useApp()

  const [active, setActive] = useState<ActiveRelease[]>([])
  const [activeLoading, setActiveLoading] = useState(true)
  const [rows, setRows] = useState<ReleaseRow[]>([])
  const [total, setTotal] = useState(0)
  const [listLoading, setListLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [forbidden, setForbidden] = useState(false)

  const [domainFilter, setDomainFilter] = useState<string>('')
  const [page, setPage] = useState(1)

  const [pickDomains, setPickDomains] = useState<string[]>([])
  const [note, setNote] = useState('')
  const [publishing, setPublishing] = useState(false)
  const [busyBatch, setBusyBatch] = useState<string>('')
  const [lastResult, setLastResult] = useState<string>('')

  const loadList = useCallback(async (domain: string, p: number) => {
    setListLoading(true)
    try {
      const params: { limit: number; offset: number; domain?: string } = {
        limit: PAGE_SIZE,
        offset: (p - 1) * PAGE_SIZE,
      }
      if (domain) params.domain = domain
      const r = await releaseAdminApi.list(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      if (e?.status === 403) setForbidden(true)
      else setError({ msg: e?.message || '请稍后再试', status: e?.status })
    } finally {
      setListLoading(false)
    }
  }, [])

  const loadActive = useCallback(async () => {
    setActiveLoading(true)
    try {
      const r = await releaseAdminApi.active()
      setActive(r.items ?? [])
      setError(null)
    } catch (e: any) {
      if (e?.status === 403) setForbidden(true)
      else setError({ msg: e?.message || '请稍后再试', status: e?.status })
    } finally {
      setActiveLoading(false)
    }
  }, [])

  const reloadAll = useCallback(async () => {
    await Promise.all([loadActive(), loadList(domainFilter, page)])
  }, [loadActive, loadList, domainFilter, page])

  useEffect(() => {
    void loadActive()
  }, [loadActive])

  useEffect(() => {
    void loadList(domainFilter, page)
  }, [loadList, domainFilter, page])

  const publish = () => {
    if (!pickDomains.length) return
    Modal.confirm({
      title: `确认发布 ${pickDomains.length} 个域的配置？`,
      width: 520,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="release-confirm">
          <div>域：{pickDomains.map((d) => `${DOMAIN_LABEL[d] ?? d}（${d}）`).join('、')}</div>
          <div>备注：{note || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            发布会生成不可变快照并立即切到最新版本；回滚只能指向历史批次，不会删除旧快照。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      onOk: async () => {
        setPublishing(true)
        try {
          const r = await releaseAdminApi.publish(pickDomains, note.trim())
          const parts = (r.releases ?? []).map(
            (x) => `${DOMAIN_LABEL[x.domain] ?? x.domain} v${x.version_no}（${shortHash(x.checksum)}）`
          )
          message.success(`已发布：批次 ${shortId(r.batch_id || '')}，${parts.join('、')}`)
          setLastResult(
            `发布成功 · 批次 ${r.batch_id} · ${parts.join('、')}`
          )
          setPickDomains([])
          setNote('')
          await reloadAll()
        } catch (e: any) {
          message.error(e?.message || '发布失败，请稍后再试')
          throw e
        } finally {
          setPublishing(false)
        }
      },
    })
  }

  const rollback = (batchId: string, domainsText: string) => {
    Modal.confirm({
      title: `确认回滚批次 ${shortId(batchId)}？`,
      width: 520,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rollback-confirm">
          <div>会把该批次涉及的域（{domainsText}）的生效版本指回本批次对应的 release。</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>不删除任何历史快照；已经生效的域不会重复变更。</div>
        </div>
      ),
      okText: '确认回滚',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        setBusyBatch(batchId)
        try {
          const r = await releaseAdminApi.rollback(batchId)
          const changed = (r.changed ?? []).map(
            (c) => `${DOMAIN_LABEL[c.domain] ?? c.domain} → v${c.version_no}`
          )
          const same = (r.already_active ?? []).map((c) => DOMAIN_LABEL[c.domain] ?? c.domain)
          message.success(`回滚完成：${changed.length ? changed.join('、') : '没有需要变更的域'}`)
          setLastResult(
            `回滚批次 ${r.batch_id}：变更 ${changed.length ? changed.join('、') : '无'}；已是当前版本 ${same.length ? same.join('、') : '无'}`
          )
          await reloadAll()
        } catch (e: any) {
          if (e?.status === 404) message.error('没有这个发布批次')
          else message.error(e?.message || '回滚失败，请稍后再试')
          throw e
        } finally {
          setBusyBatch('')
        }
      },
    })
  }

  if (forbidden) {
    return (
      <Page title="配置发布">
        <div data-testid="release-forbidden">
          <PageState
            kind="forbidden"
            text="没有权限访问配置发布"
            hint="需要功能码 office.admin.config；请联系管理员。"
          />
        </div>
      </Page>
    )
  }

  const activeCols: ColumnsType<ActiveRelease> = [
    {
      title: '域',
      dataIndex: 'domain',
      width: 130,
      render: (v: string) => (
        <span>
          <Tag color="blue" style={{ marginInlineEnd: 4 }}>
            {DOMAIN_LABEL[v] ?? v}
          </Tag>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {v}
          </Text>
        </span>
      ),
    },
    { title: '版本', dataIndex: 'version_no', width: 70, render: (v: number) => `v${v}` },
    {
      title: 'checksum',
      dataIndex: 'checksum',
      width: 160,
      render: (v: string) => (
        <Tooltip title={v}>
          <Text code style={{ fontSize: 12 }}>
            {shortHash(v)}
          </Text>
        </Tooltip>
      ),
    },
    {
      title: '批次',
      dataIndex: 'batch_id',
      width: 120,
      render: (v: string) => (
        <Tooltip title={v}>
          <Text style={{ fontSize: 12 }}>{shortId(v)}</Text>
        </Tooltip>
      ),
    },
    { title: '发布人', dataIndex: 'published_by', width: 100, render: (v?: string) => v || '—' },
    { title: '发布时间', dataIndex: 'published_at', width: 150, render: (v?: string | null) => fmt(v) },
    { title: '备注', dataIndex: 'note', render: (v: string | null) => v || '—' },
  ]

  const historyCols: ColumnsType<ReleaseRow> = [
    {
      title: '批次',
      dataIndex: 'batch_id',
      width: 120,
      render: (v: string) => (
        <Tooltip title={v}>
          <Text style={{ fontSize: 12 }}>{shortId(v)}</Text>
        </Tooltip>
      ),
    },
    {
      title: '域',
      dataIndex: 'domain',
      width: 130,
      render: (v: string) => (
        <span>
          <Tag color="blue" style={{ marginInlineEnd: 4 }}>
            {DOMAIN_LABEL[v] ?? v}
          </Tag>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {v}
          </Text>
        </span>
      ),
    },
    { title: '版本', dataIndex: 'version_no', width: 70, render: (v: number) => `v${v}` },
    {
      title: 'checksum',
      dataIndex: 'checksum',
      width: 160,
      render: (v: string) => (
        <Tooltip title={v}>
          <Text code style={{ fontSize: 12 }}>
            {shortHash(v)}
          </Text>
        </Tooltip>
      ),
    },
    {
      title: '当前生效',
      dataIndex: 'is_active',
      width: 90,
      render: (v: boolean) => (v ? <Tag color="green">生效中</Tag> : <Tag>历史</Tag>),
    },
    { title: '备注', dataIndex: 'note', width: 150, render: (v: string | null) => v || '—' },
    { title: '发布人', dataIndex: 'published_by', width: 100, render: (v?: string | null) => v || '—' },
    {
      title: '发布时间',
      dataIndex: 'published_at',
      width: 150,
      render: (v?: string | null, r?: ReleaseRow) => fmt(v || r?.created_at),
    },
    {
      title: '操作',
      key: 'action',
      width: 110,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          danger
          loading={busyBatch === r.batch_id}
          aria-label={`回滚批次 ${r.batch_id}`}
          onClick={() => {
            const batchRows = rows.filter((x) => x.batch_id === r.batch_id)
            const txt = [...new Set(batchRows.map((x) => DOMAIN_LABEL[x.domain] ?? x.domain))].join('、')
            rollback(r.batch_id, txt)
          }}
        >
          回滚本批次
        </Button>
      ),
    },
  ]

  return (
    <Page
      title="配置发布 / 回滚"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/permissions')}>权限</Button>
          <Button onClick={() => void reloadAll()} loading={activeLoading || listLoading}>
            刷新
          </Button>
        </Space>
      }
    >
      <div data-testid="admin-releases">
        {error && (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 12 }}
            message={error.msg}
            action={
              <Button size="small" onClick={() => void reloadAll()}>
                重试
              </Button>
            }
          />
        )}
        {lastResult && (
          <Alert
            type="success"
            showIcon
            style={{ marginBottom: 12 }}
            message={lastResult}
            closable
            onClose={() => setLastResult('')}
          />
        )}

        <Card
          size="small"
          title={`当前生效（${active.length} 个域）`}
          style={{ marginBottom: 12 }}
          data-testid="release-active-card"
        >
          {active.length === 0 && !activeLoading ? (
            <PageState kind="empty" text="还没有发布过任何配置（未发布时各模块走默认口径）" />
          ) : (
            <Table<ActiveRelease>
              size="small"
              rowKey="domain"
              loading={activeLoading}
              columns={activeCols}
              dataSource={active}
              pagination={false}
              scroll={{ x: 900 }}
            />
          )}
        </Card>

        <Card size="small" title="按域发布" style={{ marginBottom: 12 }}>
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Checkbox.Group
              value={pickDomains}
              onChange={(v) => setPickDomains(v as string[])}
              options={RELEASE_DOMAINS.map((d) => ({
                value: d,
                label: `${DOMAIN_LABEL[d] ?? d}（${d}）`,
              }))}
            />
            <Space wrap>
              <Input
                placeholder="发布备注（可选）"
                style={{ width: 320 }}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                aria-label="发布备注"
              />
              <Button
                type="primary"
                data-testid="release-publish"
                disabled={!pickDomains.length}
                loading={publishing}
                onClick={publish}
              >
                发布所选域
              </Button>
              <Text type="secondary" style={{ fontSize: 12 }}>
                发布前会弹确认；未选域时不能发布。
              </Text>
            </Space>
          </Space>
        </Card>

        <Card
          size="small"
          title={`发布记录（共 ${total} 条）`}
          extra={
            <Select
              allowClear
              placeholder="按域筛选"
              style={{ width: 180 }}
              value={domainFilter || undefined}
              onChange={(v) => {
                setPage(1)
                setDomainFilter(v ?? '')
              }}
              options={RELEASE_DOMAINS.map((d) => ({ value: d, label: `${DOMAIN_LABEL[d] ?? d}（${d}）` }))}
              aria-label="发布记录按域筛选"
            />
          }
        >
          {!listLoading && !error && rows.length === 0 ? (
            <PageState kind="empty" text="还没有发布记录" />
          ) : (
            <Table<ReleaseRow>
              size="small"
              rowKey="id"
              loading={listLoading}
              columns={historyCols}
              dataSource={rows}
              scroll={{ x: 1150 }}
              pagination={{
                current: page,
                pageSize: PAGE_SIZE,
                total,
                showSizeChanger: false,
                onChange: (p) => setPage(p),
              }}
            />
          )}
        </Card>
      </div>
    </Page>
  )
}
