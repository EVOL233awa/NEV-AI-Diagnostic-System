/**
 * 诊断会话 API + SSE 流式解析。
 * send/answers 走 fetch POST + ReadableStream（axios 不便处理流），其余走 http 实例。
 */
import { TOKEN_KEY, getApiBase, handleAuthExpired, http } from './client'
import type { TriageResult } from '../utils/triage'

export interface SessionInfo {
  id: number
  title: string
  status: string
  has_pending: boolean
  vehicle?: {
    id: number
    brand: string
    model_name: string
    plate_no: string
    mileage: number | null
  } | null
}

export interface DiagHypothesis {
  title: string
}

/** 诊断可信状态（由诊断组计算）：未提供时按历史结论处理。 */
export type DiagOutcome =
  | 'preliminary'
  | 'needs_visit'
  | 'insufficient'
  | 'incomplete'
  | 'reviewed'
  | 'legacy'

export interface DiagResult {
  severity: 'green' | 'yellow' | 'red'
  summary: string
  hypotheses: DiagHypothesis[]
  steps: string[]
  pending_checks: string[]
  /** 诊断可信状态；缺省（旧记录/诊断组未接入）时不展示状态标签 */
  outcome?: DiagOutcome
}

export type ChipToneName = 'neutral' | 'accent' | 'ok' | 'warn' | 'danger' | 'info'

export interface DiagOutcomeMeta {
  label: string
  tone: ChipToneName
  /** incomplete 时不显示可能误导的诊断内容 */
  hideDiagnosis: boolean
  /** 允许人工直接预约/转人工 */
  bookable: boolean
}

/** 诊断状态 → 展示口径（未知/缺省返回 null，保持原有诊断卡样式）。 */
export function diagOutcomeMeta(outcome?: string | null): DiagOutcomeMeta | null {
  switch (outcome) {
    case 'preliminary':
      return { label: '初步判断', tone: 'info', hideDiagnosis: false, bookable: false }
    case 'needs_visit':
      return { label: '建议到店', tone: 'warn', hideDiagnosis: false, bookable: true }
    case 'insufficient':
      return { label: '信息不足', tone: 'neutral', hideDiagnosis: false, bookable: true }
    case 'incomplete':
      return { label: '诊断未完成', tone: 'danger', hideDiagnosis: true, bookable: true }
    case 'reviewed':
      return { label: '已人工复核', tone: 'ok', hideDiagnosis: false, bookable: false }
    case 'legacy':
      return { label: '历史结论', tone: 'neutral', hideDiagnosis: false, bookable: false }
    default:
      return null
  }
}

export interface PendingQuestion {
  id: string
  question: string
  options: string[]
  allow_free?: boolean
}

/** 独立安全事件（后端 role=safety 的 Message，结构化字段在 safety）。 */
export interface SafetyEvent extends TriageResult {
  status?: 'active' | 'clarify' | 'corrected'
  trigger?: string
  at?: string
  corrects_id?: number | null
}

/** 历史回放里的工具轨迹（后端由 tool_calls + tool 结果行拼装） */
export interface HistoryToolTrace {
  name: string
  arguments: string
  result: string | null
}

export interface HistoryMessage {
  id: number
  role: 'user' | 'assistant' | 'safety'
  content: string
  diag: DiagResult | null
  tools?: HistoryToolTrace[]
  safety?: SafetyEvent | null
}

export interface SseEvent {
  event: string
  data: Record<string, unknown>
}

export async function recordSafety(id: number, content: string): Promise<void> {
  await http.post(`/api/chat/sessions/${id}/safety`, { content })
}

export async function correctSafety(id: number): Promise<void> {
  await http.post(`/api/chat/sessions/${id}/safety/correct`)
}

export async function listSessions(): Promise<SessionInfo[]> {
  const { data } = await http.get<{ sessions: SessionInfo[] }>('/api/chat/sessions')
  return data.sessions
}

export async function createSession(title: string): Promise<{ id: number; title: string }> {
  const { data } = await http.post<{ id: number; title: string }>('/api/chat/sessions', { title })
  return data
}

export async function listMessages(
  sessionId: number,
): Promise<{ messages: HistoryMessage[]; pending_questions: PendingQuestion[] | null }> {
  const { data } = await http.get<{
    messages: HistoryMessage[]
    pending_questions: PendingQuestion[] | null
  }>(`/api/chat/sessions/${sessionId}/messages`)
  return data
}

/** POST 并逐块解析 SSE（event/data 按 \n\n 分帧），逐事件回调。
 * 空闲超时：超过 idleTimeoutMs 没有任何字节（网络断流/服务卡死）主动中断并抛错。 */
export async function streamChat(
  path: string,
  body: Record<string, unknown>,
  onEvent: (ev: SseEvent) => void,
  idleTimeoutMs = 120000,
): Promise<void> {
  const controller = new AbortController()
  let idleTimer = setTimeout(() => controller.abort(), idleTimeoutMs)
  const resetIdle = () => {
    clearTimeout(idleTimer)
    idleTimer = setTimeout(() => controller.abort(), idleTimeoutMs)
  }

  let resp: Response
  try {
    resp = await fetch(`${getApiBase()}${path}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${localStorage.getItem(TOKEN_KEY) ?? ''}`,
      },
      body: JSON.stringify(body),
      signal: controller.signal,
    })
  } catch (err) {
    clearTimeout(idleTimer)
    throw err instanceof DOMException && err.name === 'AbortError'
      ? new Error('连接超时，请重试')
      : err
  }
  if (!resp.ok || !resp.body) {
    clearTimeout(idleTimer)
    if (resp.status === 401) {
      handleAuthExpired()
      throw new Error('登录已过期，请重新登录')
    }
    let detail = `HTTP ${resp.status}`
    try {
      const err = (await resp.json()) as { detail?: string }
      if (err.detail) detail = String(err.detail)
    } catch {
      // 保留默认错误信息
    }
    throw new Error(detail)
  }

  try {
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      resetIdle()
      buf += decoder.decode(value, { stream: true })
      let idx = buf.indexOf('\n\n')
      while (idx >= 0) {
        const block = buf.slice(0, idx)
        buf = buf.slice(idx + 2)
        let event = 'message'
        let data = ''
        for (const line of block.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) data += line.slice(5)
        }
        if (data) {
          try {
            onEvent({ event, data: JSON.parse(data) as Record<string, unknown> })
          } catch {
            // 单帧坏数据跳过，不中断整流
          }
        }
        idx = buf.indexOf('\n\n')
      }
    }
  } catch (err) {
    throw err instanceof DOMException && err.name === 'AbortError'
      ? new Error('连接超时（长时间无响应），请重试')
      : err
  } finally {
    clearTimeout(idleTimer)
  }
}
