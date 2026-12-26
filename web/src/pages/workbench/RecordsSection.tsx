import { useSearchParams } from 'react-router-dom'
import SectionShell from './SectionShell'
import Audit from '../admin/Audit'
import Actions from '../Actions'
import Evals from '../admin/Evals'
import FeedbackAdmin from '../admin/Feedback'

const TABS = [
  { key: 'audit', label: '审计' },
  { key: 'actions', label: '业务动作与确认' },
  { key: 'eval', label: '评测' },
  { key: 'feedback', label: '反馈与改进' },
] as const

/** 工作台 → 运行记录：审计、业务动作/确认、评测、反馈与改进，统一在这一块。 */
export default function RecordsSection() {
  const [sp, setSp] = useSearchParams()
  const raw = sp.get('tab') || 'audit'
  const tab = TABS.some((t) => t.key === raw) ? raw : 'audit'
  const pick = (key: string) => setSp(key === 'audit' ? {} : { tab: key }, { replace: true })

  return (
    <SectionShell
      title="运行记录"
      subtitle="AI 助手查过什么、办过什么、什么时候确认过、失败在哪；只读留痕。"
      testid="workbench-records"
    >
      <div className="ws-tabs" role="tablist" aria-label="运行记录">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className={tab === t.key ? 'active' : ''}
            onClick={() => pick(t.key)}
            data-testid={`records-tab-${t.key}`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'audit' && (
        <div className="ws-embed" data-testid="records-audit">
          <Audit />
        </div>
      )}
      {tab === 'actions' && (
        <div className="ws-embed" data-testid="records-actions">
          <Actions />
        </div>
      )}
      {tab === 'eval' && (
        <div className="ws-embed" data-testid="records-eval">
          <Evals />
        </div>
      )}
      {tab === 'feedback' && (
        <div className="ws-embed" data-testid="records-feedback">
          <FeedbackAdmin />
        </div>
      )}
    </SectionShell>
  )
}
