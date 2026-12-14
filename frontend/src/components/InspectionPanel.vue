<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import EmptyState from './EmptyState.vue'
import StatusChip from './StatusChip.vue'
import type { ChipTone } from './ui-types'
import {
  addInspectionEntry,
  compareInspectionReports,
  confirmInspectionReport,
  correctInspectionEntry,
  deleteInspectionEntry,
  deleteInspectionReport,
  fetchInspectionFileBlob,
  fetchInspectionReport,
  listInspectionReports,
  relinkInspectionVehicle,
  uploadInspectionReport,
  type InspectionCompareCell,
  type InspectionComparison,
  type InspectionCounts,
  type InspectionEntry,
  type InspectionEntryCreate,
  type InspectionEntryKind,
  type InspectionPage,
  type InspectionParseStatus,
  type InspectionReport,
  type InspectionSourceType,
} from '../api/inspection'

const props = defineProps<{
  orderId: number
  vehicleId: number | null
  canInspect: boolean
  /** 只读：管理员仅查看检测报告，不可上传/校正/增删/确认。 */
  readonly?: boolean
}>()

const emit = defineEmits<{ confirmed: [] }>()

const MAX_BYTES = 10 * 1024 * 1024
const ACCEPT = '.pdf,.csv,.png,.jpg,.jpeg,.bmp,.tif,.tiff,.webp'
const ALLOWED_EXT = ['pdf', 'csv', 'png', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'webp']

const SOURCE_META: Record<InspectionSourceType, { label: string; badge: string }> = {
  pdf: { label: '文本 PDF', badge: 'PDF' },
  csv: { label: '标准 CSV', badge: 'CSV' },
  image: { label: '截图 OCR', badge: 'OCR' },
}
const PARSE_LABEL: Record<InspectionParseStatus, string> = {
  ok: '解析正常',
  partial: '部分识别',
  failed: '解析失败',
}
const PARSE_TONE: Record<InspectionParseStatus, ChipTone> = {
  ok: 'ok',
  partial: 'warn',
  failed: 'danger',
}
const FIELD_LABEL: Record<string, string> = { vin: 'VIN', plate: '车牌' }
const ADD_LABEL: Record<InspectionEntryKind, string> = {
  dtc: '故障码',
  measurement: '检测数据',
  note: '备注',
}

const reports = ref<InspectionReport[]>([])
const loading = ref(false)
const uploading = ref(false)
const uploadingName = ref('')
const uploadError = ref('')
const dragActive = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const activeId = ref<number | null>(null)
const detail = ref<InspectionReport | null>(null)
const detailLoading = ref(false)
const tab = ref('entries')
const anchor = reactive<{ page: number | null; line: number | null }>({ page: null, line: null })

const editingId = ref<number | null>(null)
const draft = reactive({ code: '', label: '', value: '', unit: '' })
const savingEntry = ref(false)
const deletingEntryId = ref<number | null>(null)
const addOpen = ref(false)
const addSaving = ref(false)
const addDraft = reactive<{
  kind: InspectionEntryKind
  code: string
  label: string
  value: string
  unit: string
}>({ kind: 'measurement', code: '', label: '', value: '', unit: '' })

const confirming = ref(false)
const deletingReport = ref(false)
const previewUrl = ref('')
const compareOpen = ref(false)
const comparing = ref(false)
const compareError = ref('')
const comparison = ref<InspectionComparison | null>(null)

const entries = computed(() => detail.value?.entries ?? [])
const dtcEntries = computed(() => entries.value.filter((entry) => entry.kind === 'dtc'))
const measurementEntries = computed(() => entries.value.filter((entry) => entry.kind === 'measurement'))
const noteEntries = computed(() => entries.value.filter((entry) => entry.kind === 'note'))
const confirmed = computed(() => detail.value?.status === 'confirmed')
const canEdit = computed(() => !props.readonly)
const canCompare = computed(() => reports.value.length >= 2)
const canRelink = computed(() =>
  canEdit.value && !!detail.value && !confirmed.value && detail.value.vehicle_id !== props.vehicleId,
)
const hasEntries = computed(() => (detail.value?.counts.total ?? 0) > 0)
const canConfirm = computed(
  () => canEdit.value && props.canInspect && !!detail.value && !confirmed.value && hasEntries.value,
)

function extractError(error: unknown): string {
  const response = (error as { response?: { data?: { detail?: unknown } } }).response
  const detailValue = response?.data?.detail
  if (typeof detailValue === 'string' && detailValue) return detailValue
  if (detailValue && typeof detailValue === 'object') {
    const message = (detailValue as { message?: unknown }).message
    if (typeof message === 'string' && message) return message
  }
  return '操作失败，请稍后重试'
}

