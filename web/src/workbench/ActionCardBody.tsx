import { Tag } from 'antd'
import { ExclamationCircleOutlined } from '@ant-design/icons'
import type { ActionCardData, ActionDraft, ActionSideItem } from './actionsApi'

/**
 * 业务动作确认卡的字段主体（UI-03A 从 ActionCard 拆出；UI-03B 接 ACT-01 新字段）：
 * 聊天气泡里的 ActionCard 与确认子页右侧 ConfirmPanel 共用，保证金额/字段格式一致。
 * 类名沿用 wb-acard-*，不改变原有 ActionCard 的显示（新字段只在后端给了才渲染）。
 */

/** 金额/数字原样输出：不四舍五入、不换单位、不加千分位 */
export const raw = (v: unknown): string => {
  if (v === null || v === undefined || v === '') return '—'
  return String(v)
}

const ACTION_NAME: Record<string, string> = {
  'budget.adjustment.submit': '预算调剂',
  'workorder.update': '修改工单状态',
}

export const actionNameOf = (d: ActionDraft) =>
  ACTION_NAME[d.action_id] || d.card?.title || d.action_id

export const STATUS_META: Record<string, { text: string; color: string }> = {
  pending: { text: '待确认', color: 'gold' },
  submitted: { text: '已提交', color: 'green' },
  failed: { text: '提交失败', color: 'red' },
  unknown: { text: '结果未知', color: 'orange' },
  expired: { text: '已过期', color: 'default' },
  cancelled: { text: '已取消', color: 'default' },
}

export const statusMetaOf = (status: string) =>
  STATUS_META[status] || { text: status, color: 'default' }

/** ACT-01 的 preview 快照（旧草稿可能为空对象） */
function readPreview(draft: ActionDraft): Record<string, any> {
  return draft.preview && typeof draft.preview === 'object' && !Array.isArray(draft.preview)
    ? (draft.preview as Record<string, any>)
    : {}
}

/** 把任意快照值压成一行可读文本（只用于展示后端给的数据，不增删字段） */
export function fmtValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'string') return v.length > 1200 ? `${v.slice(0, 1200)}…` : v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  if (Array.isArray(v)) {
    const s = v.map(fmtValue).join('、')
    return s.length > 1200 ? `${s.slice(0, 1200)}…` : s
  }
  if (typeof v === 'object') {
    const entries = Object.entries(v as Record<string, unknown>)
    const s = entries.map(([k, x]) => `${k}：${fmtValue(x)}`).join('；')
    return s.length > 1200 ? `${s.slice(0, 1200)}…` : s
  }
  return String(v)
}

function toTextList(v: unknown): string[] {
  if (Array.isArray(v)) return v.map(fmtValue).filter((x) => x && x !== '—')
  if (typeof v === 'string' && v.trim()) return [v.trim()]
  return []
}

function normalizeBasis(b: unknown): { rules: string[]; docs: string[]; text: string } {
  if (typeof b === 'string') return { rules: [], docs: [], text: b.trim() }
  if (b && typeof b === 'object' && !Array.isArray(b)) {
    const o = b as Record<string, unknown>
    return { rules: toTextList(o.rules), docs: toTextList(o.docs), text: '' }
  }
  return { rules: [], docs: [], text: '' }
}

function impactTextOf(impact: unknown): string {
  if (impact === null || impact === undefined || impact === '') return ''
  if (typeof impact === 'object') {
    if (Array.isArray(impact)) {
      const s = impact.map(fmtValue).filter((x) => x && x !== '—').join('、')
      return s
    }
    const entries = Object.entries(impact as Record<string, unknown>).filter(
      ([, v]) => v !== null && v !== undefined && v !== ''
    )
    if (!entries.length) return ''
    return entries.map(([k, v]) => `${k}：${fmtValue(v)}`).join('；')
  }
  return fmtValue(impact)
}

