import { useEffect, useState } from 'react'
import { Card, Space, Table, Tag, Typography, message } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../components/ui/Page'
import { usersApi } from '../api'

const { Text } = Typography

type Emp = {
  id: number
  username: string
  display_name?: string
  employee_id?: number
  department_id?: number | string
  role_names?: string[]
  administrator_flag?: boolean
  projected?: boolean
  disabled_flag?: boolean
  deleted_flag?: boolean
}

type Perm = { id: number; code: string; description: string; group_name: string }

/**
 * 账号与权限（2026-12-03）：员工来自 HR 的 t_employee，这里只读。
 * 角色只有 admin / user 两种，权限码是代码里的常量矩阵。
 */
export default function Users() {
  const [users, setUsers] = useState<Emp[]>([])
  const [perms, setPerms] = useState<Perm[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    setLoading(true)
    Promise.all([usersApi.list(), usersApi.permissions()])
      .then(([u, p]) => {
        setUsers(u ?? [])
        setPerms(p ?? [])
      })
      .catch((e) => message.error((e as Error).message || '账号列表读不出来'))
      .finally(() => setLoading(false))
  }, [])

  const columns: ColumnsType<Emp> = [
    { title: '账号', dataIndex: 'username', width: 160 },
    { title: '姓名', dataIndex: 'display_name', width: 120 },
    { title: '工号', dataIndex: 'employee_id', width: 100 },
    { title: '部门', dataIndex: 'department_id', width: 100 },
    {
      title: '角色',
      dataIndex: 'role_names',
      width: 110,
      render: (v?: string[]) =>
        (v ?? []).map((r) => (
          <Tag key={r} color={r === 'admin' ? 'blue' : undefined}>
            {r === 'admin' ? '管理员' : r === 'user' ? '普通用户' : r}
          </Tag>
        )),
    },
    {
      title: 'HR 管理员标记',
      dataIndex: 'administrator_flag',
      width: 130,
      render: (v?: boolean) => (v ? <Tag color="blue">是</Tag> : <Text type="secondary">否</Text>),
    },
    {
      title: '状态',
      width: 120,
      render: (_: unknown, r) =>
        r.deleted_flag ? (
          <Tag color="red">已删除</Tag>
        ) : r.disabled_flag ? (
          <Tag color="orange">已停用</Tag>
        ) : r.projected ? (
          <Text type="secondary">登录过</Text>
        ) : (
          <Text type="secondary">没登录过</Text>
        ),
    },
  ]

  const permCols: ColumnsType<Perm> = [
    { title: '分组', dataIndex: 'group_name', width: 140 },
    { title: '权限码', dataIndex: 'code', width: 200, render: (v: string) => <Text code>{v}</Text> },
    { title: '说明', dataIndex: 'description' },
  ]

  return (
    <Page title="账号与权限">
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Card size="small" title="员工（来自人力资源系统，只读）">
          <Table<Emp>
            size="small"
            rowKey={(r) => String(r.employee_id ?? r.username)}
            loading={loading}
            columns={columns}
            dataSource={users}
            pagination={{ pageSize: 20, showSizeChanger: false }}
            scroll={{ x: 900 }}
          />
        </Card>
        <Card size="small" title="权限码（管理组专用）">
          <Table<Perm>
            size="small"
            rowKey="code"
            columns={permCols}
            dataSource={perms}
            pagination={false}
          />
        </Card>
      </Space>
    </Page>
  )
}
