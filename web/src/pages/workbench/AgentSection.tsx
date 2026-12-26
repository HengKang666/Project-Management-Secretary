import { useSearchParams } from 'react-router-dom'
import SectionShell from './SectionShell'
import Agent from '../Agent'
import Skills from '../Skills'
import WorkflowDocs from './WorkflowDocs'

const TABS = [
  { key: 'identity', label: '身份与风格' },
  { key: 'skills', label: '技能' },
  { key: 'workflow', label: '工作流与文档' },
] as const

/** 工作台 → 智能体：身份与风格 / 技能 / 工作流与文档（文档不再单列入口）。 */
export default function AgentSection() {
  const [sp, setSp] = useSearchParams()
  const raw = sp.get('tab') || 'identity'
  const tab = TABS.some((t) => t.key === raw) ? raw : 'identity'
  const pick = (key: string) => setSp(key === 'identity' ? {} : { tab: key }, { replace: true })

  return (
    <SectionShell
      title="智能体"
      subtitle="只有一个智能体：身份与风格、技能、工作流与文档都在这一处。"
      testid="workbench-agent"
    >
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
      {tab === 'identity' && (
        <div className="ws-embed" data-testid="agent-identity">
          <Agent title="身份与风格" />
        </div>
      )}
      {tab === 'skills' && (
        <div className="ws-embed" data-testid="agent-skills">
          <Skills />
        </div>
      )}
      {tab === 'workflow' && <WorkflowDocs />}
    </SectionShell>
  )
}
