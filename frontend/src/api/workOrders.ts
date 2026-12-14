/**
 * 门店工单 API facade（2.3.0）。
 *
 * 领域类型、状态机默认值与纯工具集中在此，页面只依赖这里导出的类型与函数。
 * 状态流转按钮优先使用 `GET /meta` 返回的 transitions；默认表仅作兜底。
 * 复用 client.ts 的 axios 实例（baseURL + 鉴权拦截），不重复造请求层。
 */
import {
  http,
  type CaseStatus,
  type DiagBrief,
  type NormalizedSummaryCard,
  type SummaryCard,
  normalizeSummaryCard,
} from './client'
import type { ChipTone } from '../components/ui-types'

/* ───────────────────────── 领域类型 ───────────────────────── */

/** 工单状态（后端契约）：待接车 → 到店 → 待客户确认 → 维修中 → 待交车 → 已完成；另有取消/未到店。 */
export type WorkOrderStatus =
  | 'pending' // 待接车
  | 'arrived' // 已到店
  | 'awaiting_confirm' // 待客户确认
  | 'repairing' // 维修中
  | 'awaiting_delivery' // 待交车
  | 'completed' // 已完成
  | 'cancelled' // 已取消
  | 'no_show' // 未到店

/** 假设状态（后端 hypotheses.state）：提议/确认/排除/重开。 */
export type HypothesisState = 'proposed' | 'confirmed' | 'excluded' | 'reopened'

/** 单条检测事实：后端 inspect 提交 string[]；详情可能回结构化对象，统一用联合类型兜底。 */
export type InspectionFact =
  | string
  | {
      label?: string
      value?: string
      unit?: string
      source?: string
      confirmed?: boolean
      by?: string
      at?: string | null
    }

export interface WorkOrderHypothesis {
  id?: number
  title: string
  state: HypothesisState
  note?: string
}

/** 时间线行（后端 WorkOrderTimeline）：action 为内部动作码，note 为补充说明。 */
export interface WorkOrderEvent {
  id?: number | string
  actor_id?: number | null
  actor_name?: string
  action?: string
  from_status?: string
  to_status?: string
  note?: string
  created_at?: string | null
}

/** ai_diag：public_diag 下发形状，hypotheses 为 {title} 对象数组。 */
export interface AiDiag {
  severity?: string
  summary?: string
  hypotheses?: Array<{ title?: string } | string>
  steps?: string[]
  pending_checks?: string[]
  note?: string
}

export interface WorkOrderVehicle {
  id?: number | null
  brand?: string
  model_name?: string
  model_year?: string
  plate_no?: string
  vin?: string
  power_type?: string
  mileage?: number | null
}

export interface WorkOrderCaseRef {
  id: number
  status: CaseStatus
  review_note: string | null
  created_at: string | null
}

/** 列表行（GET /api/work-orders → orders[]）。 */
export interface WorkOrderSummary {
  id: number
  order_no: string
  status: WorkOrderStatus
  customer_name: string
  customer_phone: string
  vehicle_id: number | null
  vehicle_plate: string
  vehicle_line: string
  appointment_time: string | null
  arrived_at: string | null
  bay_no: string | null
  assigned_tech_id: number | null
  assigned_tech_name: string
  created_at: string | null
  completed_at: string | null
  case_status: CaseStatus | null
  rework_of_id: number | null
  /** 是否存在待审批的转交申请。 */
  transfer_pending?: boolean
  /** 旧单缺技师/待调度，需要管理员派工。 */
  needs_assignment?: boolean
}

/** 转交申请状态。 */
export type TransferStatus =
  | 'pending' // 待审批
  | 'approved' // 已批准
  | 'rejected' // 已驳回
  | 'withdrawn' // 店员撤回
  | 'closed' // 已关闭（工单终结等）
  | 'reassigned' // 已转派

/** 工单转交记录（详情 transfers[]，最新在前）。 */
export interface WorkOrderTransfer {
  id: number
  status: TransferStatus
  /** 申请原因（店员填，必填）。 */
  reason: string
  /** 申请补充说明（店员填，可选）。 */
  note: string
  /** 管理员审批说明。 */
  decision_note: string
  /** 发起人（店员）显示名。 */
  from_name: string
  /** 接手人（管理员审批时指定）显示名；待审批时为空。 */
  to_name: string
  created_at: string | null
  decided_at: string | null
}

