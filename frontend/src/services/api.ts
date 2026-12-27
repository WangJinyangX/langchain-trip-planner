import axios from 'axios'
import type { TripFormData, TripPlanResponse, PlanningInput, RevisionScope, AssistantProposal, AssistantConfirmation, AssistantDecision, DailyTripCheck } from '@/types'
import { getToken, clearAuth, csrfToken } from './auth'

// 正式构建始终使用同源 Nginx 代理，避免开发 .env 中的 localhost:9000 混入镜像。
// Vite 开发环境仍可通过 VITE_API_BASE_URL 直连本机后端。
const API_BASE_URL = import.meta.env.DEV ? (import.meta.env.VITE_API_BASE_URL || '') : ''

const apiClient = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  timeout: 300000 // 5分钟超时；由 Axios 按 JSON/FormData 自动设置 Content-Type
})

// 请求拦截器: 自动附带 JWT
apiClient.interceptors.request.use(
  (config) => {
    const token = getToken()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    if (!['get', 'head', 'options'].includes(config.method || 'get')) {
      const csrf = csrfToken()
      if (csrf) config.headers['X-CSRF-Token'] = csrf
    }
    return config
  },
  (error) => {
    console.error('请求错误:', error)
    return Promise.reject(error)
  }
)

// 响应拦截器: 401 统一处理 (登录失效 → 清除本地 token → 跳登录页)
apiClient.interceptors.response.use(
  (response) => {
    return response
  },
  (error) => {
    console.error('响应错误:', error.response?.status, error.message)
    if (error.response?.status === 401) {
      clearAuth()
      // 跳转到登录页 (仅当前不在登录页时)
      if (!['/api/auth/me', '/api/auth/email/reset'].includes(error.config?.url || '') && !window.location.pathname.startsWith('/login')) {
        window.location.href = '/login'
      }
    }
    return Promise.reject(error)
  }
)

/**
 * 用户注册 (成功自动登录, 返回 token)
 */
export async function register(username: string, password: string, email?: string): Promise<any> {
  const response = await apiClient.post('/api/auth/register', { username, password, email: email || undefined }, { headers: { 'X-Auth-Mode': 'cookie' } })
  return response.data
}

/**
 * 用户登录
 */
export async function login(username: string, password: string, totp_code = ''): Promise<any> {
  const response = await apiClient.post('/api/auth/login', { username, password, totp_code }, { headers: { 'X-Auth-Mode': 'cookie' } })
  return response.data
}

export async function logout(): Promise<void> {
  await apiClient.post('/api/auth/logout')
  clearAuth()
}

export const accountSecurity = {
  status: async () => (await apiClient.get('/api/auth/security')).data,
  me: async () => (await apiClient.get('/api/auth/me')).data,
  changePassword: async (payload: any) => (await apiClient.post('/api/auth/password', payload)).data,
  recoveryCode: async (payload: any) => (await apiClient.post('/api/auth/recovery-code', payload)).data,
  recover: async (payload: any) => (await apiClient.post('/api/auth/recover', payload)).data,
  enroll: async (payload: any) => (await apiClient.post('/api/auth/mfa/enroll', payload)).data,
  confirm: async (totp_code: string) => (await apiClient.post('/api/auth/mfa/confirm', { totp_code })).data,
  disable: async (payload: any) => (await apiClient.post('/api/auth/mfa/disable', payload)).data,
  uploadStatus: async () => (await apiClient.get('/api/knowledge/storage')).data,
  adminUploads: async () => (await apiClient.get('/api/knowledge/admin/uploads')).data,
  reconcileUploads: async () => (await apiClient.post('/api/knowledge/admin/uploads/reconcile')).data,
}

export async function fetchTasks(page = 1, actionable = false): Promise<any> {
  return (await apiClient.get('/api/trip/tasks', { params: { page, actionable } })).data
}

export async function fetchTask(id: string): Promise<any> {
  return (await apiClient.get(`/api/trip/tasks/${id}`)).data.data
}

