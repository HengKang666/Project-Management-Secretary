import { useSearchParams } from 'react-router-dom'
import SectionShell from './SectionShell'
import Kb from '../Kb'
import Skills from '../Skills'
import Flows from '../Flows'
import AgentTools from './AgentTools'

const TABS = [
  { key: 'knowledge', label: '知识' },
  { key: 'skills', label: '技能' },
  { key: 'flows', label: '工作流' },
  { key: 'tools', label: '工具' },
] as const

type TabKey = (typeof TABS)[number]['key']

/** 工作台 → 智能体：知识 / 技能 / 工作流 / 工具（身份与说话方式为产品内置，不再配置）。 */
export default function AgentSection() {
  const [sp, setSp] = useSearchParams()
  const raw = sp.get('tab') || ''
  const tab: TabKey = TABS.some((t) => t.key === raw) ? (raw as TabKey) : 'knowledge'
  const pick = (key: TabKey) => setSp(key === 'knowledge' ? {} : { tab: key }, { replace: true })

  return (
    <SectionShell title="智能体" testid="workbench-agent">
      <div className="ws-tabs" role="tablist" aria-label="智能体">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className={tab === t.key ? 'active' : ''}
            onClick={() => pick(t.key)}
            data-testid={`agent-tab-${t.key}`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'knowledge' && (
        <div className="ws-embed" data-testid="agent-knowledge">
          <Kb />
        </div>
      )}
      {tab === 'skills' && (
        <div className="ws-embed" data-testid="agent-skills">
          <Skills />
        </div>
      )}
      {tab === 'flows' && (
        <div className="ws-embed" data-testid="agent-flows">
          <Flows />
        </div>
      )}
      {tab === 'tools' && <AgentTools />}
    </SectionShell>
  )
}
