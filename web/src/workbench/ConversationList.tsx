import { UIEvent, useRef } from 'react'
import { Avatar, Badge, Button, Input, Popconfirm, Spin, Tooltip } from 'antd'
import { DeleteOutlined, PlusOutlined, SearchOutlined, UserOutlined } from '@ant-design/icons'
import type { Conv } from './model'
import type { ApiEmployee } from './chatApi'

/**
 * 左上「最近会话」，左下「全部同事」。
 *
 * 同事列表一进来就加载第一页（不依赖有没有会话），滚到底继续翻页；
 * 点一行就开这个人的私聊，不需要输入用户名找人。
 */
export default function ConversationList({
  convs,
  people,
  peopleTotal,
  peopleLoading,
  activeId,
  keyword,
  statusText,
  statusTone,
  onKeyword,
  onPick,
  onPickPerson,
  onNewGroup,
  onScrollBottom,
  secretaryBrief,
  onDelete,
  onSearch,
}: {
  convs: Conv[]
  people: ApiEmployee[]
  /** 全量在职人数（后端 total），用于显示「共 N 人」 */
  peopleTotal: number
  peopleLoading: boolean
  activeId: string
  keyword: string
  statusText: string
  statusTone: 'ok' | 'warn' | 'bad'
  onKeyword: (v: string) => void
  onPick: (id: string) => void
  onPickPerson: (login: string) => void
  onNewGroup?: () => void
  onScrollBottom: () => void
  /** 「我的秘书」摘要（今天几件 · 逾期几件）；空则由最后一条消息兜底 */
  secretaryBrief?: string
  onDelete?: (conv: Conv) => void
  /** 打开消息搜索面板（Ctrl+K 也可） */
  onSearch?: () => void
}) {
  const scrollRef = useRef<HTMLDivElement>(null)

  const onScroll = (e: UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 120) onScrollBottom()
  }

  return (
    <>
      <div className="wb-head">
        <span className="wb-title">消息</span>
        <span className={`wb-dot ${statusTone}`} />
        <span className="wb-head-note">{statusText}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 2 }}>
          {onSearch && (
            <Tooltip title="搜索消息（Ctrl+K）">
              <Button
                size="small"
                type="text"
                icon={<SearchOutlined />}
                aria-label="搜索消息"
                onClick={onSearch}
              />
            </Tooltip>
          )}
          {onNewGroup && (
            <Tooltip title="新建群">
              <Button
                size="small"
                type="text"
                icon={<PlusOutlined />}
                aria-label="新建群"
                onClick={onNewGroup}
              />
            </Tooltip>
          )}
        </span>
      </div>

      <div className="wb-search">
        <Input
          allowClear
          size="small"
          prefix={<SearchOutlined style={{ color: '#bfbfbf' }} />}
          placeholder="搜会话或同事（本地过滤）"
          aria-label="搜会话或同事"
          value={keyword}
          onChange={(e) => onKeyword(e.target.value)}
        />
      </div>

      <div ref={scrollRef} className="wb-scroll wb-conv-list" onScroll={onScroll}>
        <div className="wb-sec">
          <span>最近会话</span>
          <span className="wb-sec-note">{convs.length} 个</span>
        </div>

        {convs.map((c) => (
          <div
            key={c.id}
            className={`wb-conv${c.id === activeId ? ' on' : ''}`}
            onClick={() => onPick(c.id)}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onPick(c.id)
            }}
          >
            <Avatar
              size={38}
              shape={c.kind === 'group' ? 'square' : 'circle'}
              style={{ background: c.color, borderRadius: c.kind === 'group' ? 9 : undefined, flex: '0 0 auto' }}
            >
              {c.short}
            </Avatar>
            <div className="wb-conv-body">
              <div className="wb-conv-top">
                <span className="wb-conv-name">{c.name}</span>
                <span className="wb-conv-time">{c.time}</span>
                {!c.pinned && c.kind !== 'group' && onDelete && (
                  <span className="wb-conv-act" onClick={(e) => e.stopPropagation()}>
                    <Popconfirm
                      title="删除这个会话？"
                      description="删除后你这边不再显示。"
                      okText="删除"
                      cancelText="不删"
                      onConfirm={() => onDelete(c)}
                    >
                      <Button
                        size="small"
                        type="text"
                        danger
                        className="wb-conv-del"
                        icon={<DeleteOutlined />}
                        aria-label={`删除会话 ${c.name}`}
                      />
                    </Popconfirm>
                  </span>
                )}
              </div>
              <div className="wb-conv-bottom">
                <span className="wb-conv-last">
                  {c.pinned && secretaryBrief ? secretaryBrief : c.last}
                </span>
                <Badge count={c.unread} size="small" />
              </div>
            </div>
          </div>
        ))}
        {convs.length === 0 && (
          <div className="wb-sec-empty">{keyword ? '没有匹配的会话' : '还没有会话，点下面的同事就能开聊'}</div>
        )}

        <div className="wb-sec">
          <span>全部同事</span>
          <span className="wb-sec-note">
            共 {peopleTotal} 人{people.length < peopleTotal ? `（已显示 ${people.length}）` : ''}
          </span>
        </div>

        {people.map((p) => (
          <div
            key={p.login}
            className="wb-person"
            role="button"
            tabIndex={0}
            title={`和 ${p.name || p.login} 开聊`}
            onClick={() => onPickPerson(p.login)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onPickPerson(p.login)
            }}
          >
            <Avatar size={30} icon={<UserOutlined />} style={{ background: '#f0f5ff', color: '#2f54eb', flex: '0 0 auto' }} />
            <div className="wb-person-main">
              <span className="wb-person-name">{p.name || p.login}</span>
              <span className="wb-person-login">{p.login}</span>
            </div>
          </div>
        ))}

        {peopleLoading && (
          <div className="wb-sec-empty">
            <Spin size="small" /> 正在加载同事…
          </div>
        )}
        {!peopleLoading && people.length === 0 && (
          <div className="wb-sec-empty">
            {keyword ? '没有匹配的同事' : '同事列表还没加载出来，往下滚一下重试'}
          </div>
        )}
        {!peopleLoading && people.length > 0 && people.length < peopleTotal && (
          <div className="wb-sec-empty">往下滚加载更多…</div>
        )}
        {!peopleLoading && peopleTotal > 0 && people.length >= peopleTotal && (
          <div className="wb-sec-empty">已经到底了 · 共 {peopleTotal} 人</div>
        )}
      </div>
    </>
  )
}
