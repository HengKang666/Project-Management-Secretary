import type { Task } from './model'
import { sectionOf } from '../components/agent/citations'

/**
 * 执行建议：正文 + 知识库出处 + 通用做法提示。
 * 确认条和详情面板共用；没有出处就不渲染空区。
 */
export default function AdviceBlock({
  task,
  className = 'wb-advice',
  showTitle = true,
}: {
  task: Task
  className?: string
  showTitle?: boolean
}) {
  const sources = task.adviceSources ?? []
  return (
    <div className={className}>
      {showTitle && <div className="wb-advice-k">建议这样做</div>}
      {task.advice && <div className="wb-advice-text">{task.advice}</div>}
      {task.adviceGeneric && <div className="wb-advice-generic">通用做法，无公司依据</div>}
      {sources.length > 0 && (
        <div className="wb-advice-sources">
          {sources.map((s) => {
            const section = sectionOf(s.heading_path)
            return (
              <div
                key={`${s.n}-${s.doc_id}-${s.chunk_id}`}
                className="wb-advice-src"
                title={s.heading_path || s.doc_name}
              >
                [{s.n}] {s.doc_name}
                {section ? ` · ${section}` : ''}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