/** 改前/改后快照：已知字段中文标签；未知字段保留原名（只读展示，不改值） */
const SNAP_LABELS: Record<string, string> = {
  state: '状态',
  status: '状态',
  workStatus: '状态',
  work_status: '状态',
  amount: '金额',
  transferAmount: '影响金额',
  transfer_amount: '影响金额',
  reason: '理由',
  countyCompanyId: '县公司 ID',
  county_company_id: '县公司 ID',
  countyName: '县公司',
  county_name: '县公司',
  year: '年度',
  totalBudget: '总预算',
  total_budget: '总预算',
  revision: '版本',
  id: 'ID',
  name: '名称',
  title: '标题',
  owner: '负责人',
  due: '截止时间',
  due_at: '截止时间',
  records: '记录数',
  count: '数量',
  meta: '附加信息',
  work_order_id: '工单号',
  work_order_name: '工单名称',
  projectName: '名称',
  workName: '名称',
  workCode: '工单编号',
  budgetTotal: '预算金额',
  powerAreaName: '台区',
  powerLineName: '线路',
  currentNodeName: '当前节点',
  createTime: '创建时间',
  updateTime: '更新时间',
}

const isPlainObject = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === 'object' && !Array.isArray(v)

const snapScalar = (v: unknown): string => {
  if (v === null || v === undefined || v === '') return '—'
  return String(v)
}

const prettyJson = (v: unknown): string => {
  try {
    const s = JSON.stringify(v, null, 2)
    return s === undefined ? '—' : s
  } catch {
    return String(v)
  }
}

/** 工单快照（workorder.get 原对象 / after {id, workStatus}）→ 关键字段（工单号/名称/状态等） */
function workorderSnapshot(v: unknown, statusText?: string): unknown {
  if (!isPlainObject(v)) return v
  const pick = (...keys: string[]): unknown => {
    for (const k of keys) {
      const x = v[k]
      if (x !== undefined && x !== null && x !== '') return x
    }
    return undefined
  }
  const out: Record<string, unknown> = {}
  const put = (label: string, val: unknown) => {
    if (val !== undefined && val !== null && val !== '') out[label] = val
  }
  const st = pick('workStatus', 'work_status', 'status')
  put('工单号', pick('id', 'work_order_id', 'workOrderId'))
  put('工单编号', pick('workCode', 'work_code'))
  put('名称', pick('workName', 'work_name', 'projectName', 'name'))
  if (st !== undefined || statusText) put('状态', statusText || st)
  put('预算金额', pick('budgetTotal', 'total_budget'))
  put('台区', pick('powerAreaName', 'power_area_name'))
  put('线路', pick('powerLineName', 'power_line_name'))
  put('当前节点', pick('currentNodeName', 'current_node_name'))
  put('创建时间', pick('createTime', 'create_time'))
  put('更新时间', pick('updateTime', 'update_time'))
  return Object.keys(out).length ? out : v
}

/**
 * 改前/改后的可读快照（UI-POLISH-01）：
 * - 顶层标量 → 键值行（已知字段中文标签，未知保留原名/值；数值/金额原样 String）；
 * - 嵌套对象/数组 → 折叠在 <details> 里，展开是原始 JSON（不截断）；
 * - 空对象/空值 → —。
 */