function formatSize(bytes: number): string {
  if (!bytes) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function fmtTime(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

function sourceMeta(type: InspectionSourceType): { label: string; badge: string } {
  return SOURCE_META[type] ?? { label: type, badge: type.toUpperCase() }
}

function mismatchText(report: InspectionReport): string {
  const items = report.mismatch_detail ?? []
  if (!items.length) return '附件识别到的车辆信息与档案不一致，请先核对车辆档案。'
  return items
    .map((item) => `${FIELD_LABEL[item.field] ?? item.field}：附件 ${item.detected} ≠ 档案 ${item.profile}`)
    .join('；')
}

function validateFile(file: File): string | null {
  if (!file.size) return '文件为空'
  if (file.size > MAX_BYTES) return '附件超过 10 MiB 限制'
  const name = file.name.toLowerCase()
  const dot = name.lastIndexOf('.')
  const ext = dot >= 0 ? name.slice(dot + 1) : ''
  if (!ALLOWED_EXT.includes(ext)) return '仅支持 PDF、CSV、PNG/JPG/BMP/TIFF/WebP 截图'
  return null
}

async function loadReports(preferredId?: number): Promise<void> {
  if (!props.orderId) return
  loading.value = true
  try {
    const list = await listInspectionReports(props.orderId)
    reports.value = list
    const ids = new Set(list.map((report) => report.id))
    const next = preferredId != null && ids.has(preferredId)
      ? preferredId
      : activeId.value != null && ids.has(activeId.value)
        ? activeId.value
        : list[0]?.id ?? null
    activeId.value = next
    if (next != null) {
      await loadDetail(next)
    } else {
      detail.value = null
      clearPreview()
    }
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    loading.value = false
  }
}

async function loadDetail(id: number): Promise<void> {
  detailLoading.value = true
  try {
    const report = await fetchInspectionReport(id)
    if (activeId.value !== id) return
    detail.value = report
    editingId.value = null
    addOpen.value = false
    tab.value = 'entries'
    anchor.page = null
    anchor.line = null
    await refreshPreview(report)
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    if (activeId.value === id) detailLoading.value = false
  }
}

function selectReport(id: number): void {
  if (activeId.value === id) return
  activeId.value = id
  void loadDetail(id)
}

function clearPreview(): void {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
}

async function refreshPreview(report: InspectionReport): Promise<void> {
  clearPreview()
  if (report.source_type !== 'image') return
  try {
    const blob = await fetchInspectionFileBlob(report.id)
    if (detail.value?.id === report.id) previewUrl.value = URL.createObjectURL(blob)
  } catch {
    // 预览失败不影响识别结果与下载，保持静默
  }
}

function openFilePicker(): void {
  fileInput.value?.click()
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void handleFile(file)
}

function onDrop(event: DragEvent): void {
  dragActive.value = false
  const file = event.dataTransfer?.files?.[0]
  if (file) void handleFile(file)
}

async function handleFile(file: File): Promise<void> {
  if (!canEdit.value) return
  const problem = validateFile(file)
  if (problem) {
    uploadError.value = problem
    return
  }
  uploadError.value = ''
  uploading.value = true
  uploadingName.value = file.name
  try {
    const created = await uploadInspectionReport(props.orderId, props.vehicleId, file)
    if (created.parse_status === 'failed') {
      ElMessage.warning(`原件已导入，但自动解析失败：${created.parse_message || '请人工回查或手动添加'}`)
    } else if (created.parse_status === 'partial') {
      ElMessage.warning(`原件已导入（部分识别）：${created.parse_message || '请核对识别结果'}`)
    } else {
      ElMessage.success(`已导入：故障码 ${created.counts.dtc} 项，检测数据 ${created.counts.measurement} 项`)
    }
    await loadReports(created.id)
  } catch (error) {
    uploadError.value = extractError(error)
    ElMessage.error(uploadError.value)
  } finally {
    uploading.value = false
    uploadingName.value = ''
  }
}

async function downloadOriginal(report: InspectionReport): Promise<void> {
  try {
    const blob = await fetchInspectionFileBlob(report.id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = report.original_filename || 'attachment'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    ElMessage.error(extractError(error))
  }
}

function syncCounts(reportId: number, counts: InspectionCounts): void {
  if (detail.value?.id === reportId) detail.value.counts = counts
  const row = reports.value.find((report) => report.id === reportId)
  if (row) row.counts = counts
}

function replaceEntry(updated: InspectionEntry): void {
  const list = detail.value?.entries
  if (!list) return
  const index = list.findIndex((entry) => entry.id === updated.id)
  if (index >= 0) list.splice(index, 1, updated)
}

function startEdit(entry: InspectionEntry): void {
  if (!canEdit.value) return
  if (confirmed.value) {
    ElMessage.warning('已确认的附件不能修改识别结果')
    return
  }
  editingId.value = entry.id
  draft.code = entry.code
  draft.label = entry.label
  draft.value = entry.value
  draft.unit = entry.unit
}

function cancelEdit(): void {
  editingId.value = null
}

async function saveEdit(entry: InspectionEntry): Promise<void> {
  if (!detail.value) return
  savingEntry.value = true
  try {
    const result = await correctInspectionEntry(detail.value.id, entry.id, {
      code: draft.code,
      label: draft.label,
      value: draft.value,
      unit: draft.unit,
    })
    replaceEntry(result.entry)
    syncCounts(detail.value.id, result.counts)
    editingId.value = null
    ElMessage.success('校正已保存')
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    savingEntry.value = false
  }
}

async function resetEdit(entry: InspectionEntry): Promise<void> {
  if (!detail.value) return
  try {
    const result = await correctInspectionEntry(detail.value.id, entry.id, { reset: true })
    replaceEntry(result.entry)
    syncCounts(detail.value.id, result.counts)
    ElMessage.success('已还原为原始识别值')
  } catch (error) {
    ElMessage.error(extractError(error))
  }
}

async function removeEntry(entry: InspectionEntry): Promise<void> {
  if (!detail.value || confirmed.value || !canEdit.value) return
  const label = entry.kind === 'dtc' ? entry.code : entry.label || entry.value
  try {
    await ElMessageBox.confirm(`删除「${label}」这条识别结果？`, '删除识别结果', { type: 'warning' })
  } catch {
    return
  }
  deletingEntryId.value = entry.id
  try {
    const result = await deleteInspectionEntry(detail.value.id, entry.id)
    detail.value.entries = (detail.value.entries ?? []).filter((item) => item.id !== entry.id)
    syncCounts(detail.value.id, result.counts)
    ElMessage.success('已删除')
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    deletingEntryId.value = null
  }
}

function toggleAdd(kind: InspectionEntryKind): void {
  if (!canEdit.value) return
  if (confirmed.value) {
    ElMessage.warning('已确认的附件不能新增识别结果')
    return
  }
  if (addOpen.value && addDraft.kind === kind) {
    addOpen.value = false
    return
  }
  addOpen.value = true
  addDraft.kind = kind
  addDraft.code = ''
  addDraft.label = ''
  addDraft.value = ''
  addDraft.unit = ''
}

async function submitAdd(): Promise<void> {
  if (!detail.value) return
  const input: InspectionEntryCreate = {
    kind: addDraft.kind,
    code: addDraft.code.trim(),
    label: addDraft.label.trim(),
    value: addDraft.value.trim(),
    unit: addDraft.unit.trim(),
  }
  if (addDraft.kind === 'dtc' && !input.code) {
    ElMessage.warning('请输入故障码（如 P0A80）')
    return
  }
  if (addDraft.kind === 'measurement' && (!input.label || !input.value)) {
    ElMessage.warning('请填写检测项目与数值')
    return
  }
  if (addDraft.kind === 'note' && !input.label && !input.value) {
    ElMessage.warning('请填写备注内容')
    return
  }
  addSaving.value = true
  try {
    const result = await addInspectionEntry(detail.value.id, input)
    detail.value.entries = [...(detail.value.entries ?? []), result.entry]
    syncCounts(detail.value.id, result.counts)
    addOpen.value = false
    ElMessage.success('已添加识别结果')
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    addSaving.value = false
  }
}

function pageLines(page: InspectionPage): string[] {
  return page.text.split(/\r?\n/)
}

function lineDomId(pageNo: number, lineNo: number): string {
  return `inspection-${detail.value?.id ?? 0}-p${pageNo}-l${lineNo}`
}

function isAnchor(pageNo: number, lineNo: number): boolean {
  return anchor.page === pageNo && anchor.line === lineNo
}

function locate(entry: InspectionEntry): void {
  if (entry.page_no == null || entry.line_no == null) return
  const pageNo = entry.page_no
  const lineNo = entry.line_no
  tab.value = 'text'
  anchor.page = pageNo
  anchor.line = lineNo
  void nextTick(() => {
    document.getElementById(lineDomId(pageNo, lineNo))?.scrollIntoView({
      block: 'center',
      behavior: 'smooth',
    })
  })
}

async function removeReport(report: InspectionReport): Promise<void> {
  if (!canEdit.value) return
  try {
    await ElMessageBox.confirm(
      `删除附件「${report.original_filename}」及其识别结果？原件会一并删除。`,
      '删除附件',
      { type: 'warning' },
    )
  } catch {
    return
  }
  deletingReport.value = true
  try {
    await deleteInspectionReport(report.id)
    reports.value = reports.value.filter((item) => item.id !== report.id)
    if (activeId.value === report.id) {
      activeId.value = null
      detail.value = null
      clearPreview()
      const next = reports.value[0]
      if (next) {
        activeId.value = next.id
        await loadDetail(next.id)
      }
    }
    ElMessage.success('附件已删除')
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    deletingReport.value = false
  }
}

async function relinkVehicle(): Promise<void> {
  if (!detail.value) return
  try {
    const updated = await relinkInspectionVehicle(detail.value.id, props.vehicleId)
    detail.value = updated
    editingId.value = null
    addOpen.value = false
    await refreshPreview(updated)
    const row = reports.value.find((report) => report.id === updated.id)
    if (row) {
      row.vehicle_mismatch = updated.vehicle_mismatch
      row.vehicle_id = updated.vehicle_id
    }
    ElMessage.success(updated.vehicle_mismatch ? '已重新核对：仍存在车辆信息不符' : '已按当前车辆重新核对')
  } catch (error) {
    ElMessage.error(extractError(error))
  }
}

async function confirmReport(): Promise<void> {
  const report = detail.value
  if (!report || confirmed.value || !canEdit.value) return
  if (!hasEntries.value) {
    ElMessage.warning('没有识别条目，不能确认；请先校正或手动添加')
    return
  }
  let acknowledged = false
  if (report.vehicle_mismatch) {
    try {
      await ElMessageBox.confirm(mismatchText(report), '车辆信息与档案不符', {
        type: 'warning',
        confirmButtonText: '已核对，继续确认',
        cancelButtonText: '返回核对',
      })
      acknowledged = true
    } catch {
      return
    }
  }
  let note = ''
  try {
    const result = await ElMessageBox.prompt(
      '确认后摘要将回填到工单检测事实。可填写备注（选填）。',
      '人工确认检测报告',
      { inputPlaceholder: '选填备注', confirmButtonText: '确认', cancelButtonText: '取消' },
    )
    note = result.value ?? ''
  } catch {
    return
  }
  confirming.value = true
  try {
    const result = await confirmInspectionReport(report.id, note, acknowledged)
    report.status = 'confirmed'
    report.summary = result.summary
    report.counts = result.counts
    const row = reports.value.find((item) => item.id === report.id)
    if (row) {
      row.status = 'confirmed'
      row.summary = result.summary
      row.counts = result.counts
    }
    emit('confirmed')
    ElMessage.success('已人工确认并回填工单')
  } catch (error) {
    ElMessage.error(extractError(error))
  } finally {
    confirming.value = false
  }
}

async function openCompare(): Promise<void> {
  compareOpen.value = true
  comparison.value = null
  compareError.value = ''
  comparing.value = true
  try {
    comparison.value = await compareInspectionReports(props.orderId)
  } catch (error) {
    compareError.value = extractError(error)
  } finally {
    comparing.value = false
  }
}

function cellOf(
  cells: Record<string, InspectionCompareCell>,
  reportId: number,
): InspectionCompareCell | undefined {
  return cells[String(reportId)]
}

function compareDtcText(cell: InspectionCompareCell | undefined): string {
  if (!cell) return '—'
  return cell.page_no != null ? `P${cell.page_no} · L${cell.line_no ?? '—'}` : '已识别'
}

function compareMeasureText(cell: InspectionCompareCell | undefined): string {
  if (!cell) return '—'
  return `${cell.value ?? ''} ${cell.unit ?? ''}`.trim() || '—'
}

function compareLocText(cell: InspectionCompareCell | undefined): string {
  if (!cell || cell.page_no == null) return ''
  return `P${cell.page_no} L${cell.line_no ?? '—'}`
}

onMounted(() => {
  void loadReports()
})

watch(
  () => props.orderId,
  () => {
    activeId.value = null
    detail.value = null
    clearPreview()
    void loadReports()
  },
)

onBeforeUnmount(() => {
  clearPreview()
})
</script>

<template>
  <div class="inspection-panel">
    <header class="ip-head">
      <div class="ip-head-title">
        <strong>检测附件</strong>
        <span class="hmi-sub">本机解析 · 仅本工单可见 · 不进入共享知识库</span>
      </div>
      <div class="ip-head-actions">
        <StatusChip :label="`${reports.length} 份附件`" tone="neutral" />
        <el-button v-if="canCompare" size="small" @click="openCompare()">比较附件</el-button>
        <el-button size="small" :loading="loading" @click="loadReports()">刷新</el-button>
      </div>
    </header>

    <div
      v-if="canEdit"
      class="ip-drop"
      :class="{ 'is-drag': dragActive }"
      @dragover.prevent="dragActive = true"
      @dragleave="dragActive = false"
      @drop.prevent="onDrop"
    >
      <input
        ref="fileInput"
        class="sr-only"
        type="file"
        :accept="ACCEPT"
        aria-label="选择检测附件"
        @change="onFileChange"
      />
      <span class="ip-drop-badge" aria-hidden="true">+</span>
      <div class="ip-drop-text">
        <strong>拖入或选择检测附件</strong>
        <span class="hmi-sub">
          文本 PDF / 标准 CSV / 截图（PNG/JPG/BMP/TIFF/WebP）；单文件 ≤ 10 MiB，截图使用本机 OCR，不上传外部服务
        </span>
      </div>
      <el-button type="primary" size="small" :loading="uploading" @click="openFilePicker()">
        {{ uploading ? (uploadingName || '解析中…') : '选择文件' }}
      </el-button>
      <p v-if="uploadError" class="ip-error" role="alert">{{ uploadError }}</p>
    </div>

    <p v-if="loading" class="hmi-sub" role="status">正在加载附件…</p>

    <div v-if="reports.length" class="ip-reports" role="group" aria-label="附件列表">
      <button
        v-for="report in reports"
        :key="report.id"
        type="button"
        class="ip-report"
        :class="{ 'is-active': report.id === activeId }"
        :aria-pressed="report.id === activeId"
        @click="selectReport(report.id)"
      >
        <span class="ip-report-badge" aria-hidden="true">{{ sourceMeta(report.source_type).badge }}</span>
        <span class="ip-report-main">
          <strong class="ip-report-name">{{ report.original_filename }}</strong>
          <span class="ip-report-meta hmi-sub">
            {{ sourceMeta(report.source_type).label }} · DTC {{ report.counts.dtc }} ·
            数据 {{ report.counts.measurement }} · {{ formatSize(report.size_bytes) }}
          </span>
          <span class="ip-report-badges">
            <StatusChip v-if="report.status === 'confirmed'" label="已确认" tone="ok" dot />
            <StatusChip
              v-else-if="report.parse_status !== 'ok'"
              :label="PARSE_LABEL[report.parse_status]"
              :tone="PARSE_TONE[report.parse_status]"
              dot
            />
            <StatusChip v-if="report.vehicle_mismatch" label="车辆不符" tone="warn" dot />
          </span>
        </span>
        <span class="ip-report-time hmi-mono">{{ fmtTime(report.created_at) }}</span>
      </button>
    </div>

    <EmptyState
      v-else-if="!loading"
      title="尚未导入检测附件"
      description="可导入文本 PDF、标准 CSV 或截图；附件只保存在本机工单目录，不进入知识库。"
      compact
    />

    <section v-if="detail" class="ip-detail" :aria-busy="detailLoading">
      <header class="ip-detail-head">
        <div class="ip-detail-title">
          <h4>{{ detail.original_filename }}</h4>
          <p class="hmi-sub">
            {{ sourceMeta(detail.source_type).label }} · {{ formatSize(detail.size_bytes) }} ·
            {{ fmtTime(detail.created_at) }}
            <template v-if="detail.vehicle_id != null"> · 车辆档案 #{{ detail.vehicle_id }}</template>
          </p>
        </div>
        <div class="ip-actions">
          <el-button size="small" @click="downloadOriginal(detail)">下载原件</el-button>
          <el-button v-if="canRelink" size="small" @click="relinkVehicle()">按当前车辆重新核对</el-button>
          <el-button v-if="canEdit" size="small" type="danger" plain :loading="deletingReport" @click="removeReport(detail)">
            删除
          </el-button>
          <el-button class="action-confirm"
            v-if="canEdit && !confirmed"
            size="small"
            type="success"
            :disabled="!canConfirm"
            :loading="confirming"
            @click="confirmReport()"
          >人工确认</el-button>
          <StatusChip v-else-if="confirmed" label="已人工确认" tone="ok" dot />
          <StatusChip v-else label="未人工确认" tone="neutral" dot />
        </div>
      </header>

      <el-alert
        v-if="detail.parse_status === 'failed'"
        type="error"
        :closable="false"
        show-icon
        title="自动解析失败"
        :description="detail.parse_message || '可下载原件人工回查，或手动添加识别结果。'"
      />
      <el-alert
        v-else-if="detail.parse_status === 'partial'"
        type="warning"
        :closable="false"
        show-icon
        title="部分识别"
        :description="detail.parse_message || '请核对识别结果，必要时手动校正。'"
      />

      <el-alert
        v-if="detail.vehicle_mismatch"
        type="warning"
        :closable="false"
        show-icon
        title="车辆信息不符"
        :description="`${mismatchText(detail)} 确认前请先核对车辆档案，或点击「人工确认」时显式选择继续。`"
      />

      <p v-if="detail.detected_vin || detail.detected_plate" class="ip-detected hmi-sub">
        识别车辆标识：
        <span v-if="detail.detected_vin" class="hmi-mono">VIN {{ detail.detected_vin }}</span>
        <span v-if="detail.detected_vin && detail.detected_plate"> · </span>
        <span v-if="detail.detected_plate" class="hmi-mono">车牌 {{ detail.detected_plate }}</span>
      </p>

      <el-alert
        v-if="confirmed"
        type="info"
        :closable="false"
        show-icon
        title="识别结果已锁定"
        description="附件已人工确认，不能再校正或增删识别条目；如需修改请删除附件后重新导入。"
      />
      <div v-if="confirmed && detail.summary" class="ip-summary">
        <span class="hmi-sub">确认摘要</span>
        <p>{{ detail.summary }}</p>
      </div>

      <figure v-if="previewUrl" class="ip-preview">
        <img :src="previewUrl" :alt="`附件 ${detail.original_filename} 的截图预览`" loading="lazy" />
        <figcaption class="hmi-sub">截图原件预览（本机 OCR，未上传到外部服务）</figcaption>
      </figure>

      <el-tabs v-model="tab" class="ip-tabs">
        <el-tab-pane label="识别结果" name="entries">
          <section class="ip-section">
            <div class="ip-section-head">
              <h5>故障码 <span class="hmi-sub">{{ dtcEntries.length }}</span></h5>
              <el-button v-if="canEdit && !confirmed" size="small" text type="primary" @click="toggleAdd('dtc')">
                手动添加
              </el-button>
            </div>
            <p v-if="!dtcEntries.length" class="hmi-sub ip-none">未识别到故障码。</p>
            <div v-else class="ip-table-wrap">
              <table class="ip-table">
                <thead>
                  <tr>
                    <th scope="col">故障码</th>
                    <th scope="col">名称 / 说明</th>
                    <th scope="col" class="ip-col-num">页码</th>
                    <th scope="col" class="ip-col-num">行</th>
                    <th scope="col">状态</th>
                    <th scope="col">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="entry in dtcEntries" :key="entry.id" :class="{ 'is-corrected': entry.corrected }">
                    <template v-if="editingId === entry.id">
                      <td><el-input v-model="draft.code" size="small" maxlength="32" aria-label="故障码" /></td>
                      <td><el-input v-model="draft.label" size="small" maxlength="128" aria-label="故障码说明" /></td>
                      <td colspan="2" class="hmi-sub">编辑中</td>
                      <td><StatusChip label="校正中" tone="info" /></td>
                      <td class="ip-row-actions">
                        <el-button size="small" text type="primary" :loading="savingEntry" @click="saveEdit(entry)">保存</el-button>
                        <el-button size="small" text @click="cancelEdit()">取消</el-button>
                      </td>
                    </template>
                    <template v-else>
                      <td><span class="hmi-mono">{{ entry.code }}</span></td>
                      <td>{{ entry.label || '—' }}</td>
                      <td class="ip-col-num">{{ entry.page_no ?? '—' }}</td>
                      <td class="ip-col-num">{{ entry.line_no ?? '—' }}</td>
                      <td>
                        <StatusChip v-if="entry.corrected" label="已校正" tone="info" />
                        <span v-else class="hmi-sub">原识别</span>
                      </td>
                      <td class="ip-row-actions">
                        <el-button v-if="entry.page_no != null" size="small" text @click="locate(entry)">定位</el-button>
                        <el-button v-if="canEdit && !confirmed" size="small" text type="primary" @click="startEdit(entry)">校正</el-button>
                        <el-button v-if="canEdit && !confirmed && entry.corrected" size="small" text @click="resetEdit(entry)">还原</el-button>
                        <el-button
                          v-if="canEdit && !confirmed"
                          size="small"
                          text
                          type="danger"
                          :loading="deletingEntryId === entry.id"
                          @click="removeEntry(entry)"
                        >删除</el-button>
                      </td>
                    </template>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section class="ip-section">
            <div class="ip-section-head">
              <h5>检测数据 <span class="hmi-sub">{{ measurementEntries.length }}</span></h5>
              <el-button v-if="canEdit && !confirmed" size="small" text type="primary" @click="toggleAdd('measurement')">
                手动添加
              </el-button>
            </div>
            <p v-if="!measurementEntries.length" class="hmi-sub ip-none">未识别到带单位检测数据。</p>
            <div v-else class="ip-table-wrap">
              <table class="ip-table">
                <thead>
                  <tr>
                    <th scope="col">项目</th>
                    <th scope="col">数值</th>
                    <th scope="col">单位</th>
                    <th scope="col" class="ip-col-num">页码</th>
                    <th scope="col" class="ip-col-num">行</th>
                    <th scope="col">状态</th>
                    <th scope="col">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="entry in measurementEntries"
                    :key="entry.id"
                    :class="{ 'is-corrected': entry.corrected }"
                  >
                    <template v-if="editingId === entry.id">
                      <td><el-input v-model="draft.label" size="small" maxlength="128" aria-label="检测项目" /></td>
                      <td><el-input v-model="draft.value" size="small" maxlength="64" aria-label="检测数值" /></td>
                      <td><el-input v-model="draft.unit" size="small" maxlength="32" aria-label="检测单位" /></td>
                      <td colspan="2" class="hmi-sub">编辑中</td>
                      <td><StatusChip label="校正中" tone="info" /></td>
                      <td class="ip-row-actions">
                        <el-button size="small" text type="primary" :loading="savingEntry" @click="saveEdit(entry)">保存</el-button>
                        <el-button size="small" text @click="cancelEdit()">取消</el-button>
                      </td>
                    </template>
                    <template v-else>
                      <td>{{ entry.label || '—' }}</td>
                      <td><span class="hmi-mono">{{ entry.value || '—' }}</span></td>
                      <td><span class="hmi-mono">{{ entry.unit || '—' }}</span></td>
                      <td class="ip-col-num">{{ entry.page_no ?? '—' }}</td>
                      <td class="ip-col-num">{{ entry.line_no ?? '—' }}</td>
                      <td>
                        <StatusChip v-if="entry.corrected" label="已校正" tone="info" />
                        <span v-else class="hmi-sub">原识别</span>
                      </td>
                      <td class="ip-row-actions">
                        <el-button v-if="entry.page_no != null" size="small" text @click="locate(entry)">定位</el-button>
                        <el-button v-if="canEdit && !confirmed" size="small" text type="primary" @click="startEdit(entry)">校正</el-button>
                        <el-button v-if="canEdit && !confirmed && entry.corrected" size="small" text @click="resetEdit(entry)">还原</el-button>
                        <el-button
                          v-if="canEdit && !confirmed"
                          size="small"
                          text
                          type="danger"
                          :loading="deletingEntryId === entry.id"
                          @click="removeEntry(entry)"
                        >删除</el-button>
                      </td>
                    </template>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <section v-if="noteEntries.length || (addDraft.kind === 'note' && addOpen)" class="ip-section">
            <div class="ip-section-head">
              <h5>备注 <span class="hmi-sub">{{ noteEntries.length }}</span></h5>
              <el-button v-if="canEdit && !confirmed" size="small" text type="primary" @click="toggleAdd('note')">
                手动添加
              </el-button>
            </div>
            <ul v-if="noteEntries.length" class="ip-notes">
              <li v-for="entry in noteEntries" :key="entry.id">
                <span>{{ entry.label || entry.value }}</span>
                <span class="hmi-sub">
                  <template v-if="entry.page_no != null">P{{ entry.page_no }} · L{{ entry.line_no ?? '—' }}</template>
                </span>
                <el-button v-if="canEdit && !confirmed" size="small" text type="danger" @click="removeEntry(entry)">删除</el-button>
              </li>
            </ul>
          </section>

          <section v-if="addOpen" class="ip-add">
            <div class="ip-section-head">
              <strong>手动添加{{ ADD_LABEL[addDraft.kind] }}</strong>
              <span class="hmi-sub">用于校正 OCR/PDF 漏识别，不改变原件</span>
            </div>
            <div class="ip-add-grid">
              <label v-if="addDraft.kind === 'dtc'" class="ip-field">
                <span>故障码</span>
                <el-input v-model="addDraft.code" size="small" maxlength="32" placeholder="如 P0A80" />
              </label>
              <label v-if="addDraft.kind === 'dtc'" class="ip-field">
                <span>名称 / 说明</span>
                <el-input v-model="addDraft.label" size="small" maxlength="128" />
              </label>
              <template v-if="addDraft.kind === 'measurement'">
                <label class="ip-field">
                  <span>检测项目</span>
                  <el-input v-model="addDraft.label" size="small" maxlength="128" placeholder="如 绝缘电阻" />
                </label>
                <label class="ip-field">
                  <span>数值</span>
                  <el-input v-model="addDraft.value" size="small" maxlength="64" placeholder="如 500" />
                </label>
                <label class="ip-field">
                  <span>单位</span>
                  <el-input v-model="addDraft.unit" size="small" maxlength="32" placeholder="如 V / MΩ / %" />
                </label>
              </template>
              <label v-if="addDraft.kind === 'note'" class="ip-field ip-field-wide">
                <span>备注内容</span>
                <el-input v-model="addDraft.label" size="small" maxlength="128" placeholder="如 左前轮异响明显" />
              </label>
            </div>
            <div class="ip-add-actions">
              <el-button size="small" type="primary" :loading="addSaving" @click="submitAdd()">添加</el-button>
              <el-button size="small" @click="addOpen = false">取消</el-button>
            </div>
          </section>
        </el-tab-pane>

        <el-tab-pane label="原件文本" name="text">
          <p class="hmi-sub">
            识别条目的页码 / 行号对应下方原文；点击「定位」会跳到对应行。原件可随时下载回查。
          </p>
          <div v-if="detail.pages && detail.pages.length" class="ip-pages">
            <section v-for="page in detail.pages" :key="page.page_no" class="ip-page">
              <h6>第 {{ page.page_no }} 页</h6>
              <ol class="ip-lines">
                <li
                  v-for="(line, index) in pageLines(page)"
                  :key="index"
                  :id="lineDomId(page.page_no, index + 1)"
                  :class="{ 'is-anchor': isAnchor(page.page_no, index + 1) }"
                >
                  <span class="ip-line-no hmi-mono">{{ index + 1 }}</span>
                  <span class="ip-line-text">{{ line || ' ' }}</span>
                </li>
              </ol>
            </section>
          </div>
          <p v-else class="hmi-sub">没有可回查的原文（解析失败或格式不含文本）。</p>
        </el-tab-pane>
      </el-tabs>
    </section>

    <el-dialog v-model="compareOpen" title="附件比较" width="min(96vw, 980px)">
      <p v-if="comparing" class="hmi-sub" role="status">正在比较…</p>
      <p v-else-if="compareError" class="ip-error" role="alert">{{ compareError }}</p>
      <template v-else-if="comparison">
        <p class="hmi-sub">并列展示同工单附件的故障码与检测数据；空白表示该附件未识别到。</p>
        <section class="ip-compare-block">
          <h5>故障码</h5>
          <div class="ip-table-wrap">
            <table class="ip-table ip-compare-table">
              <thead>
                <tr>
                  <th scope="col">故障码</th>
                  <th scope="col">说明</th>
                  <th v-for="report in comparison.reports" :key="report.id" scope="col">
                    {{ report.original_filename }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in comparison.dtc" :key="row.code">
                  <td><span class="hmi-mono">{{ row.code }}</span></td>
                  <td>{{ row.label || '—' }}</td>
                  <td v-for="report in comparison.reports" :key="report.id">
                    <template v-if="cellOf(row.cells, report.id)">
                      <span class="hmi-mono">{{ compareDtcText(cellOf(row.cells, report.id)) }}</span>
                      <StatusChip
                        v-if="cellOf(row.cells, report.id)?.corrected"
                        label="校正"
                        tone="info"
                      />
                    </template>
                    <span v-else class="hmi-sub">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!comparison.dtc.length" class="hmi-sub">没有故障码可比较。</p>
        </section>

        <section class="ip-compare-block">
          <h5>检测数据</h5>
          <div class="ip-table-wrap">
            <table class="ip-table ip-compare-table">
              <thead>
                <tr>
                  <th scope="col">项目</th>
                  <th v-for="report in comparison.reports" :key="report.id" scope="col">
                    {{ report.original_filename }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, index) in comparison.measurements" :key="`${row.label}-${index}`">
                  <td>{{ row.label }}</td>
                  <td v-for="report in comparison.reports" :key="report.id">
                    <template v-if="cellOf(row.cells, report.id)">
                      <span class="hmi-mono">{{ compareMeasureText(cellOf(row.cells, report.id)) }}</span>
                      <span v-if="compareLocText(cellOf(row.cells, report.id))" class="hmi-sub">
                        · {{ compareLocText(cellOf(row.cells, report.id)) }}
                      </span>
                      <StatusChip
                        v-if="cellOf(row.cells, report.id)?.corrected"
                        label="校正"
                        tone="info"
                      />
                    </template>
                    <span v-else class="hmi-sub">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!comparison.measurements.length" class="hmi-sub">没有检测数据可比较。</p>
        </section>

        <p v-if="!comparison.dtc.length && !comparison.measurements.length" class="hmi-sub">
          这些附件都没有可比较的识别结果。
        </p>
      </template>
      <template #footer>
        <el-button @click="compareOpen = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.inspection-panel {
  display: flex;
  flex-direction: column;
  gap: var(--hmi-gap-3);
  min-inline-size: 0;
}

.ip-head,
.ip-detail-head,
.ip-section-head,
.ip-add-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--hmi-gap-2);
  flex-wrap: wrap;
}

.ip-head-title,
.ip-detail-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-inline-size: 0;
}

