/**
 * 工单检测附件 API facade（2.3.0）。
 *
 * 复用 client.ts 的 axios 实例（baseURL + 鉴权拦截）；附件只在本工单内可见，
 * 原件下载/预览走带鉴权的 blob 请求，不把文件路径或 token 暴露到 URL。
 */
import { http } from './client'

export type InspectionSourceType = 'pdf' | 'csv' | 'image'
export type InspectionParseStatus = 'ok' | 'partial' | 'failed'
export type InspectionReportStatus = 'parsed' | 'confirmed'
export type InspectionEntryKind = 'dtc' | 'measurement' | 'note'

export interface InspectionEntryBase {
  code: string
  label: string
  value: string
  unit: string
}

export interface InspectionEntry {
  id: number
  report_id: number
  kind: InspectionEntryKind
  /** 生效值：已校正时取校正结果 */
  code: string
  label: string
  value: string
  unit: string
  /** 原始识别值，用于校正后回看 */
  base: InspectionEntryBase
  raw_text: string
  page_no: number | null
  line_no: number | null
  confidence: number | null
  corrected: boolean
  created_at: string | null
}

export interface InspectionCounts {
  dtc: number
  measurement: number
  note: number
  corrected: number
  total: number
}

export interface InspectionMismatch {
  field: 'vin' | 'plate' | string
  profile: string
  detected: string
}

export interface InspectionPage {
  page_no: number
  text: string
}

export interface InspectionReport {
  id: number
  order_id: number
  vehicle_id: number | null
  created_by: number | null
  source_type: InspectionSourceType
  original_filename: string
  content_type: string
  size_bytes: number
  sha256: string
  status: InspectionReportStatus
  parse_status: InspectionParseStatus
  parse_message: string
  detected_vin: string
  detected_plate: string
  vehicle_mismatch: boolean
  mismatch_detail: InspectionMismatch[]
  summary: string
  confirmed_by: number | null
  confirmed_at: string | null
  created_at: string | null
  updated_at: string | null
  counts: InspectionCounts
  entries?: InspectionEntry[]
  pages?: InspectionPage[]
}

export interface InspectionCompareCell {
  value?: string
  unit?: string
  label?: string
  page_no: number | null
  line_no: number | null
  corrected?: boolean
}

export interface InspectionCompareReport {
  id: number
  original_filename: string
  source_type: InspectionSourceType
  status: InspectionReportStatus
  created_at: string | null
  vehicle_mismatch: boolean
}

export interface InspectionComparison {
  order_id: number
  reports: InspectionCompareReport[]
  dtc: {
    code: string
    label: string
    cells: Record<string, InspectionCompareCell>
  }[]
  measurements: {
    label: string
    cells: Record<string, InspectionCompareCell>
  }[]
}

export interface InspectionEntryPatch {
  code?: string
  label?: string
  value?: string
  unit?: string
  reset?: boolean
}

export interface InspectionEntryCreate {
  kind: InspectionEntryKind
  code?: string
  label?: string
  value?: string
  unit?: string
}

export interface InspectionEntryMutation {
  entry: InspectionEntry
  counts: InspectionCounts
}

export interface InspectionConfirmResult {
  id: number
  status: InspectionReportStatus
  summary: string
  already_confirmed: boolean
  counts: InspectionCounts
}

export async function listInspectionReports(orderId: number): Promise<InspectionReport[]> {
  const { data } = await http.get<{ order_id: number; reports: InspectionReport[] }>(
    '/api/inspection-reports',
    { params: { order_id: orderId } },
  )
  return data.reports
}

/** 上传并按类型解析：PDF/CSV 服务端解析，截图走本机 OCR，结果落本工单。 */
export async function uploadInspectionReport(
  orderId: number,
  vehicleId: number | null,
  file: File,
): Promise<InspectionReport> {
  const form = new FormData()
  form.append('order_id', String(orderId))
  if (vehicleId != null) form.append('vehicle_id', String(vehicleId))
  form.append('file', file, file.name)
  const { data } = await http.post<InspectionReport>('/api/inspection-reports', form, {
    timeout: 180000,
  })
  return data
}

export async function fetchInspectionReport(reportId: number): Promise<InspectionReport> {
  const { data } = await http.get<InspectionReport>(`/api/inspection-reports/${reportId}`)
  return data
}

/** 带鉴权取原件；组件用 object URL 预览/下载，避免把 token 放进 <a href>。 */
export async function fetchInspectionFileBlob(reportId: number): Promise<Blob> {
  const { data } = await http.get<Blob>(`/api/inspection-reports/${reportId}/file`, {
    responseType: 'blob',
    timeout: 60000,
  })
  return data
}

export async function correctInspectionEntry(
  reportId: number,
  entryId: number,
  patch: InspectionEntryPatch,
): Promise<InspectionEntryMutation> {
  const { data } = await http.patch<InspectionEntryMutation>(
    `/api/inspection-reports/${reportId}/entries/${entryId}`,
    patch,
  )
  return data
}

export async function addInspectionEntry(
  reportId: number,
  input: InspectionEntryCreate,
): Promise<InspectionEntryMutation> {
  const { data } = await http.post<InspectionEntryMutation>(
    `/api/inspection-reports/${reportId}/entries`,
    input,
  )
  return data
}

export async function deleteInspectionEntry(
  reportId: number,
  entryId: number,
): Promise<{ ok: boolean; counts: InspectionCounts }> {
  const { data } = await http.delete<{ ok: boolean; counts: InspectionCounts }>(
    `/api/inspection-reports/${reportId}/entries/${entryId}`,
  )
  return data
}

export async function confirmInspectionReport(
  reportId: number,
  note = '',
  acknowledgeMismatch = false,
): Promise<InspectionConfirmResult> {
  const { data } = await http.post<InspectionConfirmResult>(
    `/api/inspection-reports/${reportId}/confirm`,
    { note, acknowledge_mismatch: acknowledgeMismatch },
  )
  return data
}

export async function relinkInspectionVehicle(
  reportId: number,
  vehicleId: number | null,
): Promise<InspectionReport> {
  const { data } = await http.patch<InspectionReport>(
    `/api/inspection-reports/${reportId}`,
    { vehicle_id: vehicleId },
  )
  return data
}

export async function deleteInspectionReport(reportId: number): Promise<{ ok: boolean }> {
  const { data } = await http.delete<{ ok: boolean }>(`/api/inspection-reports/${reportId}`)
  return data
}

export async function compareInspectionReports(
  orderId: number,
  ids?: number[],
): Promise<InspectionComparison> {
  const params: Record<string, string | number> = { order_id: orderId }
  if (ids && ids.length) params.ids = ids.join(',')
  const { data } = await http.get<InspectionComparison>('/api/inspection-reports/compare', { params })
  return data
}
