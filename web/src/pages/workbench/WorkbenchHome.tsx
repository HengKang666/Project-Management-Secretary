import { Link } from 'react-router-dom'

const CARDS = [
  {
    key: 'systems',
    to: '/workbench/systems',
    icon: '系',
    title: '业务系统',
    desc: '查看已接入的业务系统（MCP 服务）：工具、资源、数据包和文档都在这一处。',
    meta: 'MCP 服务 · 数据包 · 工具 · 文档',
  },
  {
    key: 'agent',
    to: '/workbench/agent',
    icon: '智',
    title: '智能体',
    desc: '身份与风格、技能、工作流与文档，都在这一处；只有一个智能体。',
    meta: '身份 · 技能 · 工作流与文档',
  },
  {
    key: 'people',
    to: '/workbench/people',
    icon: '人',
    title: '人员与权限',
    desc: '谁能用、能用哪些系统、看哪些数据、办哪些事；人员与角色沿用随州后台。',
    meta: '人员 · 角色 · 数据范围',
  },
  {
    key: 'records',
    to: '/workbench/records',
    icon: '录',
    title: '运行记录',
    desc: 'AI 助手查过什么、办过什么、什么时候确认过、失败在哪。',
    meta: '审计 · 业务动作 · 评测 · 反馈',
  },
]

/** 工作台（管理员）：四个入口，平铺不分组；旧入口收进这四块或不再露出。 */
export default function WorkbenchHome() {
  return (
    <div className="ws-page ws-hub" data-testid="workbench-home">
      <div className="ws-hub-head">
        <div>
          <h1>工作台</h1>
          <p>管理员只在这里做四件事：接系统、配智能体、管权限、看运行记录。</p>
        </div>
        <span className="ws-badge">管理员视图</span>
      </div>
      <div className="ws-cards">
        {CARDS.map((c) => (
          <Link key={c.key} to={c.to} className="ws-card" data-testid={`wb-card-${c.key}`}>
            <span className="ws-card-ico" aria-hidden>
              {c.icon}
            </span>
            <h2>{c.title}</h2>
            <p>{c.desc}</p>
            <span className="ws-card-meta">{c.meta}</span>
          </Link>
        ))}
      </div>
      <div className="ws-hub-note">只留管理员需要决定的事；查数、办事请回首页找 AI 助手。</div>
    </div>
  )
}
