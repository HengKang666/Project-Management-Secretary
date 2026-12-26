import { useEffect, useState } from 'react'
import { ArrowLeftOutlined, CheckOutlined, DoubleRightOutlined, EditOutlined, EyeOutlined, FileTextOutlined, NotificationOutlined, VerticalAlignMiddleOutlined } from '@ant-design/icons'
import { Button, Empty, Popconfirm, Segmented, Tag, Typography } from 'antd'
import { STATUS, type ConvKind, type PanelTab, type Task } from './model'
import AdviceBlock from './AdviceBlock'
import TaskProcess from './TaskProcess'

const TABS: { value: PanelTab; label: string }[] = [
  { value: 'conv', label: '本群' },
  { value: 'mine', label: '我的待办' },
  { value: 'sent', label: '我发出的' },
]

const EMPTY_LIVE: Record<PanelTab, string> = {
  conv: '这个群里还没有任务。有人给出明确的交付和时间，秘书会在这里列出待确认的卡片。',
  mine: '没有要我办的事。确认过的任务会进这里，按截止时间排。',
  sent: '我还没安排过任务。',
}

const EMPTY_MOCK: Record<PanelTab, string> = {
  conv: '这个群里还没有任务。有人给出明确的交付和时间，秘书会在这里列出来。',
  mine: '没有要我办的事。确认过的任务会进这里。',
  sent: '我还没安排过任务。',
}

export default function TaskPanel({
  tab,
  convKind,
  onTab,
  lists,
  picked,
  onPick,
  onBack,
  onJump,
  readonly,
  live,
  busyId,
  convName,
  onConfirm,
  onEdit,
  onIgnore,
  onReceipt,
  onUrge,
  onDone,
  onCancel,
  onCollapse,
}: {
  tab: PanelTab
  convKind: ConvKind
  onTab: (t: PanelTab) => void
  lists: Record<PanelTab, Task[]>
  picked: Task | null
  onPick: (task: Task) => void
  onBack: () => void
  onJump: (task: Task) => void
  readonly: boolean
  live: boolean
  busyId: string
  convName: (id: string) => string
  onConfirm: (task: Task) => void
  onEdit: (task: Task) => void
  onIgnore: (task: Task) => void
  onReceipt: (task: Task) => void
  onUrge: (task: Task) => void
  onDone: (task: Task) => void
  /** 撤回我发出的未关闭任务 */
  onCancel: (task: Task) => void
  /** 收起右栏，把宽度让给消息区 */
  onCollapse: () => void
}) {
  const convLabel = convKind === 'group' ? '本群' : '本会话'

  if (picked) {
    return (
      <TaskDetail
        task={picked}
        readonly={readonly}
        live={live}
        busy={busyId === picked.id}
        convName={convName}
        onBack={onBack}
        onJump={onJump}
        onConfirm={onConfirm}
        onEdit={onEdit}
        onIgnore={onIgnore}
        onReceipt={onReceipt}
        onUrge={onUrge}
        onDone={onDone}
        onCancel={onCancel}
        onCollapse={onCollapse}
      />
    )
  }

  const list = lists[tab]
  const empty = (live ? EMPTY_LIVE : EMPTY_MOCK)[tab]

  return (
    <>
      <div className="wb-head">
        <span className="wb-title">任务</span>
        <span className="wb-head-note">{list.length} 条</span>
        <Button
          size="small"
          type="text"
          icon={<DoubleRightOutlined />}
          onClick={onCollapse}
          aria-label="收起右栏"
          style={{ marginLeft: 'auto' }}
        />
      </div>

      <div className="wb-side-tabs">
        <Segmented
          block
          size="small"
          value={tab}
          onChange={(v) => onTab(v as PanelTab)}
          options={TABS.map((t) => ({
            value: t.value,
            label: `${t.value === 'conv' ? convLabel : t.label} ${lists[t.value].length}`,
          }))}
        />
      </div>

      <div className="wb-scroll">
        {list.length === 0 && (
          <div style={{ paddingTop: 48 }}>
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={<span className="kb-hint">{empty}</span>} />
          </div>
        )}
        {list.map((t) => (
          <div
            key={t.id}
            className="wb-task-item"
            onClick={() => onPick(t)}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onPick(t)
            }}
          >
            <div className="wb-task-item-top">
              <Tag color={STATUS[t.status].color} style={{ marginInlineEnd: 0 }}>
                {STATUS[t.status].text}
              </Tag>
              {t.overdue && (
                <Tag color="red" style={{ marginInlineEnd: 0 }}>
                  逾期
                </Tag>
              )}
              {(t.voucherCount ?? 0) > 0 && (
                <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                  凭证 {t.voucherCount}
                </Tag>
              )}
              <span className="wb-task-item-title">{t.title}</span>
              {tab === 'sent' &&
                (t.status === 'confirmed' || t.status === 'doing' || t.status === 'waiting') && (
                  <span className="wb-task-item-cancel" onClick={(e) => e.stopPropagation()}>
                    <Popconfirm
                      title="撤回这个任务？"
                      description="撤回后原群会收到「任务已撤回」。"
                      okText="撤回"
                      cancelText="不撤"
                      onConfirm={() => onCancel(t)}
                    >
                      <Button size="small" type="text" danger>
                        撤回
                      </Button>
                    </Popconfirm>
                  </span>
                )}
            </div>
            <div className="wb-task-item-meta">
              截止 {t.due} · {t.ownerMe ? '我' : t.owner}
              {tab !== 'conv' ? ` · ${convName(t.convId)}` : ''}
            </div>
          </div>
        ))}
      </div>
    </>
  )
}