export async function cancelTask(id: string): Promise<any> {
  return (await apiClient.post(`/api/trip/tasks/${id}/cancel`)).data
}

export async function retryTask(id: string, key: string): Promise<any> {
  return (await apiClient.post(`/api/trip/tasks/${id}/retry`, {}, { headers: { 'Idempotency-Key': key } })).data
}

export interface TripPlanProgress {
  stage: string
  percent: number
  message: string
}

const tripConnectionMessage = '暂时无法确认生成状态。可刷新首页恢复连接，或到「我的行程 → 任务状态」查看。'

/** 提交任务并订阅进度。提交结果未知时保留原幂等键，刷新后继续同一次提交。 */
export async function generateTripPlanStream(
  formData: TripFormData,
  onProgress: (progress: TripPlanProgress) => void,
  signal: AbortSignal
): Promise<TripPlanResponse> {
  signal.throwIfAborted()
  const token = getToken()
  const fingerprint = JSON.stringify(formData)
  let pending = JSON.parse(sessionStorage.getItem('pendingTripTask') || 'null')
  if (!pending || pending.fingerprint !== fingerprint) {
    pending = { fingerprint, body: formData, key: crypto.randomUUID(), id: null }
    sessionStorage.setItem('pendingTripTask', JSON.stringify(pending))
  }
  if (!pending.id) {
    let created
    try {
      created = await apiClient.post('/api/trip/tasks', formData, {
        headers: { 'Idempotency-Key': pending.key }, signal
      })
    } catch (error) {
      signal.throwIfAborted()
      if (!axios.isAxiosError<{ message?: string; detail?: string }>(error)) throw error
      const status = error.response?.status
      if (status != null && status >= 400 && status < 500 && status !== 408) {
        sessionStorage.removeItem('pendingTripTask')
        const failure = error.response?.data
        throw new Error(failure?.message || failure?.detail || '规划提交失败，请检查后重试。')
      }
      throw new Error(tripConnectionMessage)
    }
    signal.throwIfAborted()
    pending.id = created.data.data.id
    sessionStorage.setItem('pendingTripTask', JSON.stringify(pending))
  }
  const response = await fetch(`${API_BASE_URL}/api/trip/tasks/${pending.id}/events`, {
    credentials: 'include',
    headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    signal: AbortSignal.any([signal, AbortSignal.timeout(310000)])
  }).catch(() => { throw new Error(tripConnectionMessage) })
  signal.throwIfAborted()
  if (response.status === 401) {
    clearAuth()
    window.location.href = '/login'
    throw new Error('登录已过期')
  }
  if (response.status === 404) {
    sessionStorage.removeItem('pendingTripTask')
    throw new Error('任务不存在，请重新提交规划。')
  }
  if (!response.ok || !response.body) {
    throw new Error(tripConnectionMessage)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { value, done } = await reader.read().catch(() => { throw new Error(tripConnectionMessage) })
    signal.throwIfAborted()
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done })
    const blocks = buffer.split('\n\n')
    buffer = blocks.pop() || ''
    for (const block of blocks) {
      const event = block.match(/^event:[ \t]*(.+)$/m)?.[1]
      const data = block.match(/^data:[ \t]*(.+)$/m)?.[1]
      if (!event || !data) continue
      const payload = JSON.parse(data)
      if (event === 'progress') onProgress(payload as TripPlanProgress)
      if (event === 'complete') {
        sessionStorage.removeItem('pendingTripTask')
        await reader.cancel()
        return payload as TripPlanResponse
      }
      if (event === 'error') {
        sessionStorage.removeItem('pendingTripTask')
        await reader.cancel()
        throw new Error(payload.message || '生成旅行计划失败')
      }
    }
    if (done) break
  }
  throw new Error(tripConnectionMessage)
}

/**
 * 查询历史行程列表 (分页)
 */
export async function fetchHistory(
  page: number = 1,
  pageSize: number = 10,
  city?: string
): Promise<any> {
  const response = await apiClient.get('/api/history', {
    params: { page, page_size: pageSize, city: city || undefined }
  })
  return response.data
}