.ip-head-title strong {
  font-size: var(--hmi-fs-4);
  font-weight: 650;
}

.ip-head-actions,
.ip-actions {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
  margin-inline-start: auto;
}

.ip-drop {
  display: flex;
  align-items: center;
  gap: var(--hmi-gap-3);
  flex-wrap: wrap;
  padding: 0.75rem 0.85rem;
  border: 1px dashed var(--hmi-line-strong);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface-2);
  transition: border-color var(--hmi-dur-1) var(--hmi-ease), background var(--hmi-dur-1) var(--hmi-ease);
}

.ip-drop.is-drag {
  border-color: var(--hmi-accent);
  background: var(--hmi-accent-soft);
}

.ip-drop-badge {
  display: grid;
  place-items: center;
  inline-size: 2.1rem;
  block-size: 2.1rem;
  border-radius: var(--hmi-radius-sm);
  border: 1px solid var(--hmi-line);
  background: var(--hmi-surface);
  color: var(--hmi-accent);
  font-size: var(--hmi-fs-6);
  font-weight: 600;
  line-height: 1;
  flex: none;
}

.ip-drop-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-inline-size: 0;
  flex: 1 1 260px;
}

.ip-error {
  flex-basis: 100%;
  margin: 0;
  color: var(--hmi-danger);
  font-size: var(--hmi-fs-2);
}

