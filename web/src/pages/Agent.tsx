import Page from '../components/ui/Page'
import AgentConfigPanel from '../components/agent/AgentConfigPanel'

export default function Agent({ title = '智能体' }: { title?: string }) {
  return (
    <Page title={title}>
      <div style={{ background: '#fff', borderRadius: 8, padding: 16 }}>
        <AgentConfigPanel />
      </div>
    </Page>
  )
}