/**
 * 查询历史行程详情 (含完整计划)
 */
export async function fetchHistoryDetail(id: number): Promise<any> {
  const response = await apiClient.get(`/api/history/${id}`)
  return response.data
}

/**
 * 更新历史行程 (编辑保存后持久化)
 */
export async function updateHistory(id: number, plan: any, version: number): Promise<any> {
  const response = await apiClient.put(`/api/history/${id}`, plan, { headers: { 'If-Match': String(version) } })
  return response.data
}

/**
 * 删除历史行程
 */
export async function deleteHistory(id: number): Promise<any> {
  const response = await apiClient.delete(`/api/history/${id}`)
  return response.data
}

export async function submitKnowledge(city: string, title: string, file: File): Promise<any> {
  const form = new FormData()
  form.append('city', city)
  form.append('title', title)
  form.append('file', file)
  // 不手动设置 Content-Type，让浏览器补上 multipart boundary；否则部分环境会把文件请求判为无效。
  const response = await apiClient.post('/api/knowledge/submissions', form)
  return response.data
}

export async function fetchTravelPreferences(): Promise<any> {
  return (await apiClient.get('/api/preferences/me')).data
}

export async function saveTravelPreferences(payload: {
  preferences: string[]
  transportation: string
  accommodation: string
}): Promise<any> {
  return (await apiClient.put('/api/preferences/me', payload)).data
}

export async function researchTravel(city: string, query: string): Promise<any> {
  return (await apiClient.post('/api/research/retrieve', { city, query })).data
}

export async function answerTravelQuestion(city: string, query: string): Promise<any> {
  return (await apiClient.post('/api/research/answer', { city, query })).data
}

function checkPendingRevision(expected: string) {
  if (sessionStorage.getItem('pendingRevision') !== expected) {
    throw new Error('改排任务已切换，请到我的行程查看任务状态')
  }
}

async function waitForRevision(id: string, expected: string) {
  const deadline = Date.now() + 310000
  while (Date.now() < deadline) {
    checkPendingRevision(expected)
    const state = await fetchTask(id)
    checkPendingRevision(expected)
    if (['succeeded', 'needs_attention'].includes(state.status)) {
      sessionStorage.removeItem('pendingRevision')
      return state.result
    }
    if (['failed', 'cancelled'].includes(state.status)) {
      sessionStorage.removeItem('pendingRevision')
      throw new Error(`${state.message} (${state.error_code})`)
    }
    await new Promise(resolve => setTimeout(resolve, 1000))
  }
  throw new Error('等待超时，请在“我的行程”的任务状态中查看改排结果')
}

export async function previewRevision(id: number, dayIndex: number, instruction: string, version: number, scope: RevisionScope, planningRevision: number) {
  const fingerprint = JSON.stringify({ preview: true, id, dayIndex, instruction, version, scope, planningRevision })
  let pending = JSON.parse(sessionStorage.getItem('pendingRevision') || 'null')
  if (!pending || pending.fingerprint !== fingerprint) {
    pending = { fingerprint, key: crypto.randomUUID(), conversation: null, id: null }
    sessionStorage.setItem('pendingRevision', JSON.stringify(pending))
  }
  if (!pending.conversation) {
    const conversation = await createAssistantConversation({ active_trip_id: id, title: '行程局部改排' })
    checkPendingRevision(JSON.stringify(pending))
    pending.conversation = conversation.id
    sessionStorage.setItem('pendingRevision', JSON.stringify(pending))
  }
  if (!pending.id) {
    const created = await sendAssistantMessage(pending.conversation, {
      mode: 'revise', record_id: id, day_index: dayIndex, content: instruction, version,
      planning_revision: planningRevision, revision_scope: scope
    }, pending.key)
    checkPendingRevision(JSON.stringify(pending))
    pending.id = created.task_id
    sessionStorage.setItem('pendingRevision', JSON.stringify(pending))
  }
  return await waitForRevision(pending.id, JSON.stringify(pending))
}