function BasisQuote({ task }: { task: Task }) {
  if (!task.source) return <div className="wb-quote">原消息还没加载，点「回到原消息」看一眼</div>
  const at = task.basis ? task.source.indexOf(task.basis) : -1
  if (at < 0) return <div className="wb-quote">{task.source}</div>
  return (
    <div className="wb-quote">
      {task.source.slice(0, at)}
      <mark>{task.basis}</mark>
      {task.source.slice(at + task.basis.length)}
    </div>
  )
}

function TaskDetail({
  task,
  readonly,
  live,
  busy,
  convName,
  onBack,
  onJump,
  onConfirm,
  onEdit,
  onIgnore,
  onReceipt,
  onUrge,
  onDone,
  onCancel,
  onCollapse,
}: {
  task: Task
  readonly: boolean
  live: boolean
  busy: boolean
  convName: (id: string) => string
  onBack: () => void
  onJump: (task: Task) => void
  onConfirm: (task: Task) => void
  onEdit: (task: Task) => void
  onIgnore: (task: Task) => void
  onReceipt: (task: Task) => void
  onUrge: (task: Task) => void
  onDone: (task: Task) => void
  onCancel: (task: Task) => void
  onCollapse: () => void
}) {
  const st = STATUS[task.status]
  const canAct = !readonly
  const open = task.status === 'confirmed' || task.status === 'doing' || task.status === 'waiting'
  const canReceipt = !readonly && task.ownerMe && open
  const canUrge = readonly && open && live
  const [showAdvice, setShowAdvice] = useState(false)

  useEffect(() => {
    setShowAdvice(false)
  }, [task.id])

  return (
    <div className="wb-scroll">
      <div className="wb-detail">
        <div className="wb-detail-top">
          <Button type="link" size="small" icon={<ArrowLeftOutlined />} onClick={onBack} style={{ paddingInline: 0 }}>
            返回列表
          </Button>
          {task.msgId && !task.draftId && (
            <Button type="link" size="small" icon={<VerticalAlignMiddleOutlined />} onClick={() => onJump(task)} style={{ paddingInline: 0 }}>
              回到原消息
            </Button>
          )}
          <Button
            size="small"
            type="text"
            icon={<DoubleRightOutlined />}
            onClick={onCollapse}
            aria-label="收起右栏"
            style={{ marginLeft: 'auto' }}
          />
        </div>

        <div style={{ margin: '10px 0 2px', display: 'flex', gap: 6 }}>
          <Tag color={st.color}>{st.text}</Tag>
          {task.overdue && <Tag color="red">已逾期</Tag>}
        </div>
        <Typography.Title level={5} style={{ margin: '0 0 12px', fontSize: 16 }}>
          {task.title}
        </Typography.Title>

        <div className="wb-field">
          <span className="wb-field-k">来源</span>
          <div className="wb-field-v">
            <div className="kb-hint">{convName(task.convId) || '—'}</div>
            <BasisQuote task={task} />
          </div>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">依据片段</span>
          <span className="wb-field-v">
            {task.basis ? <mark>{task.basis}</mark> : '—'}
          </span>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">派给谁</span>
          <span className="wb-field-v">{task.ownerMe ? '我' : task.owner}</span>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">优先级</span>
          <span className="wb-field-v">{task.priority}</span>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">完成时间</span>
          <span className="wb-field-v">{task.due}</span>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">完成标准</span>
          <span className="wb-field-v">{task.standard || '—'}</span>
        </div>
        <div className="wb-field">
          <span className="wb-field-k">完成方式</span>
          <span className="wb-field-v">{task.method || '—'}</span>
        </div>
        {task.receiptText && (
          <div className="wb-field">
            <span className="wb-field-k">回执说明</span>
            <span className="wb-field-v">{task.receiptText}</span>
          </div>
        )}
        {(task.receiptFiles?.length ?? 0) > 0 && (
          <div className="wb-field">
            <span className="wb-field-k">回执凭证</span>
            <div className="wb-field-v wb-voucher-list">
              {task.receiptFiles!.map((f, i) => (
                <div className="wb-voucher" key={`${f.file_id || f.url}-${i}`}>
                  <FileTextOutlined />
                  <span className="wb-voucher-name">{f.file_name || '凭证'}</span>
                  <span className="kb-hint">{voucherSize(f.file_size)}</span>
                  <a href={f.url} target="_blank" rel="noreferrer" download={f.file_name}>
                    下载
                  </a>
                </div>
              ))}
            </div>
          </div>
        )}
        {(task.creator || task.creatorMe) && (
          <div className="wb-field">
            <span className="wb-field-k">创建人</span>
            <span className="wb-field-v">{task.creatorMe ? '我' : task.creator}</span>
          </div>
        )}

        {task.advice &&
          (task.ownerMe || (readonly && showAdvice) ? (
            <AdviceBlock task={task} />
          ) : readonly ? (
            <div className="wb-advice-locked">
              <Button size="small" icon={<EyeOutlined />} onClick={() => setShowAdvice(true)}>
                查看建议
              </Button>
              <span className="kb-hint">发起人默认不展开执行建议</span>
            </div>
          ) : null)}

        <TaskProcess task={task} />

        <div className="wb-detail-actions">
          {readonly && <span className="kb-hint">我发出的任务只读，负责人回执后自动关闭。</span>}
          {canAct && task.status === 'proposed' && (
            <>
              <Button type="primary" size="small" icon={<CheckOutlined />} loading={busy} onClick={() => onConfirm(task)}>
                确认任务
              </Button>
              <Button size="small" icon={<EditOutlined />} onClick={() => onEdit(task)}>
                改一下
              </Button>
              <Button size="small" type="text" disabled={busy} onClick={() => onIgnore(task)}>
                忽略
              </Button>
            </>
          )}
          {canReceipt && (
            <Button type="primary" size="small" icon={<CheckOutlined />} onClick={() => onReceipt(task)}>
              交回执
            </Button>
          )}
          {canUrge && (
            <Button size="small" icon={<NotificationOutlined />} loading={busy} onClick={() => onUrge(task)}>
              催办
            </Button>
          )}
          {readonly && open && (
            <Popconfirm
              title="撤回这个任务？"
              description="撤回后原群会收到「任务已撤回」。"
              okText="撤回"
              cancelText="不撤"
              onConfirm={() => onCancel(task)}
            >
              <Button size="small" danger>
                撤回任务
              </Button>
            </Popconfirm>
          )}
          {!live && canAct && open && task.ownerMe && (
            <Button type="primary" size="small" icon={<CheckOutlined />} onClick={() => onDone(task)}>
              标记完成
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}

function voucherSize(n?: number) {
  if (!n || n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
