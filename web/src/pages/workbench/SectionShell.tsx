import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeftOutlined } from '@ant-design/icons'

/** 工作台四块的二级页外壳：返回工作台 + 标题 + 说明 + 可选的右侧状态。 */
export default function SectionShell({
  title,
  subtitle,
  right,
  children,
  testid,
}: {
  title: string
  subtitle?: string
  right?: ReactNode
  children: ReactNode
  testid?: string
}) {
  return (
    <div className="ws-page ws-section" data-testid={testid || 'workbench-section'}>
      <div className="ws-section-head">
        <Link to="/workbench" className="ws-back">
          <ArrowLeftOutlined /> 工作台
        </Link>
        <div className="ws-section-title-row">
          <div>
            <h1>{title}</h1>
            {subtitle && <p>{subtitle}</p>}
          </div>
          {right}
        </div>
      </div>
      {children}
    </div>
  )
}