export async function fetchMyKnowledge(): Promise<any> {
  return (await apiClient.get('/api/knowledge/submissions/mine')).data
}

export async function fetchAdminKnowledge(status?: string): Promise<any> {
  return (await apiClient.get('/api/knowledge/admin/submissions', { params: { status_filter: status } })).data
}

export async function approveKnowledge(id: number, note: string = '', sourceTier: 'community' | 'reviewed' | 'official' = 'community'): Promise<any> {
  return (await apiClient.post(`/api/knowledge/admin/submissions/${id}/approve`, { note, source_tier: sourceTier })).data
}

export async function rejectKnowledge(id: number, note: string = ''): Promise<any> {
  return (await apiClient.post(`/api/knowledge/admin/submissions/${id}/reject`, { note })).data
}

export async function deleteKnowledge(id: number): Promise<any> {
  return (await apiClient.delete(`/api/knowledge/admin/submissions/${id}`)).data
}

export async function fetchCapabilities(): Promise<any> {
  return (await apiClient.get('/api/capabilities')).data
}

export async function createTripShare(id: number, expiresDays = 7, allowSuggestions = false): Promise<any> {
  return (await apiClient.post(`/api/trips/${id}/shares`, { expires_days: expiresDays, allow_suggestions: allowSuggestions })).data
}

export interface TripShare {
  id: number
  record_version: number
  expires_at: string
  revoked_at: string | null
  allow_suggestions?: boolean
}

export async function listTripShares(id: number): Promise<TripShare[]> {
  return (await apiClient.get(`/api/trips/${id}/shares`)).data.data
}

export async function revokeTripShare(id: number, shareId: number): Promise<void> {
  await apiClient.delete(`/api/trips/${id}/shares/${shareId}`)
}

export async function reverifyTrip(id: number, version: number): Promise<any> {
  return (await apiClient.post(`/api/trips/${id}/verify`, {}, {
    headers: { 'If-Match': String(version) }
  })).data
}

export async function fetchSharedTrip(token: string): Promise<any> {
  return (await apiClient.get(`/api/shared-trips/${encodeURIComponent(token)}`)).data
}

export async function copySharedTrip(token: string): Promise<any> {
  return (await apiClient.post(`/api/shared-trips/${encodeURIComponent(token)}/copy`)).data
}

export interface SuggestionTarget {
  day_index: number
  item_index: number
  title: string
  old_start: string
  old_end: string
}

export type SuggestionDraft = { day_index: number; reason: string } & (
  { kind: 'shift_time'; item_index: number; start_time: string } |
  { kind: 'alternative'; location: string }
)

export interface TripSuggestion {
  id: number
  kind: SuggestionDraft['kind']
  trip_date: string
  author: string
  reason: string
  status: 'pending' | 'applied' | 'rejected'
  details: { title?: string; old_start?: string; old_end?: string; new_start?: string; new_end?: string; location?: string }
}

export async function submitTripSuggestion(token: string, draft: SuggestionDraft): Promise<void> {
  await apiClient.post(`/api/shared-trips/${encodeURIComponent(token)}/suggestions`, draft)
}

export async function listTripSuggestions(id: number, page: number): Promise<{ data: TripSuggestion[]; has_more: boolean }> {
  return (await apiClient.get(`/api/trips/${id}/suggestions`, { params: { page } })).data
}

export async function decideTripSuggestion(id: number, suggestionId: number, decision: 'applied' | 'rejected'): Promise<{ version?: number }> {
  return (await apiClient.post(`/api/trips/${id}/suggestions/${suggestionId}/decision`, { decision })).data
}

export async function fetchCommunityCards(page = 1, pageSize = 12): Promise<any> {
  return (await apiClient.get('/api/community/cards', { params: { page, pageSize } })).data
}

export async function submitCommunityCard(recordId: number, title = ''): Promise<any> {
  return (await apiClient.post('/api/community/cards', { record_id: recordId, title })).data
}

