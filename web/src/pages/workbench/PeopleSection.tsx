import { useSearchParams } from 'react-router-dom'
import SectionShell from './SectionShell'
import Users from '../Users'
import Permissions from '../admin/Permissions'

const TABS = [
  { key: 'users', label: '人员' },
  { key: 'permissions', label: '权限' },
] as const

/** 工作台 → 人员与权限：人员沿用随州后台，只在平台做映射与数据范围。 */
export default function PeopleSection() {
  const [sp, setSp] = useSearchParams()
  const raw = sp.get('tab') || 'users'
  const tab = TABS.some((t) => t.key === raw) ? raw : 'users'
  const pick = (key: string) => setSp(key === 'users' ? {} : { tab: key }, { replace: true })

  return (
    <SectionShell
      title="人员与权限"
      subtitle="谁能用、能用哪些系统、看哪些数据、办哪些事。人员与角色沿用随州后台，平台只做映射与数据范围。"
      testid="workbench-people"
    >
      <div className="ws-tabs" role="tablist" aria-label="人员与权限">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className={tab === t.key ? 'active' : ''}
            onClick={() => pick(t.key)}
            data-testid={`people-tab-${t.key}`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'users' ? (
        <div className="ws-embed" data-testid="people-users">
          <Users />
        </div>
      ) : (
        <div className="ws-embed" data-testid="people-permissions">
          <Permissions />
        </div>
      )}
    </SectionShell>
  )
}