/** 详情（GET /api/work-orders/{id}）。 */
export interface WorkOrderDetail {
  id: number
  tenant_id?: number
  order_no: string
  vehicle_id: number | null
  customer_id: number | null
  customer_name: string
  customer_phone: string
  contact_authorized: boolean
  contact_note: string
  vehicle_plate: string
  vehicle_brand: string
  vehicle_model: string
  vehicle_year: string
  appointment_id: number | null
  appointment_note?: string
  diagnostic_sources?: string[]
  repairs?: Array<{ id: number; completed_at: string | null; result: string; rework: boolean }>
  session_id: number | null
  source: string
  status: WorkOrderStatus
  note: string
  assigned_tech_id: number | null
  assigned_tech_name: string
  created_by: number | null
  appointment_time: string | null
  duration_minutes: number
  bay_no: string | null
  arrived_at: string | null
  confirmed_at: string | null
  customer_confirmed: boolean
  started_at: string | null
  completed_at: string | null
  delivered_at: string | null
  cancel_reason: string
  no_show_at: string | null
  inspection_facts: InspectionFact[]
  ai_diag: AiDiag | null
  repair_result: string
  corrected_result: string
  reviewed_by: number | null
  reviewed_at: string | null
  review_approved: boolean
  review_note: string
  rework_of_id: number | null
  follow_up_result: string
  follow_up_note: string
  follow_up_at: string | null
  created_at: string | null
  updated_at: string | null
  vehicle: WorkOrderVehicle | null
  timeline: WorkOrderEvent[]
  hypotheses: WorkOrderHypothesis[]
  case: WorkOrderCaseRef | null
  /** 转交记录，最新在前。 */
  transfers?: WorkOrderTransfer[]
  /** 是否存在待审批的转交申请。 */
  transfer_pending?: boolean
  /** 旧单缺技师/待调度，需要管理员派工。 */
  needs_assignment?: boolean
  /** 后端可能附带的历史会话摘要（非契约必需）。 */
  vehicle_history?: DiagBrief[]
}

export interface WorkOrderStatusOption {
  value: WorkOrderStatus
  label: string
}

export interface WorkOrderMeta {
  statuses: WorkOrderStatusOption[]
  bays: string[]
  transitions: Record<string, WorkOrderStatus[]>
}

export interface Technician {
  id: number
  username: string
  display_name: string
  role: string
  /** 管理员选人时后端按工单给出：false 表示该店员不可选（已在处理/不可用）。 */
  available?: boolean
}

export interface CalendarSlot {
  id: number
  order_no: string
  status: WorkOrderStatus
  bay_no: string | null
  appointment_time: string
  end_time: string
  customer_name: string
  vehicle_plate: string
  assigned_tech_name: string
}

export interface WorkOrderCalendar {
  date: string
  bays: string[]
  slots: CalendarSlot[]
}

export interface CreateWorkOrderInput {
  customer_id?: number | null
  customer_name?: string
  customer_phone?: string
  contact_authorized: boolean
  contact_note?: string
  vehicle_id?: number | null
  vehicle_plate?: string
  vehicle_brand?: string
  vehicle_model?: string
  vehicle_year?: string
  session_id?: number | null
  appointment_time?: string | null
  duration_minutes?: number
  bay_no?: string | null
  assigned_tech_id?: number | null
  rework_of_id?: number | null
  note?: string
}

export interface CreateWorkOrderResult {
  id: number
  order_no: string
  status: WorkOrderStatus
  bay_no: string | null
  appointment_time: string | null
}

export interface SimilarCase {
  id: number
  title: string
  symptoms: string
  diagnosis: string
  repair_result: string
  severity: string
  plate_no: string
  score: number
  reviewed_at: string | null
}

/* ───────────────────────── 状态机与标签 ───────────────────────── */