.ip-reports {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 270px), 1fr));
  gap: var(--hmi-gap-2);
}

.ip-report {
  display: flex;
  align-items: flex-start;
  gap: 0.55rem;
  padding: 0.55rem 0.6rem;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface);
  color: var(--hmi-text);
  text-align: start;
  cursor: pointer;
  min-inline-size: 0;
}

.ip-report:hover {
  border-color: var(--hmi-line-strong);
}

.ip-report.is-active {
  border-color: var(--hmi-accent-line);
  box-shadow: var(--hmi-shadow-accent);
}

.ip-report-badge {
  flex: none;
  padding: 0.1rem 0.35rem;
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-neutral-soft);
  color: var(--hmi-text-2);
  font-family: var(--hmi-font-mono);
  font-size: var(--hmi-fs-1);
  font-weight: 600;
}

.ip-report-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-inline-size: 0;
  flex: 1 1 auto;
}

.ip-report-name {
  font-size: var(--hmi-fs-3);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.ip-report-meta {
  font-size: var(--hmi-fs-1);
}

.ip-report-badges {
  display: flex;
  gap: 0.25rem;
  flex-wrap: wrap;
  margin-block-start: 1px;
}

.ip-report-time {
  flex: none;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
}

.ip-detail {
  display: flex;
  flex-direction: column;
  gap: var(--hmi-gap-2);
  padding: var(--hmi-gap-3);
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface);
}