function SnapshotView({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === '') {
    return <span className="wb-acard-snap-empty">—</span>
  }
  if (!isPlainObject(value)) {
    if (Array.isArray(value)) {
      return (
        <details className="wb-acard-snap-nested">
          <summary>数组（{value.length} 项）</summary>
          <pre className="wb-acard-json">{prettyJson(value)}</pre>
        </details>
      )
    }
    return <span className="wb-acard-snap-scalar">{String(value)}</span>
  }
  const scalars: [string, unknown][] = []
  const nested: [string, unknown][] = []
  for (const [k, v] of Object.entries(value)) {
    if (v !== null && typeof v === 'object') nested.push([k, v])
    else scalars.push([k, v])
  }
  const labelOf = (k: string) => SNAP_LABELS[k] || k
  return (
    <div className="wb-acard-snap-list">
      {scalars.map(([k, v]) => (
        <div className="wb-acard-snap-row" key={k}>
          <span className="wb-acard-snap-k">{labelOf(k)}</span>
          <span className="wb-acard-snap-v">{snapScalar(v)}</span>
        </div>
      ))}
      {nested.map(([k, v]) => (
        <details className="wb-acard-snap-nested" key={k}>
          <summary>
            <span className="wb-acard-snap-k">{labelOf(k)}</span>
            <span className="wb-acard-snap-meta">
              {Array.isArray(v)
                ? `数组（${v.length} 项）`
                : `对象（${Object.keys(v as object).length} 项）`}
            </span>
          </summary>
          <pre className="wb-acard-json">{prettyJson(v)}</pre>
        </details>
      ))}
      {scalars.length === 0 && nested.length === 0 && (
        <span className="wb-acard-snap-empty">—</span>
      )}
    </div>
  )
}

/** 是否需要先做二次确认（ACT-01：草稿字段、卡字段、不可撤销、旧草稿兜底） */
export function needsSecondConfirm(draft: ActionDraft): boolean {
  const card = draft.card || {}
  const prev = readPreview(draft)
  return !!(
    draft.need_second_confirm ||
    card.need_second_confirm ||
    card.reversible === false ||
    prev.reversible === false
  )
}

/** 规则校验是否阻止提交 */
export function isRuleBlocked(draft: ActionDraft): boolean {
  const card = draft.card || {}
  const prev = readPreview(draft)
  return prev.rule_blocked === true || card.rule_blocked === true
}

/** 二次确认弹层里的说明：明示不可撤销 / 金额 / 影响 / 风险等级 */
export function secondConfirmDescription(draft: ActionDraft): string {
  const card = draft.card || {}
  const prev = readPreview(draft)
  const bits: string[] = []
  if (card.reversible === false || prev.reversible === false) {
    bits.push('提交后不可撤销，会真实写入业务系统。')
  } else {
    bits.push('确认后会真实写入业务系统。')
  }
  if (card.transfer_amount !== undefined && card.transfer_amount !== null && card.transfer_amount !== '') {
    bits.push(`影响金额：${raw(card.transfer_amount)}。`)
  }
  const impactText = impactTextOf(prev.impact !== undefined ? prev.impact : card.impact)
  if (impactText) bits.push(`影响：${impactText}。`)
  const risk = String(card.risk_level || draft.risk_level || prev.risk_level || '').trim()
  if (risk) bits.push(`风险等级：${risk}。`)
  bits.push('请再确认一次后提交。')
  return bits.join(' ')
}

