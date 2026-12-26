import { useState } from 'react'
import Flows from '../Flows'
import Kb from '../Kb'

/**
 * 工作流与文档：同一个界面里的两个页签，不再单列知识库入口。
 * 旧 /alerts、/kb 地址仍可直达；这里作为工作台 → 智能体 的统一入口。
 */
export default function WorkflowDocs() {
  const [tab, setTab] = useState<'flows' | 'docs'>('flows')
  return (
    <div className="ws-subpage" data-testid="workbench-workflow-docs">
      <div className="ws-tabs ws-subtabs" role="tablist" aria-label="工作流与文档">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'flows'}
          className={tab === 'flows' ? 'active' : ''}
          onClick={() => setTab('flows')}
          data-testid="wd-tab-flows"
        >
          工作流
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'docs'}
          className={tab === 'docs' ? 'active' : ''}
          onClick={() => setTab('docs')}
          data-testid="wd-tab-docs"
        >
          文档与知识
        </button>
      </div>
      {tab === 'flows' ? (
        <div className="ws-embed" data-testid="wd-flows">
          <Flows />
        </div>
      ) : (
        <div className="ws-embed" data-testid="wd-docs">
          <Kb />
        </div>
      )}
    </div>
  )
}