.ip-detail-title h4 {
  font-size: var(--hmi-fs-5);
  font-weight: 650;
  overflow-wrap: anywhere;
}

.ip-detected {
  margin: 0;
}

.ip-summary {
  padding: 0.55rem 0.65rem;
  border-inline-start: 3px solid var(--hmi-ok);
  background: var(--hmi-ok-soft);
  border-radius: var(--hmi-radius-sm);
}

.ip-summary p {
  margin-block-start: 2px;
  font-size: var(--hmi-fs-2);
  line-height: 1.7;
}

.ip-preview {
  margin: 0;
  padding: 0.5rem;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface-2);
}

.ip-preview img {
  display: block;
  max-inline-size: 100%;
  border-radius: var(--hmi-radius-sm);
}

.ip-preview figcaption {
  margin-block-start: 0.35rem;
}

.ip-tabs {
  min-inline-size: 0;
}

.ip-section {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  margin-block-end: var(--hmi-gap-3);
}

.ip-section h5,
.ip-compare-block h5 {
  font-size: var(--hmi-fs-3);
  font-weight: 650;
}

.ip-section h5 .hmi-sub {
  font-weight: 400;
}

.ip-none {
  margin: 0;
}

.ip-table-wrap {
  overflow-x: auto;
  max-inline-size: 100%;
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius-sm);
}