/** 默认流转表与后端 core/work_orders.py TRANSITIONS 一致；实际仍以后端 meta 为准。 */
const DEFAULT_TRANSITIONS: Record<WorkOrderStatus, WorkOrderStatus[]> = {
  pending: ['arrived', 'cancelled', 'no_show'],
  arrived: ['awaiting_confirm', 'completed', 'cancelled'],
  awaiting_confirm: ['repairing', 'arrived', 'completed', 'cancelled'],
  repairing: ['awaiting_delivery', 'completed', 'cancelled'],
  awaiting_delivery: ['completed', 'cancelled'],
  completed: [],
  cancelled: [],
  no_show: [],
}

export const WORK_ORDER_STATUS_META: Record<WorkOrderStatus, { label: string; tone: ChipTone }> = {
  pending: { label: '待接车', tone: 'info' },
  arrived: { label: '已到店', tone: 'accent' },
  awaiting_confirm: { label: '待客户确认', tone: 'warn' },
  repairing: { label: '维修中', tone: 'warn' },
  awaiting_delivery: { label: '待交车', tone: 'accent' },
  completed: { label: '已完成', tone: 'ok' },
  cancelled: { label: '已取消', tone: 'neutral' },
  no_show: { label: '未到店', tone: 'danger' },
}

export const HYPOTHESIS_STATE_META: Record<HypothesisState, { label: string; tone: ChipTone }> = {
  proposed: { label: '待确认', tone: 'warn' },
  confirmed: { label: '已确认', tone: 'ok' },
  excluded: { label: '已排除', tone: 'neutral' },
  reopened: { label: '已重开', tone: 'info' },
}

export const TRANSFER_STATUS_META: Record<TransferStatus, { label: string; tone: ChipTone }> = {
  pending: { label: '待审批', tone: 'warn' },
  approved: { label: '已批准', tone: 'ok' },
  rejected: { label: '已驳回', tone: 'danger' },
  withdrawn: { label: '已撤回', tone: 'neutral' },
  closed: { label: '已关闭', tone: 'neutral' },
  reassigned: { label: '已转派', tone: 'info' },
}

const SOURCE_LABEL: Record<string, string> = {
  appointment: '预约转单',
  walk_in: '到店建单',
  phone: '电话建单',
  ai_session: 'AI 接诊',
  owner: '车主建单',
  rework: '返修单',
  staff: '店员建单',
}

export function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source ?? '—'
}

/** 状态流转：优先使用后端 meta.transitions，缺失时退回默认表。 */
export function nextStatuses(from: WorkOrderStatus, meta?: WorkOrderMeta | null): WorkOrderStatus[] {
  const fromMeta = meta?.transitions?.[from]
  if (Array.isArray(fromMeta)) return [...fromMeta]
  return [...(DEFAULT_TRANSITIONS[from] ?? [])]
}

export function canTransition(from: WorkOrderStatus, to: WorkOrderStatus, meta?: WorkOrderMeta | null): boolean {
  return nextStatuses(from, meta).includes(to)
}

/** 「快速完工」：后端 complete 允许从到店/待确认/维修中/待交车直接完成。 */
export function canQuickComplete(status: WorkOrderStatus): boolean {
  return status === 'arrived' || status === 'awaiting_confirm' || status === 'repairing' || status === 'awaiting_delivery'
}

/* ───────────────────────── 纯工具 ───────────────────────── */

/** 去掉空白与连字符，保留可选的国际区号「+」前缀。 */
export function normalizePhone(input: string): string {
  const raw = (input ?? '').trim()
  const plus = raw.startsWith('+')
  const digits = raw.replace(/\D/g, '')
  return plus ? `+${digits}` : digits
}

/** 手机/固话宽松校验：去掉符号后 7–15 位数字即视为可拨打。 */
export function isValidPhone(input: string): boolean {
  const digits = normalizePhone(input).replace(/^\+/, '')
  return digits.length >= 7 && digits.length <= 15
}

/** 展示用脱敏：保留前 3 与后 4 位，中间以 **** 代替。 */
export function maskPhone(input: string): string {
  const normalized = normalizePhone(input)
  const digits = normalized.replace(/^\+/, '')
  if (digits.length < 7) return normalized || '—'
  return `${digits.slice(0, 3)}****${digits.slice(-4)}`
}

