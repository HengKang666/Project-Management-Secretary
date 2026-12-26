import { Button, Tag } from 'antd'
import { CheckOutlined, EditOutlined, RobotOutlined } from '@ant-design/icons'
import { STATUS, type Task } from './model'
import AdviceBlock from './AdviceBlock'
import TaskProcess from './TaskProcess'

function Basis({ task }: { task: Task }) {
  if (!task.source) return <div className="wb-basis">依据：{task.basis || '—'}</div>
  const at = task.basis ? task.source.indexOf(task.basis) : -1
  if (at < 0) return <div className="wb-basis">依据：{task.source}</div>
  return (
    <div className="wb-basis">
      依据：
      {task.source.slice(0, at)}
      <mark>{task.basis}</mark>
      {task.source.slice(at + task.basis.length)}
    </div>
  )
}

export default function TaskBar({
  task,
  live,
  busy,
  onOpen,
  onConfirm,
  onEdit,
  onIgnore,
  onReceipt,
}: {
  task: Task
  live: boolean
  busy: boolean
  onOpen: (task: Task) => void
  onConfirm: (task: Task) => void
  onEdit: (task: Task) => void
  onIgnore: (task: Task) => void
  onReceipt: (task: Task) => void
}) {
  const st = STATUS[task.status]
  const canReceipt =
    live && task.ownerMe && !task.readonly &&
    (task.status === 'confirmed' || task.status === 'doing' || task.status === 'waiting')

  return (
    <div className={`wb-task ${task.status}`}>
      <div className="wb-task-open" onClick={() => onOpen(task)}>
        <div className="wb-task-head">
          <RobotOutlined style={{ color: '#2f54eb' }} />
          <span>秘书识别到任务</span>
          {task.overdue && (
            <Tag color="red" style={{ marginInlineStart: 6, transform: 'scale(.9)' }}>
              已逾期
            </Tag>
          )}
          <Tag color={st.color} style={{ marginInlineStart: 'auto', marginInlineEnd: 0 }}>
            {st.text}
          </Tag>
        </div>

        <Basis task={task} />

        <div className="wb-fields">
          <div className="wb-f">
            <span className="wb-f-k">派给谁</span>
            <span className="wb-f-v">{task.ownerMe ? '我' : task.owner}</span>
          </div>
          <div className="wb-f">
            <span className="wb-f-k">什么时候算完成</span>
            <span className="wb-f-v">{task.due}</span>
          </div>
          <div className="wb-f">
            <span className="wb-f-k">完成标准</span>
            <span className="wb-f-v">{task.standard || '—'}</span>
          </div>
        </div>

        {task.status === 'proposed' && (
          task.advice ? (
            <AdviceBlock task={task} className="wb-advice-inline" showTitle={false} />
          ) : (
            <div className="wb-advice-inline wait">秘书正在给建议…</div>
          )
        )}
      </div>

      {task.status === 'proposed' && (
        <div className="wb-task-actions">
          <Button size="small" type="primary" icon={<CheckOutlined />} loading={busy} onClick={() => onConfirm(task)}>
            确认
          </Button>
          <Button size="small" icon={<EditOutlined />} onClick={() => onEdit(task)}>
            改一下
          </Button>
          <Button size="small" type="text" disabled={busy} onClick={() => onIgnore(task)}>
            忽略
          </Button>
        </div>
      )}
      {task.status === 'confirmed' && (
        <div className="wb-task-note">
          {task.readonly ? `已确认，负责人 ${task.owner} 回执后关闭` : `已确认${task.ownerMe ? '，已加入我的待办' : `，负责人 ${task.owner}`}`}
          {canReceipt && (
            <Button size="small" type="link" style={{ paddingInline: 6 }} onClick={() => onReceipt(task)}>
              交回执
            </Button>
          )}
        </div>
      )}
      {task.status === 'doing' && (
        <div className="wb-task-note">
          进行中，到期前会提醒
          {canReceipt && (
            <Button size="small" type="link" style={{ paddingInline: 6 }} onClick={() => onReceipt(task)}>
              交回执
            </Button>
          )}
        </div>
      )}
      {task.status === 'waiting' && (
        <div className="wb-task-note">
          已回执，等发起人确认关闭
          {canReceipt && (
            <Button size="small" type="link" style={{ paddingInline: 6 }} onClick={() => onReceipt(task)}>
              交回执
            </Button>
          )}
        </div>
      )}
      {task.status === 'done' && <div className="wb-task-note">已完成，任务已关闭</div>}
      {task.status === 'ignored' && <div className="wb-task-note">已撤回，不再提醒</div>}

      <TaskProcess task={task} />
    </div>
  )
}