.ip-table {
  inline-size: 100%;
  border-collapse: collapse;
  font-size: var(--hmi-fs-2);
}

.ip-table th {
  text-align: start;
  padding: 0.35rem 0.45rem;
  color: var(--hmi-text-3);
  font-weight: 550;
  font-size: var(--hmi-fs-1);
  white-space: nowrap;
  border-block-end: 1px solid var(--hmi-line);
}

.ip-table td {
  padding: 0.35rem 0.45rem;
  border-block-start: 1px solid var(--hmi-line-soft);
  vertical-align: top;
}

.ip-table tr.is-corrected td {
  background: var(--hmi-info-soft);
}

.ip-col-num {
  text-align: end;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.ip-row-actions {
  display: flex;
  gap: 0.15rem;
  flex-wrap: wrap;
  white-space: nowrap;
}

.ip-notes {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin: 0;
  padding: 0;
  list-style: none;
}

.ip-notes li {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  padding: 0.25rem 0.35rem;
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface-2);
  font-size: var(--hmi-fs-2);
}

.ip-notes li > span:first-child {
  flex: 1 1 auto;
  overflow-wrap: anywhere;
}

.ip-add {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.6rem 0.7rem;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface-2);
}

.ip-add-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 180px), 1fr));
  gap: 0.5rem;
}