function BudgetFields({ card }: { card: ActionCardData }) {
  const side = (items: ActionSideItem[] | undefined, label: string) => {
    if (!items?.length) return null
    return (
      <div className="wb-acard-side">
        <div className="wb-acard-side-k">{label}</div>
        {items.map((it, i) => (
          <div className="wb-acard-item" key={`${it.powerStationId ?? i}-${i}`}>
            <span className="wb-acard-item-name">
              {it.powerStationName || `供电所 #${raw(it.powerStationId)}`}
            </span>
            <span className="wb-acard-item-nums">
              {raw(it.beforeAmount)} → {raw(it.afterAmount)}（{raw(it.delta)}）
            </span>
          </div>
        ))}
      </div>
    )
  }
  return (
    <>
      <div className="wb-acard-grid">
        <div className="wb-acard-kv">
          <span className="wb-acard-k">县公司</span>
          <span className="wb-acard-v">{card.county_name || '—'}</span>
        </div>
        <div className="wb-acard-kv">
          <span className="wb-acard-k">年度</span>
          <span className="wb-acard-v">{raw(card.year)}</span>
        </div>
      </div>
      {side(card.out, '调出')}
      {side(card.in, '调入')}
      {!card.out?.length && !card.in?.length && (card.items?.length ?? 0) > 0 && (
        <div className="wb-acard-side">
          <div className="wb-acard-side-k">调整明细</div>
          {card.items!.map((it, i) => (
            <div className="wb-acard-item" key={`${it.powerStationId ?? i}-${i}`}>
              <span className="wb-acard-item-name">供电所 #{raw(it.powerStationId)}</span>
              <span className="wb-acard-item-nums">{raw(it.delta)}</span>
            </div>
          ))}
        </div>
      )}
      <div className="wb-acard-amount-row">
        <span className="wb-acard-amount-k">影响金额</span>
        <span className="wb-acard-amount">{raw(card.transfer_amount)}</span>
      </div>
      {card.reason && (
        <div className="wb-acard-kv wb-acard-reason">
          <span className="wb-acard-k">理由</span>
          <span className="wb-acard-v">{card.reason}</span>
        </div>
      )}
    </>
  )
}

function WorkOrderFields({ card }: { card: ActionCardData }) {
  return (
    <>
      <div className="wb-acard-grid">
        <div className="wb-acard-kv">
          <span className="wb-acard-k">工单</span>
          <span className="wb-acard-v">
            #{raw(card.work_order_id)}
            {card.work_order_name ? ` ${card.work_order_name}` : ''}
          </span>
        </div>
      </div>
      <div className="wb-acard-kv">
        <span className="wb-acard-k">状态</span>
        <span className="wb-acard-v">
          {card.before_status_text || raw(card.before_status)} →{' '}
          {card.after_status_text || raw(card.after_status)}
        </span>
      </div>
      {card.warning && <div className="wb-acard-warn-line">{card.warning}</div>}
    </>
  )
}

