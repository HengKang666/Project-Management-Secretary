import { agentHttp } from '../client'

/** 事项引擎（CASE-01）前端 API；契约见 docs/01-接口/2026-12-23-事项引擎接口.md。 */
export const casesApi = {
  runs: (params: Record<string, any> = {}) =>
    agentHttp.get<any, { items: any[] }>('/api/office/cases/runs', { params }),
  run: (runId: number) => agentHttp.get<any, any>(`/api/office/cases/runs/${runId}`),
  confirm: (runId: number, body: { second_ack: boolean; state_hash: string }) =>
    agentHttp.post<any, { run: any; draft: any; message?: string }>(`/api/office/cases/runs/${runId}/confirm`, body),
  cancel: (runId: number) => agentHttp.post<any, any>(`/api/office/cases/runs/${runId}/cancel`, {}),
}