.ip-field {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.ip-field-wide {
  grid-column: 1 / -1;
}

.ip-add-actions {
  justify-content: flex-start;
}

.ip-pages {
  display: flex;
  flex-direction: column;
  gap: var(--hmi-gap-3);
}

.ip-page h6 {
  margin: 0 0 0.25rem;
  color: var(--hmi-text-2);
  font-size: var(--hmi-fs-2);
  font-weight: 650;
}

.ip-lines {
  margin: 0;
  padding: 0;
  list-style: none;
  font-family: var(--hmi-font-mono);
  font-size: var(--hmi-fs-2);
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface-2);
}

.ip-lines li {
  display: flex;
  gap: 0.5rem;
  padding: 0.12rem 0.35rem;
  border-radius: var(--hmi-radius-sm);
}

.ip-lines li.is-anchor {
  background: var(--hmi-accent-soft);
  outline: 1px solid var(--hmi-accent-line);
}

.ip-line-no {
  flex: none;
  min-inline-size: 2rem;
  text-align: end;
  color: var(--hmi-text-3);
  user-select: none;
}

.ip-line-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.ip-compare-block {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  margin-block-start: var(--hmi-gap-3);
}

.ip-compare-table {
  min-inline-size: 560px;
}

@media (max-width: 1180px) {
  .ip-reports {
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 240px), 1fr));
  }
}

@media (max-width: 900px) {
  .ip-detail-head {
    align-items: flex-start;
    flex-direction: column;
  }

  .ip-actions {
    margin-inline-start: 0;
  }

  .ip-report-time {
    display: none;
  }
}

@media (max-width: 720px) {
  .ip-drop {
    align-items: flex-start;
  }

  .ip-drop-text {
    flex-basis: calc(100% - 3rem);
  }

  .ip-table {
    min-inline-size: 560px;
  }
}

@media (max-width: 560px) {
  .ip-head {
    align-items: flex-start;
    flex-direction: column;
  }

  .ip-head-actions {
    margin-inline-start: 0;
  }

  .ip-detail {
    padding: var(--hmi-gap-2);
  }

  .ip-reports {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 440px) {
  .ip-table {
    min-inline-size: 500px;
    font-size: var(--hmi-fs-1);
  }

  .ip-row-actions {
    gap: 0;
  }

  .ip-actions .el-button {
    margin-inline-start: 0;
  }
}
</style>