export async function copyCommunityCard(id: number): Promise<any> {
  return (await apiClient.post(`/api/community/cards/${id}/copy`)).data
}

export async function fetchCommunityReviewQueue(status = 'pending'): Promise<any> {
  return (await apiClient.get('/api/community/admin/cards', { params: { status } })).data
}

export async function reviewCommunityCard(id: number, decision: 'approve' | 'reject', note = ''): Promise<any> {
  return (await apiClient.post(`/api/community/admin/cards/${id}/review`, { decision, note })).data
}

export async function createAssistantConversation(payload: any = {}): Promise<any> {
  return (await apiClient.post('/api/assistant/conversations', payload)).data
}

export async function fetchAssistantMessages(id: string): Promise<any> {
  return (await apiClient.get(`/api/assistant/conversations/${encodeURIComponent(id)}/messages`)).data
}

export async function sendAssistantMessage(id: string, payload: any, key = crypto.randomUUID()): Promise<any> {
  return (await apiClient.post(`/api/assistant/conversations/${id}/messages`, payload,
    { headers: { 'Idempotency-Key': key } })).data
}

export async function confirmAssistantProposal(conversationId: string, recordId: number, version: number): Promise<AssistantConfirmation> {
  return (await apiClient.post(`/api/assistant/conversations/${conversationId}/proposals/${recordId}/confirm`, {},
    { headers: { 'If-Match': String(version) } })).data
}

export async function discardAssistantProposal(conversationId: string, recordId: number, version: number): Promise<AssistantDecision> {
  return (await apiClient.post(`/api/assistant/conversations/${conversationId}/proposals/${recordId}/discard`, {},
    { headers: { 'If-Match': String(version) } })).data
}

export async function fetchAssistantProposal(conversationId: string, recordId: number): Promise<AssistantProposal> {
  return (await apiClient.get(`/api/assistant/conversations/${conversationId}/proposals/${recordId}`)).data.data
}

export const tripPlanning = {
  get: async (id: number) => (await apiClient.get(`/api/trips/${id}/planning-input`)).data.data,
  save: async (id: number, planningInput: PlanningInput, revision: number, tripVersion: number) =>
    (await apiClient.put(`/api/trips/${id}/planning-input`, { planning_input: planningInput, planning_revision: revision }, { headers: { 'If-Match': String(tripVersion) } })).data.data,
  activityState: async (id: number, activityId: string, revision: number, tripVersion: number, state: { locked?: boolean; completed?: boolean; lock_mode?: string }) =>
    (await apiClient.post(`/api/trips/${id}/activities/${encodeURIComponent(activityId)}/state`, { ...state, planning_revision: revision }, { headers: { 'If-Match': String(tripVersion) } })).data.data,
}

export async function resumeTask(id: string, key: string): Promise<any> {
  return (await apiClient.post(`/api/tasks/${encodeURIComponent(id)}/resume`, {}, { headers: { 'Idempotency-Key': key } })).data
}

export function clearTripCache(id?: number): void {
  if (id != null && Number(sessionStorage.getItem('tripPlanId')) !== id) return
  for (const key of ['tripPlan', 'tripPlanId', 'tripPlanVersion', 'tripQuality', 'tripUnsaved', 'pendingRevision']) sessionStorage.removeItem(key)
}

export default apiClient