/** 车辆一句话：品牌 车型 年款 · 车牌（缺失项自动跳过）。 */
export function vehicleSummaryLine(v: {
  brand?: string | null
  model_name?: string | null
  model_year?: string | null
  plate_no?: string | null
}): string {
  const base = [v.brand, v.model_name, v.model_year].map((x) => (x ?? '').trim()).filter(Boolean).join(' ')
  const plate = (v.plate_no ?? '').trim()
  if (base && plate) return `${base} · ${plate}`
  return base || plate
}

/** 两个半开区间 [aStart,aEnd) 与 [bStart,bEnd) 是否重叠。 */
export function overlaps(aStart: string, aEnd: string, bStart: string, bEnd: string): boolean {
  const as = Date.parse(aStart)
  const ae = Date.parse(aEnd)
  const bs = Date.parse(bStart)
  const be = Date.parse(bEnd)
  if ([as, ae, bs, be].some((n) => Number.isNaN(n))) return false
  return as < be && bs < ae
}

/** 由开始时间与时长推算结束时间（ISO 字符串）。 */
export function addMinutes(iso: string, minutes: number): string {
  const start = Date.parse(iso)
  if (Number.isNaN(start)) return iso
  const d = new Date(start + minutes * 60000)
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:00`
}

export interface CalendarCandidate {
  bay_no: string | null
  start: string
  end: string
  exclude_id?: number | string | null
}

export interface BayConflict {
  with_id: number | string
  with_order_no: string
  start: string
  end: string
}

/**
 * 工位冲突预检：同一工位在时间上重叠即冲突（工位 1/2/3 各一席）。
 * 服务端仍会二次校验（满 409）；这里仅用于建单/改约即时提示。
 */
export function detectBayConflicts(
  slots: Array<{ id: number | string; order_no?: string; bay_no: string | null; appointment_time: string; end_time: string }>,
  candidate: CalendarCandidate,
): BayConflict[] {
  const out: BayConflict[] = []
  if (!candidate.bay_no) return out
  for (const slot of slots) {
    if (candidate.exclude_id != null && slot.id === candidate.exclude_id) continue
    if (slot.bay_no !== candidate.bay_no) continue
    if (!overlaps(candidate.start, candidate.end, slot.appointment_time, slot.end_time)) continue
    out.push({
      with_id: slot.id,
      with_order_no: slot.order_no ?? String(slot.id),
      start: slot.appointment_time,
      end: slot.end_time,
    })
  }
  return out
}

/** 是否管理员：仅管理员可调度、复核、审批转交、选择可用店员。 */
export function isAdminRole(role: string | null | undefined): boolean {
  return role === 'admin'
}

/**
 * 店员是否可操作该工单（检测/维修/交车等生命周期动作）。
 * 仅店员本人负责的工单可操作；管理员与「非本人负责」的店员均为只读。
 */
export function canStaffOperate(
  role: string | null | undefined,
  userId: number | null | undefined,
  assignedTechId: number | null | undefined,
): boolean {
  return role === 'staff' && userId != null && assignedTechId != null && assignedTechId === userId
}

/**
 * 未到预约时间不开放「未到店」：无预约时间或已到/已过预约时间才可标记未到店。
 * 依赖调用方传入的 now，便于纯函数测试。
 */
export function canMarkNoShow(
  appointmentTime: string | null | undefined,
  now: number = Date.now(),
): boolean {
  if (!appointmentTime) return true
  const start = Date.parse(appointmentTime)
  if (Number.isNaN(start)) return true
  return now >= start
}

/** 只有管理员可以提交指定工位。清空选择和自动分配都省略字段。 */
export function baySelection(isAdmin: boolean, bay: string | null): { bay_no?: string } {
  return isAdmin && bay ? { bay_no: bay } : {}
}

/** 关联车主预约或已登记到店后，只能调工位和用时。 */
export function canRescheduleTime(appointmentId: number | null | undefined, hasArrived = false): boolean {
  return appointmentId == null && !hasArrived
}

/** 结束时间 = 预约/开始时间 + 用时；缺时间返回 null。 */
export function scheduleEndTime(
  appointmentTime: string | null | undefined,
  durationMinutes: number | null | undefined,
): string | null {
  if (!appointmentTime) return null
  const minutes = durationMinutes ?? 0
  return addMinutes(appointmentTime, minutes)
}

/** 是否存在待审批的转交申请。 */
export function hasPendingTransfer(
  transfers: ReadonlyArray<{ status: TransferStatus }> | null | undefined,
): boolean {
  return (transfers ?? []).some((item) => item.status === 'pending')
}

/** 取最新一条待审批转交（用于店员撤回），无则 null。 */
export function latestPendingTransfer<T extends { status: TransferStatus }>(
  transfers: readonly T[] | null | undefined,
): T | null {
  return (transfers ?? []).find((item) => item.status === 'pending') ?? null
}

/** 时间线动作码 → 中文短语。 */
const ACTION_LABEL: Record<string, string> = {
  created: '创建工单',
  updated: '更新工单',
  assigned: '分派技师',
  reassigned: '转派工单',
  transfer_requested: '申请转交',
  transfer_approved: '批准转交',
  transfer_rejected: '驳回转交',
  transfer_withdrawn: '撤回转交',
  transfer_reassigned: '转派工单',
  transfer_closed: '关闭转交',
  scheduled: '调整排期',
  arrived: '到店接车',
  no_show: '标记未到店',
  cancelled: '取消工单',
  inspected: '提交检测',
  customer_confirmed: '客户确认',
  customer_declined: '客户未确认',
  repair_completed: '维修完成',
  completed: '工单完成',
  hypothesis_updated: '更新假设',
  corrected: '纠正结论',
  reviewed: '复核',
  follow_up: '回访',
}

/** 时间线按时间升序稳定排序（缺失时间保持原序）。 */
export function sortTimeline(events: WorkOrderEvent[]): WorkOrderEvent[] {
  return events
    .map((event, index) => ({ event, index }))
    .sort((a, b) => {
      const ta = a.event.created_at ? Date.parse(a.event.created_at) : NaN
      const tb = b.event.created_at ? Date.parse(b.event.created_at) : NaN
      if (Number.isNaN(ta) || Number.isNaN(tb) || ta === tb) return a.index - b.index
      return ta - tb
    })
    .map((wrapped) => wrapped.event)
}

export function eventAt(event: WorkOrderEvent): string {
  return event.created_at ?? ''
}

export function eventLabel(event: WorkOrderEvent): string {
  return ACTION_LABEL[event.action ?? ''] ?? event.action ?? '更新'
}

/** 时间线事件归一为可显示文本：中文动作 + 备注。 */
export function eventText(event: WorkOrderEvent): string {
  const label = eventLabel(event)
  return event.note ? `${label} · ${event.note}` : label
}

export function eventActor(event: WorkOrderEvent): string {
  return event.actor_name || '系统'
}

/** 检测事实归一为可显示文本。 */
export function factText(fact: InspectionFact): string {
  if (typeof fact === 'string') return fact
  const value = fact.value ?? ''
  const unit = fact.unit ? ` ${fact.unit}` : ''
  return fact.label ? `${fact.label}：${value}${unit}` : `${value}${unit}`
}

/** 归一摘要卡：模板无需到处兜底数组字段。 */
export function normalizedCard(card: SummaryCard | null | undefined): NormalizedSummaryCard | null {
  return normalizeSummaryCard(card ?? null)
}

/** 归一 ai_diag（public_diag 形状）：hypotheses 由 {title} 对象压成标题数组。 */
export function normalizeAiDiag(raw: AiDiag | null | undefined): NormalizedSummaryCard | null {
  if (!raw || typeof raw !== 'object') return null
  const strList = (value: unknown): string[] =>
    Array.isArray(value)
      ? value.map((item) => (typeof item === 'string' ? item : '')).filter((item) => item.trim().length > 0)
      : []
  const hypotheses = Array.isArray(raw.hypotheses)
    ? raw.hypotheses
        .map((h) => (typeof h === 'string' ? h : typeof h?.title === 'string' ? h.title : ''))
        .map((t) => t.trim())
        .filter(Boolean)
    : []
  return {
    severity: typeof raw.severity === 'string' ? raw.severity : '',
    summary: typeof raw.summary === 'string' ? raw.summary : '',
    hypotheses,
    steps: strList(raw.steps),
    pending_checks: strList(raw.pending_checks),
    note: typeof raw.note === 'string' ? raw.note : '',
  }
}

/** 相似案例排序：匹配分从高到低，分数相同保持原序。 */
export function rankSimilarCases(cases: SimilarCase[]): SimilarCase[] {
  return [...cases]
    .map((item, index) => ({ item, index }))
    .sort((a, b) => (b.item.score !== a.item.score ? b.item.score - a.item.score : a.index - b.index))
    .map((wrapped) => wrapped.item)
}

/* ───────────────────────── API ───────────────────────── */

export function workOrderErrorMessage(e: unknown, fallback: string): string {
  const resp = (e as { response?: { data?: { detail?: string } } }).response
  return resp?.data?.detail ?? fallback
}

export type WorkOrderListScope = 'active' | 'history' | 'transfers' | 'unassigned'

export async function listWorkOrders(params?: {
  status?: WorkOrderStatus | ''
  vehicle_id?: number
  customer_id?: number
  tech_id?: number
  bay_no?: string
  date?: string
  q?: string
  scope?: WorkOrderListScope
  limit?: number
  offset?: number
}): Promise<{ orders: WorkOrderSummary[]; total: number }> {
  const { data } = await http.get<{ orders: WorkOrderSummary[]; total: number }>('/api/work-orders', {
    params: {
      status: params?.status || undefined,
      vehicle_id: params?.vehicle_id,
      customer_id: params?.customer_id,
      tech_id: params?.tech_id,
      bay_no: params?.bay_no,
      date: params?.date || undefined,
      q: params?.q || undefined,
      scope: params?.scope || undefined,
      limit: params?.limit ?? 50,
      offset: params?.offset ?? 0,
    },
  })
  return data
}

export async function fetchWorkOrder(id: number): Promise<WorkOrderDetail> {
  const { data } = await http.get<WorkOrderDetail>(`/api/work-orders/${id}`)
  return data
}

export async function fetchWorkOrderMeta(): Promise<WorkOrderMeta> {
  const { data } = await http.get<WorkOrderMeta>('/api/work-orders/meta')
  return data
}

/** 可用技师列表：`/techs` 仅管理员可用；带 order_id 时后端按工单给出 available 标记。 */
export async function fetchTechnicians(orderId?: number): Promise<Technician[]> {
  const { data } = await http.get<{ technicians: Technician[] }>('/api/work-orders/techs', {
    params: orderId != null ? { order_id: orderId } : undefined,
  })
  return data.technicians
}

export async function fetchCalendar(date: string): Promise<WorkOrderCalendar> {
  const { data } = await http.get<WorkOrderCalendar>('/api/work-orders/calendar', { params: { date } })
  return data
}

export async function createWorkOrder(input: CreateWorkOrderInput): Promise<CreateWorkOrderResult> {
  const { data } = await http.post<CreateWorkOrderResult>('/api/work-orders', input)
  return data
}

export async function convertAppointment(appointmentId: number): Promise<CreateWorkOrderResult> {
  const { data } = await http.post<CreateWorkOrderResult>(
    `/api/work-orders/from-appointment/${appointmentId}`,
    {},
  )
  return data
}

/**
 * 管理员直接派工/转派。contract：`{ tech_id, reason }`，直接转派必填原因。
 * 返回（若后端附带）最新详情由调用方按需使用。
 */
export async function assignWorkOrder(id: number, techId: number, reason: string): Promise<void> {
  await http.post(`/api/work-orders/${id}/assign`, { tech_id: techId, reason })
}

/**
 * 店员申请转交：只填原因（必填）与补充说明（可选），不指定接手人。
 * 成功返回完整工单详情。
 */
export async function applyTransfer(
  id: number,
  input: { reason: string; note?: string },
): Promise<WorkOrderDetail> {
  const { data } = await http.post<WorkOrderDetail>(`/api/work-orders/${id}/transfers`, input)
  return data
}

/** 店员撤回自己待审批的转交申请。返回完整工单详情。 */
export async function withdrawTransfer(id: number, transferId: number): Promise<WorkOrderDetail> {
  const { data } = await http.post<WorkOrderDetail>(
    `/api/work-orders/${id}/transfers/${transferId}/withdraw`,
    {},
  )
  return data
}

/** 管理员批准转交：指定同店可用店员 tech_id，可附审批说明。返回完整工单详情。 */
export async function approveTransfer(
  id: number,
  transferId: number,
  input: { tech_id: number; note?: string },
): Promise<WorkOrderDetail> {
  const { data } = await http.post<WorkOrderDetail>(
    `/api/work-orders/${id}/transfers/${transferId}/approve`,
    input,
  )
  return data
}

/** 管理员驳回转交：需填写驳回说明。返回完整工单详情。 */
export async function rejectTransfer(
  id: number,
  transferId: number,
  input: { note: string },
): Promise<WorkOrderDetail> {
  const { data } = await http.post<WorkOrderDetail>(
    `/api/work-orders/${id}/transfers/${transferId}/reject`,
    input,
  )
  return data
}

export async function scheduleWorkOrder(
  id: number,
  input: { appointment_time: string; duration_minutes?: number; bay_no?: string | null },
): Promise<void> {
  await http.post(`/api/work-orders/${id}/schedule`, input)
}

export async function arriveWorkOrder(id: number, note?: string): Promise<void> {
  await http.post(`/api/work-orders/${id}/arrive`, { note })
}

export async function noShowWorkOrder(id: number, reason?: string): Promise<void> {
  await http.post(`/api/work-orders/${id}/no-show`, { reason })
}

export async function cancelWorkOrder(id: number, reason?: string): Promise<void> {
  await http.post(`/api/work-orders/${id}/cancel`, { reason })
}

export async function inspectWorkOrder(id: number, input: { facts: string[]; note?: string }): Promise<void> {
  await http.post(`/api/work-orders/${id}/inspect`, input)
}

export async function confirmWorkOrder(id: number, input: { confirmed: boolean; note?: string }): Promise<void> {
  await http.post(`/api/work-orders/${id}/confirm`, input)
}

export async function repairCompleteWorkOrder(
  id: number,
  input: { repair_result: string; note?: string },
): Promise<void> {
  await http.post(`/api/work-orders/${id}/repair-complete`, input)
}

export async function completeWorkOrder(
  id: number,
  input: { repair_result: string; note?: string; simplified?: boolean },
): Promise<void> {
  await http.post(`/api/work-orders/${id}/complete`, input)
}

export async function setHypothesis(
  id: number,
  input: { title: string; state: HypothesisState; note?: string },
): Promise<void> {
  await http.post(`/api/work-orders/${id}/hypotheses`, input)
}

export async function correctWorkOrder(
  id: number,
  input: { corrected_result: string; note?: string },
): Promise<void> {
  await http.post(`/api/work-orders/${id}/correct`, input)
}

export async function reviewWorkOrder(id: number, input: { approved: boolean; note?: string }): Promise<void> {
  await http.post(`/api/work-orders/${id}/review`, input)
}

export async function followUpWorkOrder(id: number, input: { result: string; note?: string }): Promise<void> {
  await http.post(`/api/work-orders/${id}/follow-up`, input)
}

/** 返修：基于已完成工单新建一张返修单，返回新工单详情。 */
export async function reworkWorkOrder(
  id: number,
  input: { note?: string; appointment_time?: string },
): Promise<WorkOrderDetail> {
  const { data } = await http.post<WorkOrderDetail>(`/api/work-orders/${id}/rework`, input)
  return data
}

/** 无会话工单沉淀案例：POST /api/cases（work_order_id），需 completed 且已复核。 */
export async function submitWorkOrderCase(
  workOrderId: number,
  repairResult?: string,
): Promise<{ id: number; status: CaseStatus }> {
  const { data } = await http.post<{ id: number; status: CaseStatus }>('/api/cases', {
    work_order_id: workOrderId,
    repair_result: repairResult,
  })
  return data
}

/** 相似审核案例：后端按车型/工单匹配已审核案例，避免跨车型引用全量案例。 */
export async function listSimilarCases(id: number): Promise<SimilarCase[]> {
  const { data } = await http.get<{ cases: SimilarCase[] }>(`/api/work-orders/${id}/similar-cases`)
  return data.cases
}
