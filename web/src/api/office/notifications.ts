import { agentHttp } from '../client'

/**
 * 通知与主动服务（N-01 / N-02）前端 API。
 * 路径与字段见 reports/2026-12-23-round2/tickets/N-01.md §3、N-02.md §3。
 */
export const notificationsApi = {
  inbox: (params: Record<string, any> = {}) =>
    agentHttp.get<any, { items: any[]; total: number; unread: number; unacked: number; all: number }>(
      '/api/office/notifications/inbox',
      { params }
    ),
  legacy: () => agentHttp.get<any, { items: any[]; total: number }>('/api/office/notifications/legacy'),
  unreadCount: () =>
    agentHttp.get<any, { total: number; unread: number; unacked: number; require_ack: number }>(
      '/api/office/notifications/unread-count'
    ),
  todo: () => agentHttp.get<any, { items: any[]; total: number }>('/api/office/notifications/todo'),
  detail: (id: number) => agentHttp.get<any, { notification: any }>(`/api/office/notifications/${id}`),
  read: (id: number) => agentHttp.post<any, { notification: any; unread: number }>(`/api/office/notifications/${id}/read`, {}),
  ack: (id: number, note = '') =>
    agentHttp.post<any, { notification: any; result_notification: any; deduped: boolean }>(`/api/office/notifications/${id}/ack`, { note }),
  readAll: () => agentHttp.post<any, any>('/api/office/notifications/read-all', {}),
  legacyRead: (noticeId: number) => agentHttp.post<any, any>(`/api/office/notifications/legacy/${noticeId}/read`, {}),
  preview: (body: Record<string, any>) => agentHttp.post<any, any>('/api/office/notifications/preview', body),
  send: (body: Record<string, any>) => agentHttp.post<any, any>('/api/office/notifications/send', body),
  sent: (params: Record<string, any> = {}) =>
    agentHttp.get<any, { items: any[]; total: number }>('/api/office/notifications/sent', { params }),
  sentDetail: (batchId: string) =>
    agentHttp.get<any, { batch: any; recipients: any[]; stats: any }>(`/api/office/notifications/sent/${encodeURIComponent(batchId)}`),
  urge: (batchId: string, scope: string, note = '') =>
    agentHttp.post<any, any>(`/api/office/notifications/sent/${encodeURIComponent(batchId)}/urge`, { scope, note }),
  audienceOptions: () =>
    agentHttp.get<any, { roles: any[]; departments: any[]; total_employees: number; source: string }>(
      '/api/office/notifications/audience-options'
    ),
  dispatch: (body: Record<string, any>) =>
    agentHttp.post<any, { batch: any; tasks: any[]; notifications: any[]; invalid: string[]; failed: any[]; reused: boolean }>(
      '/api/office/notifications/tasks/dispatch',
      body
    ),
}