// 行程执行工作台：所有变更均由 Java 校验当前账号与行程版本。
export const tripOperations = {
  workspace: async (id: number) => (await apiClient.get(`/api/trips/${id}/workspace`)).data.data,
  check: async (id: number, version: number, dayIndex: number) => (await apiClient.post(`/api/trips/${id}/checks`, {}, { params: { day_index: dayIndex }, headers: { 'If-Match': version } })).data,
  latestCheck: async (id: number, dayIndex: number) => (await apiClient.get(`/api/trips/${id}/checks/latest`, { params: { day_index: dayIndex } })).data.data,
  dailyChecks: async (id: number) => (await apiClient.get<{ data: DailyTripCheck[] }>(`/api/trips/${id}/checks/latest`, { params: { all_days: true } })).data.data,
  acknowledge: async (id: number, riskId: number, version: number) => (await apiClient.post(`/api/trips/${id}/risks/${riskId}/acknowledge`, {}, { headers: { 'If-Match': version } })).data,
  reorder: async (id: number, version: number, dayIndex: number, poiIds: string[], description: string) =>
    (await apiClient.put(`/api/trips/${id}/workspace/day-order`, { day_index: dayIndex, poi_ids: poiIds, description }, { headers: { 'If-Match': version } })).data,
  commitments: async (id: number) => (await apiClient.get(`/api/trips/${id}/commitments`)).data.data,
  addCommitment: async (id: number, body: any, key: string) =>
    (await apiClient.post(`/api/trips/${id}/commitments`, body, { headers: { 'Idempotency-Key': key } })).data,
  updateCommitment: async (id: number, itemId: number, version: number, body: any) =>
    (await apiClient.put(`/api/trips/${id}/commitments/${itemId}`, body, { headers: { 'If-Match': version } })).data,
  expenses: async (id: number) => (await apiClient.get(`/api/trips/${id}/expenses`)).data,
  addExpense: async (id: number, body: any, key: string) =>
    (await apiClient.post(`/api/trips/${id}/expenses`, body, { headers: { 'Idempotency-Key': key } })).data,
  voidExpense: async (id: number, expenseId: number, reason: string) =>
    (await apiClient.post(`/api/trips/${id}/expenses/${expenseId}/void`, { reason })).data,
  members: async (id: number) => (await apiClient.get(`/api/trips/${id}/members`)).data.data,
  invite: async (id: number, username: string, role: 'viewer' | 'editor') =>
    (await apiClient.post(`/api/trips/${id}/members`, { username, role })).data,
  removeMember: async (id: number, userId: number) => (await apiClient.delete(`/api/trips/${id}/members/${userId}`)).data,
  decline: async (id: number) => (await apiClient.delete(`/api/trips/${id}/members/me`)).data,
  invitations: async () => (await apiClient.get('/api/trips/invitations')).data.data,
  accept: async (id: number) => (await apiClient.post(`/api/trips/${id}/members/accept`)).data,
  notifications: async () => (await apiClient.get('/api/notifications')).data.data,
  readNotification: async (id: number) => (await apiClient.post(`/api/notifications/${id}/read`)).data,
  usage: async () => (await apiClient.get('/api/usage/summary')).data.data,
  usagePolicy: async (limit: number) => (await apiClient.put('/api/usage/policy', { monthly_token_warning_limit: limit })).data.data,
}

export function storeTripResult(response: TripPlanResponse): void {
  sessionStorage.removeItem('tripUnsaved')
  sessionStorage.setItem('tripPlan', JSON.stringify(response.data))
  sessionStorage.setItem('tripPlanId', String(response.id || 0))
  sessionStorage.setItem('tripPlanVersion', String(response.version || 1))
  sessionStorage.setItem('tripQuality', JSON.stringify(response.quality || {}))
}

export const accountEmail = {
  options: async () => (await apiClient.get('/api/auth/options')).data,
  status: async () => (await apiClient.get('/api/account/email')).data,
  bind: async (payload: { email: string; password: string; totp_code?: string }) => (await apiClient.post('/api/account/email', payload)).data,
  resend: async () => (await apiClient.post('/api/account/email/resend')).data,
  confirm: async (token: string) => (await apiClient.post('/api/auth/email/confirm', { token })).data,
  requestReset: async (email: string) => (await apiClient.post('/api/auth/email/request-reset', { email })).data,
  reset: async (payload: { token: string; new_password: string; totp_code?: string }) => (await apiClient.post('/api/auth/email/reset', payload)).data,
  preferences: async () => (await apiClient.get('/api/account/notification-preferences')).data,
  savePreferences: async (email_enabled: boolean) => (await apiClient.put('/api/account/notification-preferences', { email_enabled })).data,
}