/** ACT-01 新字段：风险/二次确认、改前改后、影响、依据、规则问题清单（没有就不渲染） */
function ActionPreviewExtras({ draft }: { draft: ActionDraft }) {
  const card = draft.card || {}
  const prev = readPreview(draft)
  const before = prev.before !== undefined ? prev.before : card.before
  const after = prev.after !== undefined ? prev.after : card.after
  const hasBefore = before !== undefined && before !== null && before !== ''
  const hasAfter = after !== undefined && after !== null && after !== ''
  const impactText = impactTextOf(prev.impact !== undefined ? prev.impact : card.impact)
  const basis = normalizeBasis(prev.basis !== undefined ? prev.basis : card.basis)
  const findingsRaw = prev.rule_findings !== undefined ? prev.rule_findings : card.rule_findings
  const findings = Array.isArray(findingsRaw) ? findingsRaw : findingsRaw ? [findingsRaw] : []
  const blocked = isRuleBlocked(draft)
  const risk = String(card.risk_level || draft.risk_level || prev.risk_level || '').trim()
  const need2 = needsSecondConfirm(draft)
  /** 已知动作沿用友好字段：工单用关键字段（工单号/名称/状态等），预算用现有 BudgetFields（不再重复 raw diff） */
  const isWorkorder = draft.action_id === 'workorder.update' || draft.object_type === 'work_order'
  const isBudget =
    draft.action_id === 'budget.adjustment.submit' || draft.object_type === 'budget_adjustment'
  const beforeView = isWorkorder
    ? workorderSnapshot(before, card.before_status_text)
    : before
  const afterView = isWorkorder ? workorderSnapshot(after, card.after_status_text) : after
  const rawSnapshot: Record<string, unknown> = {}
  if (hasBefore) rawSnapshot.before = before
  if (hasAfter) rawSnapshot.after = after

  return (
    <>
      {(risk || need2) && (
        <div className="wb-acard-meta">
          {risk && <Tag color="orange">风险 {risk}</Tag>}
          {need2 && <Tag color="red">需二次确认</Tag>}
        </div>
      )}
      {!isBudget && (hasBefore || hasAfter) && (
        <div className="wb-acard-diff" data-testid="preview-diff">
          <div className="wb-acard-kv wb-acard-before">
            <span className="wb-acard-k">改前</span>
            <div className="wb-acard-v wb-acard-snap">
              <SnapshotView value={hasBefore ? beforeView : null} />
            </div>
          </div>
          <div className="wb-acard-kv wb-acard-after">
            <span className="wb-acard-k">改后</span>
            <div className="wb-acard-v wb-acard-snap">
              <SnapshotView value={hasAfter ? afterView : null} />
            </div>
          </div>
        </div>
      )}
      {impactText && (
        <div className="wb-acard-kv wb-acard-impact" data-testid="preview-impact">
          <span className="wb-acard-k">影响</span>
          <span className="wb-acard-v">{impactText}</span>
        </div>
      )}
      {(basis.rules.length > 0 || basis.docs.length > 0 || basis.text) && (
        <div className="wb-acard-basis" data-testid="preview-basis">
          <span className="wb-acard-k">依据</span>
          <div className="wb-acard-basis-body">
            {basis.text && <div className="wb-acard-basis-line">{basis.text}</div>}
            {basis.rules.length > 0 && (
              <div className="wb-acard-basis-line">
                <span className="wb-acard-basis-k">规则</span>
                {basis.rules.join('；')}
              </div>
            )}
            {basis.docs.length > 0 && (
              <div className="wb-acard-basis-line">
                <span className="wb-acard-basis-k">文档</span>
                {basis.docs.join('；')}
              </div>
            )}
          </div>
        </div>
      )}
      {(blocked || findings.length > 0) && (
        <div
          className={`wb-acard-rules${blocked ? ' blocked' : ''}`}
          data-testid="rule-findings"
        >
          <div className="wb-acard-rules-head">
            {blocked ? '规则校验未通过，不能提交' : '规则提示'}
          </div>
          {findings.length > 0 && (
            <ul className="wb-acard-rules-list">
              {findings.map((f, i) => (
                <li key={i}>{fmtValue(f)}</li>
              ))}
            </ul>
          )}
        </div>
      )}
      {(hasBefore || hasAfter) && (
        <details className="wb-acard-raw" data-testid="preview-raw">
          <summary>查看原始 JSON</summary>
          <pre className="wb-acard-json">{prettyJson(rawSnapshot)}</pre>
        </details>
      )}
    </>
  )
}

/** 按动作类型渲染字段（预算调剂 / 工单状态 / 其它兜底）+ ACT-01 新字段 */
export function ActionFields({ draft }: { draft: ActionDraft }) {
  const card = draft.card || {}
  return (
    <>
      {draft.action_id === 'budget.adjustment.submit' ? (
        <BudgetFields card={card} />
      ) : draft.action_id === 'workorder.update' ? (
        <WorkOrderFields card={card} />
      ) : (
        <div className="wb-acard-kv">
          <span className="wb-acard-k">内容</span>
          <span className="wb-acard-v">{card.title || draft.action_id}</span>
        </div>
      )}
      <ActionPreviewExtras draft={draft} />
    </>
  )
}

/** 可撤销 / 不可撤销提示块（与原 ActionCard 的 wb-acard-danger / wb-acard-ok-note 一致） */
export function ReversibleNote({ card }: { card: ActionCardData }) {
  if (card.reversible === false) {
    return (
      <div className="wb-acard-danger">
        <ExclamationCircleOutlined />
        <span className="wb-acard-danger-t">不可撤销</span>
        <span>{card.reversible_text || '提交后业务系统没有撤回接口'}</span>
      </div>
    )
  }
  return <div className="wb-acard-ok-note">该动作可撤回（以业务系统为准）</div>
}
