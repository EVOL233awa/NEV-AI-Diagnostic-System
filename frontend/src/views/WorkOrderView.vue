<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Printer, Refresh } from '@element-plus/icons-vue'
import { fmtIso, localIso } from '../api/client'
import {
  HYPOTHESIS_STATE_META,
  TRANSFER_STATUS_META,
  applyTransfer,
  approveTransfer,
  arriveWorkOrder,
  assignWorkOrder,
  cancelWorkOrder,
  canMarkNoShow,
  canQuickComplete,
  canRescheduleTime,
  canStaffOperate,
  completeWorkOrder,
  confirmWorkOrder,
  correctWorkOrder,
  factText,
  fetchTechnicians,
  fetchWorkOrder,
  fetchWorkOrderMeta,
  followUpWorkOrder,
  hasPendingTransfer,
  inspectWorkOrder,
  isAdminRole,
  listSimilarCases,
  nextStatuses,
  noShowWorkOrder,
  normalizeAiDiag,
  rankSimilarCases,
  rejectTransfer,
  repairCompleteWorkOrder,
  reviewWorkOrder,
  reworkWorkOrder,
  scheduleEndTime,
  scheduleWorkOrder,
  setHypothesis,
  sourceLabel,
  submitWorkOrderCase,
  vehicleSummaryLine,
  withdrawTransfer,
  workOrderErrorMessage,
  type HypothesisState,
  type SimilarCase,
  type Technician,
  type WorkOrderDetail,
  type WorkOrderMeta,
  type WorkOrderStatus,
  type WorkOrderTransfer,
} from '../api/workOrders'
import { auth } from '../stores/auth'
import InspectionPanel from '../components/InspectionPanel.vue'
import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/layout/PageHeader.vue'
import SeverityBadge from '../components/SeverityBadge.vue'
import StatusChip from '../components/StatusChip.vue'
import WorkOrderStatusBadge from '../components/WorkOrderStatus.vue'
import WorkOrderTimeline from '../components/WorkOrderTimeline.vue'
import type { ChipTone } from '../components/ui-types'

const route = useRoute()
const router = useRouter()

const detail = ref<WorkOrderDetail | null>(null)
const meta = ref<WorkOrderMeta | null>(null)
const technicians = ref<Technician[]>([])
const similar = ref<SimilarCase[]>([])
const similarLoading = ref(false)

const loading = ref(true)
const error = ref('')
const activeTab = ref<'overview' | 'hypotheses' | 'inspection' | 'timeline' | 'transfer' | 'case'>('overview')

/** 管理员：仅查看、调度、复核、审批转交；可挑选同店可用店员。 */
const isAdmin = computed(() => isAdminRole(auth.user?.role))
/** 店员可操作的生命周期动作（检测/维修/交车）仅限分配给本人的工单。 */
const canOperate = computed(() =>
  canStaffOperate(auth.user?.role ?? null, auth.user?.id ?? null, detail.value?.assigned_tech_id ?? null),
)
const transferPending = computed(() => hasPendingTransfer(detail.value?.transfers))
const actualStart = computed(() => !detail.value?.appointment_time && !!detail.value?.arrived_at)
const scheduleStart = computed(() => detail.value?.appointment_time ?? detail.value?.arrived_at ?? null)
const arrangementEnd = computed(() => scheduleEndTime(scheduleStart.value, detail.value?.duration_minutes))
const canEditScheduleTime = computed(() => canRescheduleTime(detail.value?.appointment_id, !!detail.value?.arrived_at))
const ACTIVE_STATUSES: WorkOrderStatus[] = [
  'pending',
  'arrived',
  'awaiting_confirm',
  'repairing',
  'awaiting_delivery',
]
const isActiveOrder = computed(() => !!detail.value && ACTIVE_STATUSES.includes(detail.value.status))
const canApplyTransfer = computed(() => canOperate.value && isActiveOrder.value && !transferPending.value)

const card = computed(() => normalizeAiDiag(detail.value?.ai_diag ?? null))
const vehicleLine = computed(() => {
  const d = detail.value
  if (!d) return '未关联车辆'
  return (
    vehicleSummaryLine({
      brand: d.vehicle_brand,
      model_name: d.vehicle_model,
      model_year: d.vehicle_year,
      plate_no: d.vehicle_plate,
    }) || '未登记车辆信息'
  )
})

function idFromRoute(): number {
  const id = Number(route.params.id)
  return Number.isInteger(id) && id > 0 ? id : 0
}

async function load(): Promise<void> {
  const id = idFromRoute()
  if (!id) {
    error.value = '无效的工单编号'
    loading.value = false
    return
  }
  loading.value = true
  try {
    detail.value = await fetchWorkOrder(id)
    error.value = ''
    void loadSimilar(id)
    if (isAdmin.value) {
      syncResourceForms()
      void loadTechs()
    }
  } catch (e) {
    error.value = workOrderErrorMessage(e, '加载工单失败')
  } finally {
    loading.value = false
  }
}

async function loadMeta(): Promise<void> {
  try {
    meta.value = await fetchWorkOrderMeta()
  } catch {
    meta.value = null
  }
}

/** `/techs` 仅管理员可用：按工单返回同店店员及 available 标记。 */
async function loadTechs(): Promise<void> {
  if (!isAdmin.value) {
    technicians.value = []
    return
  }
  const id = idFromRoute()
  try {
    technicians.value = await fetchTechnicians(id || undefined)
  } catch {
    technicians.value = []
  }
}

async function loadSimilar(id: number): Promise<void> {
  similarLoading.value = true
  try {
    similar.value = rankSimilarCases(await listSimilarCases(id))
  } catch {
    similar.value = []
  } finally {
    similarLoading.value = false
  }
}

const transitions = computed(() => {
  const from = detail.value?.status
  if (!from || !canOperate.value) return []
  const now = Date.now()
  return nextStatuses(from, meta.value)
    .filter((to) => to !== 'completed' || from === 'awaiting_delivery')
    // 未到预约时间不开放「未到店」
    .filter((to) => to !== 'no_show' || canMarkNoShow(detail.value?.appointment_time, now))
    .map((to) => {
      const back = to === 'arrived' && from === 'awaiting_confirm'
      const type = to === 'cancelled' ? 'danger' : to === 'no_show' || back ? 'default' : 'primary'
      return { to, type, label: back ? '退回检测' : actions[to] } as const
    })
})

/** 后端 correct 仅允许维修中 / 待交车 / 已完成；且仅负责该单的店员可纠正。 */
const canCorrect = computed(() => {
  const status = detail.value?.status
  return canOperate.value && (status === 'repairing' || status === 'awaiting_delivery' || status === 'completed')
})

/** 后端 inspect 仅允许已到店 / 待客户确认；且仅负责该单的店员可检测。 */
const canInspect = computed(() => {
  const status = detail.value?.status
  return canOperate.value && (status === 'arrived' || status === 'awaiting_confirm')
})

const actions: Record<WorkOrderStatus, string> = {
  pending: '待接车', arrived: '登记到店', awaiting_confirm: '提交检测', repairing: '客户同意维修',
  awaiting_delivery: '维修完成', completed: '交车完工', no_show: '标记未到店', cancelled: '取消工单',
}

async function apply(fn: () => Promise<void>, successMsg?: string): Promise<void> {
  try {
    await fn()
    if (successMsg) ElMessage.success(successMsg)
    await load()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '操作失败'))
  }
}

/* ── 状态流转 ── */
async function runTransition(to: WorkOrderStatus): Promise<void> {
  const d = detail.value
  if (!d) return
  const from = d.status
  if (to === 'arrived') {
    if (from === 'awaiting_confirm') {
      await apply(() => confirmWorkOrder(d.id, { confirmed: false, note: '客户未确认' }), '客户未确认，已退回')
      return
    }
    await apply(() => arriveWorkOrder(d.id), '已标记到店')
    return
  }
  if (to === 'awaiting_confirm') {
    openInspect()
    return
  }
  if (to === 'repairing') {
    if (from === 'completed') {
      openRework()
      return
    }
    await apply(() => confirmWorkOrder(d.id, { confirmed: true }), '客户已确认，进入维修')
    return
  }
  if (to === 'awaiting_delivery') {
    openRepair('repair-complete')
    return
  }
  if (to === 'completed') {
    openRepair('complete')
    return
  }
  if (to === 'no_show') {
    await withReason('no_show', (reason) => noShowWorkOrder(d.id, reason))
    return
  }
  if (to === 'cancelled') {
    await withReason('cancelled', (reason) => cancelWorkOrder(d.id, reason))
    return
  }
  ElMessage.info('该状态暂不支持在此操作')
}

async function withReason(action: 'cancelled' | 'no_show', run: (reason: string) => Promise<void>): Promise<void> {
  let reason = ''
  try {
    const message = action === 'no_show' ? '请确认客户未按预约时间到店。' : '请确认不再处理此工单。'
    const effect = detail.value?.appointment_id ? '工单将结束，未完成的关联预约也将取消。' : '工单将结束。'
    const { value } = await ElMessageBox.prompt(message + effect, actions[action], {
      inputPlaceholder: action === 'no_show' ? '未到店说明（选填）' : '取消原因（选填）',
      inputValidator: (input: string) => (input?.length ?? 0) <= 500 || '最多填写 500 个字符',
      confirmButtonText: action === 'no_show' ? '确认未到店' : '确认取消工单',
      cancelButtonText: '返回',
    })
    reason = value?.trim() ?? ''
  } catch {
    return
  }
  await apply(() => run(reason), action === 'no_show' ? '已标记未到店' : '工单已取消')
}

/* ── 检测（inspect）── */
const inspectDialog = ref(false)
const inspectForm = reactive<{ facts: string; note: string }>({ facts: '', note: '' })

function openInspect(): void {
  inspectForm.facts = ''
  inspectForm.note = ''
  inspectDialog.value = true
}

async function submitInspect(): Promise<void> {
  const d = detail.value
  if (!d) return
  const facts = inspectForm.facts
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  inspectDialog.value = false
  await apply(() => inspectWorkOrder(d.id, { facts, note: inspectForm.note.trim() }), '检测已提交，待客户确认')
}

/* ── 维修完成 / 完工 ── */
const repairDialog = ref(false)
const repairMode = ref<'repair-complete' | 'complete'>('complete')
const repairForm = reactive<{ result: string; note: string; simplified: boolean }>({
  result: '',
  note: '',
  simplified: false,
})

function openRepair(mode: 'repair-complete' | 'complete', simplified = false): void {
  repairMode.value = mode
  repairForm.result = detail.value?.repair_result || ''
  repairForm.note = ''
  repairForm.simplified = simplified
  repairDialog.value = true
}

async function submitRepair(): Promise<void> {
  const d = detail.value
  if (!d) return
  if (!repairForm.result.trim()) {
    ElMessage.warning('请填写维修结果')
    return
  }
  const mode = repairMode.value
  const payload = { repair_result: repairForm.result.trim(), note: repairForm.note.trim() }
  repairDialog.value = false
  if (mode === 'repair-complete') {
    await apply(() => repairCompleteWorkOrder(d.id, payload), '维修完成，待交车')
  } else {
    await apply(
      () => completeWorkOrder(d.id, { ...payload, simplified: repairForm.simplified }),
      repairForm.simplified ? '已快速完工' : '已完成',
    )
  }
}

/* ── 返修重开 ── */
const reworkDialog = ref(false)
const reworkForm = reactive<{ note: string; time: Date | null }>({
  note: '',
  time: null,
})

function openRework(): void {
  reworkForm.note = ''
  reworkForm.time = null
  reworkDialog.value = true
}

async function submitRework(): Promise<void> {
  const d = detail.value
  if (!d) return
  reworkDialog.value = false
  try {
    const created = await reworkWorkOrder(d.id, {
      note: reworkForm.note.trim(),
      appointment_time: reworkForm.time ? localIso(reworkForm.time) : undefined,
    })
    ElMessage.success(`已创建返修单 ${created.order_no}`)
    void router.push(`/staff/work-orders/${created.id}`)
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '返修失败'))
  }
}

/* ── 纠正 AI ── */
const correctDialog = ref(false)
const correctForm = reactive<{ text: string; note: string }>({ text: '', note: '' })

function openCorrect(): void {
  correctForm.text = detail.value?.corrected_result || card.value?.summary || ''
  correctForm.note = ''
  correctDialog.value = true
}

async function submitCorrect(): Promise<void> {
  const d = detail.value
  if (!d) return
  if (!correctForm.text.trim()) {
    ElMessage.warning('请填写纠正后的结论')
    return
  }
  correctDialog.value = false
  await apply(
    () => correctWorkOrder(d.id, { corrected_result: correctForm.text.trim(), note: correctForm.note.trim() }),
    '已纠正 AI 结论',
  )
}

/* ── 假设确认 / 排除 / 重开 ── */
async function resolveHyp(title: string, state: HypothesisState): Promise<void> {
  const d = detail.value
  if (!d) return
  let note = ''
  if (state === 'excluded') {
    try {
      const { value } = await ElMessageBox.prompt('可选：填写排除依据', '排除假设', { inputPlaceholder: '选填' })
      note = value ?? ''
    } catch {
      return
    }
  }
  await apply(() => setHypothesis(d.id, { title, state, note }), '假设状态已更新')
}

/* ── 检测事实追加 ── */
const factInput = ref('')
const factAdding = ref(false)

async function addFact(): Promise<void> {
  const d = detail.value
  if (!d) return
  if (d.status !== 'arrived' && d.status !== 'awaiting_confirm') {
    ElMessage.warning('仅「已到店 / 待客户确认」状态可提交检测事实')
    return
  }
  const value = factInput.value.trim()
  if (!value) {
    ElMessage.warning('请输入检测事实')
    return
  }
  factAdding.value = true
  try {
    await inspectWorkOrder(d.id, { facts: [value] })
    factInput.value = ''
    await load()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '追加检测事实失败'))
  } finally {
    factAdding.value = false
  }
}

const caseSubmitting = ref(false)

async function doReview(approved: boolean): Promise<void> {
  const d = detail.value
  if (!d) return
  let note = ''
  try {
    const { value } = await ElMessageBox.prompt(approved ? '复核意见（选填）' : '驳回原因', approved ? '复核通过' : '复核驳回', {
      inputPlaceholder: '选填',
    })
    note = value ?? ''
  } catch {
    return
  }
  await apply(() => reviewWorkOrder(d.id, { approved, note }), approved ? '已复核通过' : '已驳回')
}

async function submitCase(): Promise<void> {
  const d = detail.value
  if (!d) return
  caseSubmitting.value = true
  try {
    const res = await submitWorkOrderCase(d.id, d.repair_result)
    ElMessage.success(res.status === 'approved' ? '案例已入库' : '案例已提交，待管理员批准')
    await load()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '提交案例失败'))
  } finally {
    caseSubmitting.value = false
  }
}

/* ── 回访 ── */
const followDialog = ref(false)
const followForm = reactive<{ result: string; note: string }>({ result: '', note: '' })

function openFollow(): void {
  followForm.result = detail.value?.follow_up_result || ''
  followForm.note = detail.value?.follow_up_note || ''
  followDialog.value = true
}

async function submitFollow(): Promise<void> {
  const d = detail.value
  if (!d) return
  if (!followForm.result.trim()) {
    ElMessage.warning('请填写回访结果')
    return
  }
  followDialog.value = false
  await apply(() => followUpWorkOrder(d.id, { result: followForm.result.trim(), note: followForm.note.trim() }), '已记录回访')
}

/* ── 调度与转派（管理员）── */
const assignTechId = ref<number | null>(null)
const assignReason = ref('')
const assignSubmitting = ref(false)
const scheduleForm = reactive<{ time: Date | null; duration: number; bay: string | null }>({
  time: null,
  duration: 60,
  bay: null,
})
const scheduleSubmitting = ref(false)

function syncResourceForms(): void {
  const d = detail.value
  if (!d) return
  assignTechId.value = null
  assignReason.value = ''
  scheduleForm.time = scheduleStart.value ? new Date(scheduleStart.value) : null
  scheduleForm.duration = d.duration_minutes || 60
  scheduleForm.bay = d.bay_no
}

async function saveAssign(): Promise<void> {
  const d = detail.value
  if (!d) return
  if (assignTechId.value == null) {
    ElMessage.warning('请选择同店可用店员')
    return
  }
  const reason = assignReason.value.trim()
  if (!reason) {
    ElMessage.warning('请填写派工 / 转派原因')
    return
  }
  assignSubmitting.value = true
  try {
    await assignWorkOrder(d.id, assignTechId.value, reason)
    ElMessage.success(d.needs_assignment ? '已派工' : '已转派')
    assignReason.value = ''
    await load()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '派工失败'))
  } finally {
    assignSubmitting.value = false
  }
}

async function saveSchedule(): Promise<void> {
  const d = detail.value
  if (!d) return
  const appointmentTime = canEditScheduleTime.value
    ? scheduleForm.time
      ? localIso(scheduleForm.time)
      : null
    : scheduleStart.value
  if (!appointmentTime) {
    ElMessage.warning('请选择预约时间')
    return
  }
  scheduleSubmitting.value = true
  try {
    await scheduleWorkOrder(d.id, {
      appointment_time: appointmentTime,
      duration_minutes: scheduleForm.duration || 60,
      bay_no: scheduleForm.bay || null,
    })
    ElMessage.success('已更新排期')
    await load()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '更新排期失败'))
  } finally {
    scheduleSubmitting.value = false
  }
}

/* ── 转交（店员申请/撤回；管理员批准/驳回）── */
const transferDialog = ref(false)
const transferForm = reactive<{ reason: string; note: string }>({ reason: '', note: '' })
const transferSubmitting = ref(false)
const transferActionId = ref<number | null>(null)

function openTransfer(): void {
  transferForm.reason = ''
  transferForm.note = ''
  transferDialog.value = true
}

async function submitTransfer(): Promise<void> {
  const d = detail.value
  if (!d) return
  const reason = transferForm.reason.trim()
  if (!reason) {
    ElMessage.warning('请填写转交原因')
    return
  }
  transferSubmitting.value = true
  try {
    detail.value = await applyTransfer(d.id, { reason, note: transferForm.note.trim() || undefined })
    transferDialog.value = false
    ElMessage.success('转交申请已提交，待管理员审批')
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '提交转交申请失败'))
  } finally {
    transferSubmitting.value = false
  }
}

async function withdrawPending(t: WorkOrderTransfer): Promise<void> {
  const d = detail.value
  if (!d) return
  try {
    await ElMessageBox.confirm('撤回转交申请后，将恢复为本人处理。', '撤回申请', { type: 'warning' })
  } catch {
    return
  }
  transferActionId.value = t.id
  try {
    detail.value = await withdrawTransfer(d.id, t.id)
    ElMessage.success('已撤回转交申请')
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '撤回失败'))
  } finally {
    transferActionId.value = null
  }
}

const approveDialog = ref(false)
const approveTarget = ref<WorkOrderTransfer | null>(null)
const approveTechId = ref<number | null>(null)
const approveNote = ref('')
const approving = ref(false)

function openApprove(t: WorkOrderTransfer): void {
  approveTarget.value = t
  approveTechId.value = null
  approveNote.value = ''
  approveDialog.value = true
}

async function submitApprove(): Promise<void> {
  const d = detail.value
  const target = approveTarget.value
  if (!d || !target) return
  if (approveTechId.value == null) {
    ElMessage.warning('请选择接手店员')
    return
  }
  approving.value = true
  try {
    detail.value = await approveTransfer(d.id, target.id, {
      tech_id: approveTechId.value,
      note: approveNote.value.trim() || undefined,
    })
    approveDialog.value = false
    assignTechId.value = null
    assignReason.value = ''
    void loadTechs()
    ElMessage.success('已批准转交')
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '批准失败'))
  } finally {
    approving.value = false
  }
}

async function rejectPending(t: WorkOrderTransfer): Promise<void> {
  const d = detail.value
  if (!d) return
  let note = ''
  try {
    const { value } = await ElMessageBox.prompt('请填写驳回原因', '驳回转交', {
      inputPlaceholder: '驳回原因（必填）',
      inputValidator: (input: string) => (input?.trim()?.length ?? 0) > 0 || '请填写驳回原因',
      confirmButtonText: '确认驳回',
      cancelButtonText: '返回',
    })
    note = value?.trim() ?? ''
  } catch {
    return
  }
  transferActionId.value = t.id
  try {
    detail.value = await rejectTransfer(d.id, t.id, { note })
    ElMessage.success('已驳回转交申请')
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '驳回失败'))
  } finally {
    transferActionId.value = null
  }
}

/* ── 打印 ── */
function openReport(): void {
  const d = detail.value
  if (!d) return
  void router.push({ path: `/report/appointment/${d.id}`, query: { type: 'work_order' } })
}

const CASE_STATUS_META: Record<string, { label: string; tone: ChipTone }> = {
  pending: { label: '待管理员批准', tone: 'warn' },
  approved: { label: '已入库知识库', tone: 'ok' },
  rejected: { label: '已驳回', tone: 'danger' },
}

onMounted(async () => {
  await loadMeta()
  await load()
})
</script>

<template>
  <div class="page wo-page">
    <PageHeader
      :title="detail ? `工单 ${detail.order_no}` : '工单详情'"
      :subtitle="detail ? `${sourceLabel(detail.source)} · ${detail.customer_name || '客户'}` : '检测到交车的全流程工作台'"
      back
    >
      <template #actions>
        <WorkOrderStatusBadge v-if="detail" :status="detail.status" />
        <el-button :icon="Refresh" @click="load">刷新</el-button>
        <el-button v-if="detail" type="primary" :icon="Printer" @click="openReport">打印报告</el-button>
      </template>
    </PageHeader>

    <div v-if="error" class="error" role="alert">{{ error }}</div>

    <div v-else v-loading="loading" class="body">
      <template v-if="detail">
        <section class="status-bar hmi-card">
          <div class="status-summary">
            <div class="kv"><span>工位</span><strong>{{ detail.bay_no || (detail.status === 'pending' ? '到店时分配' : '—') }}</strong></div>
            <div class="kv"><span>技师</span><strong>{{ detail.assigned_tech_name || '未分派' }}</strong></div>
            <div class="kv"><span>{{ actualStart ? '到店' : '预约' }}</span><strong class="hmi-mono">{{ fmtIso(scheduleStart) }}</strong></div>
            <div class="kv"><span>创建</span><strong class="hmi-mono">{{ fmtIso(detail.created_at) }}</strong></div>
          </div>
          <div class="status-actions">
            <template v-if="canOperate">
              <el-button v-for="{ to, type, label } in transitions" :key="to"
                :class="{ 'action-confirm': type === 'primary' }" :type="type"
                :plain="to === 'cancelled'" @click="runTransition(to)">
                {{ label }}
              </el-button>
              <el-button v-if="canQuickComplete(detail.status) && detail.status !== 'awaiting_delivery'" @click="openRepair('complete', true)">快速完工</el-button>
              <el-button v-if="detail.status === 'completed'" size="small" plain @click="openFollow">回访</el-button>
              <el-button v-if="detail.status === 'completed'" size="small" plain @click="openRework">返修</el-button>
            </template>
            <el-button v-if="canApplyTransfer" type="primary" plain @click="openTransfer">申请转交</el-button>
            <el-button v-if="isAdmin && transferPending" type="primary" @click="activeTab = 'transfer'">审批转交</el-button>
            <StatusChip v-if="transferPending" label="转交待审批" tone="warn" dot />
            <StatusChip v-if="isAdmin && detail.needs_assignment" label="待派工" tone="info" dot />
            <span v-if="isAdmin" class="muted">管理员：负责调度、复核与审批转交</span>
            <span v-else-if="!canOperate" class="muted">该工单由其他店员负责，仅可查看</span>
          </div>
        </section>

        <el-tabs v-model="activeTab" class="wo-tabs">
          <el-tab-pane label="概览" name="overview">
            <div class="overview-grid">
              <section class="hmi-card block">
                <h3>客户与联系方式</h3>
                <div class="kv"><span>客户</span><strong>{{ detail.customer_name || '—' }}<template v-if="detail.customer_id"> · 已登记</template></strong></div>
                <div class="kv"><span>电话</span><strong class="hmi-mono">{{ detail.customer_phone || '—' }}</strong></div>
                <div class="kv">
                  <span>联系授权</span>
                  <StatusChip :label="detail.contact_authorized ? '已授权' : '未授权'" :tone="detail.contact_authorized ? 'ok' : 'warn'" dot />
                </div>
                <p v-if="detail.contact_note" class="muted">{{ detail.contact_note }}</p>
                <p v-if="detail.cancel_reason" class="muted">取消原因：{{ detail.cancel_reason }}</p>
              </section>

              <section class="hmi-card block">
                <h3>车辆</h3>
                <p class="vehicle-line">{{ vehicleLine }}</p>
                <div class="kv"><span>车牌</span><strong class="hmi-mono">{{ detail.vehicle_plate || '—' }}</strong></div>
                <div class="kv"><span>里程</span><strong>{{ detail.vehicle?.mileage != null ? `${detail.vehicle.mileage.toLocaleString()} km` : '—' }}</strong></div>
                <div v-if="detail.vehicle?.vin" class="kv"><span>VIN</span><strong class="hmi-mono">{{ detail.vehicle.vin }}</strong></div>
                <template v-if="detail.repairs?.length">
                  <h3 class="sub-title">同车已复核维修</h3>
                  <p v-for="repair in detail.repairs" :key="repair.id" class="pre">{{ fmtIso(repair.completed_at) }} · {{ repair.result }}</p>
                </template>
              </section>
            </div>

            <section class="hmi-card block">
              <div class="block-head">
                <h3>AI 诊断摘要</h3>
                <div class="block-head-actions">
                  <StatusChip v-if="detail.corrected_result" label="已人工纠正" tone="info" dot />
                  <el-button v-if="canCorrect" size="small" @click="openCorrect">纠正 AI</el-button>
                </div>
              </div>
              <p v-if="detail.corrected_result" class="summary corrected">{{ detail.corrected_result }}</p>
              <template v-else-if="card">
                <div class="summary-line">
                  <SeverityBadge :severity="card.severity" />
                  <span>{{ card.summary || '（无诊断结论）' }}</span>
                </div>
                <ul v-if="card.hypotheses.length"><li v-for="h in card.hypotheses" :key="h">{{ h }}</li></ul>
                <ol v-if="card.steps.length"><li v-for="s in card.steps" :key="s">{{ s }}</li></ol>
                <p v-if="card.pending_checks.length" class="muted">待确认：{{ card.pending_checks.join('；') }}</p>
                <p v-if="card.note" class="muted">车主说明：{{ card.note }}</p>
              </template>
              <p v-else class="muted">该工单没有关联的 AI 诊断结论，可手动记录检测事实。</p>
              <p v-if="detail.diagnostic_sources?.length" class="muted">知识库依据：{{ detail.diagnostic_sources.join('；') }}</p>
              <p v-else-if="card" class="muted">没有已关联的知识库依据，请人工核对。</p>
            </section>

            <section class="hmi-card block">
              <h3>故障 / 服务描述</h3>
              <p v-if="detail.appointment_note" class="pre">车主说明：{{ detail.appointment_note }}</p>
              <p v-if="detail.note || !detail.appointment_note" class="pre">{{ detail.note || '—' }}</p>
              <template v-if="detail.repair_result">
                <h3 class="sub-title">维修结果</h3>
                <p class="pre">{{ detail.repair_result }}</p>
              </template>
            </section>

            <section class="hmi-card block">
              <div class="block-head">
                <h3>维修安排</h3>
                <span v-if="isAdmin && isActiveOrder" class="muted">可调整工位和预计用时</span>
              </div>
              <div class="arrange-grid">
                <div class="kv"><span>技师</span><strong>{{ detail.assigned_tech_name || '未分派' }}</strong></div>
                <div class="kv"><span>工位</span><strong>{{ detail.bay_no || (detail.status === 'pending' ? '到店时分配' : '—') }}</strong></div>
                <div class="kv"><span>{{ actualStart ? '到店时间' : '预约时间' }}</span><strong class="hmi-mono">{{ fmtIso(scheduleStart) }}</strong></div>
                <div class="kv"><span>用时</span><strong>{{ detail.duration_minutes ? `${detail.duration_minutes} 分钟` : '—' }}</strong></div>
                <div class="kv"><span>结束时间</span><strong class="hmi-mono">{{ arrangementEnd ? fmtIso(arrangementEnd) : '—' }}</strong></div>
              </div>
              <template v-if="isAdmin && isActiveOrder">
                <div class="resource-row">
                  <el-date-picker v-model="scheduleForm.time" type="datetime" format="YYYY-MM-DD HH:mm" placeholder="预约时间" class="grow" :disabled="!canEditScheduleTime" />
                  <el-input v-model.number="scheduleForm.duration" type="number" min="15" max="480" class="dur" aria-label="预计用时（分钟）" placeholder="分钟" />
                  <el-select v-model="scheduleForm.bay" clearable aria-label="工位" placeholder="自动分配" class="bay">
                    <el-option v-for="b in meta?.bays ?? ['1', '2', '3']" :key="b" :label="`工位 ${b}`" :value="b" />
                  </el-select>
                  <el-button type="primary" :loading="scheduleSubmitting" @click="saveSchedule">保存排期</el-button>
                </div>
                <p v-if="!canEditScheduleTime" class="muted">{{ detail?.arrived_at ? '已登记到店，只能调整工位和预计用时。' : '该工单关联车主预约，不可修改预约时间。' }}</p>
              </template>
              <p v-else-if="canOperate && isActiveOrder" class="muted">如需调整排期，请联系管理员。</p>
            </section>
          </el-tab-pane>

          <el-tab-pane label="假设" name="hypotheses">
            <section class="hmi-card block">
              <h3>故障假设确认</h3>
              <p class="muted">对每条假设执行确认、排除或重开；否定结论不会作为正确知识。</p>
              <EmptyState v-if="!detail.hypotheses.length" title="暂无假设" compact />
              <ul v-else class="hyp-list">
                <li v-for="(h, i) in detail.hypotheses" :key="h.id ?? i" class="hyp">
                  <div class="hyp-head">
                    <span class="hyp-title">{{ h.title }}</span>
                    <StatusChip :label="HYPOTHESIS_STATE_META[h.state]?.label ?? h.state" :tone="HYPOTHESIS_STATE_META[h.state]?.tone ?? 'neutral'" dot />
                  </div>
                  <p v-if="h.note" class="muted">{{ h.note }}</p>
                  <div v-if="canOperate && !['cancelled', 'no_show'].includes(detail.status)" class="hyp-actions">
                    <el-button v-if="h.state !== 'confirmed'" size="small" type="success" plain @click="resolveHyp(h.title, 'confirmed')">确认</el-button>
                    <el-button v-if="h.state !== 'excluded'" size="small" type="danger" plain @click="resolveHyp(h.title, 'excluded')">排除</el-button>
                    <el-button v-if="h.state === 'excluded' || h.state === 'confirmed'" size="small" @click="resolveHyp(h.title, 'reopened')">重开</el-button>
                  </div>
                </li>
              </ul>
            </section>
          </el-tab-pane>

          <el-tab-pane label="检测" name="inspection">
            <section class="hmi-card block">
              <h3>检测报告</h3>
              <p class="muted">录入或确认检测报告，确认后摘要回填至检测事实。</p>
              <InspectionPanel :order-id="detail.id" :vehicle-id="detail.vehicle_id" :can-inspect="canInspect" :readonly="!canOperate" @confirmed="load" />
            </section>

            <section class="hmi-card block">
              <h3>检测事实</h3>
              <EmptyState v-if="!detail.inspection_facts.length && !loading" title="暂无检测事实" compact />
              <ul v-else class="fact-list">
                <li v-for="(f, i) in detail.inspection_facts" :key="i" class="fact">{{ factText(f) }}</li>
              </ul>
              <div v-if="canInspect" class="fact-form">
                <el-input v-model="factInput" placeholder="追加一条检测事实，如 单体压差 38mV" maxlength="200" @keyup.enter="addFact" />
                <el-button type="primary" :loading="factAdding" @click="addFact">添加</el-button>
              </div>
              <p v-else class="muted">仅「已到店 / 待客户确认」状态可追加检测事实。</p>
            </section>
          </el-tab-pane>

          <el-tab-pane label="时间线" name="timeline">
            <section class="hmi-card block">
              <h3>工单时间线</h3>
              <WorkOrderTimeline :events="detail.timeline" />
            </section>
          </el-tab-pane>

          <el-tab-pane label="转交" name="transfer">
            <section class="hmi-card block">
              <div class="block-head">
                <h3>转交申请</h3>
                <div class="block-head-actions">
                  <el-button v-if="canApplyTransfer" type="primary" @click="openTransfer">申请转交</el-button>
                </div>
              </div>
              <p v-if="isAdmin && isActiveOrder" class="muted">批准时选择同店可用店员；紧急情况可直接转派。</p>
              <p v-else-if="canOperate && isActiveOrder" class="muted">管理员批准前仍由你负责，可撤回申请。</p>

              <EmptyState v-if="!(detail.transfers && detail.transfers.length)" title="暂无转交记录" compact />
              <ul v-else class="transfer-list">
                <li v-for="t in detail.transfers" :key="t.id" class="transfer">
                  <div class="transfer-head">
                    <StatusChip :label="TRANSFER_STATUS_META[t.status]?.label ?? t.status" :tone="TRANSFER_STATUS_META[t.status]?.tone ?? 'neutral'" dot />
                    <span class="transfer-route">{{ t.from_name || '店员' }} → {{ t.to_name || '待指派' }}</span>
                    <span class="hmi-mono muted transfer-time">{{ fmtIso(t.created_at) }}</span>
                  </div>
                  <p class="transfer-reason">原因：{{ t.reason || '—' }}</p>
                  <p v-if="t.note" class="muted">补充：{{ t.note }}</p>
                  <p v-if="t.decision_note" class="muted">审批说明：{{ t.decision_note }}</p>
                  <p v-if="t.decided_at" class="muted">处理时间：{{ fmtIso(t.decided_at) }}</p>
                  <div class="transfer-actions">
                    <el-button v-if="canOperate && t.status === 'pending'" size="small" :loading="transferActionId === t.id" @click="withdrawPending(t)">撤回申请</el-button>
                    <template v-if="isAdmin && t.status === 'pending'">
                      <el-button size="small" type="success" plain @click="openApprove(t)">批准</el-button>
                      <el-button size="small" type="danger" plain :loading="transferActionId === t.id" @click="rejectPending(t)">驳回</el-button>
                    </template>
                  </div>
                </li>
              </ul>
            </section>

            <section v-if="isAdmin && isActiveOrder" class="hmi-card block">
              <h3>直接转派 / 派工</h3>
              <p class="muted">直接转派必须填写原因；仅可选择同店可用店员。旧单待调度可直接派工。</p>
              <div class="resource-row">
                <el-select v-model="assignTechId" aria-label="接手店员" placeholder="选择同店可用店员" clearable class="grow">
                  <el-option
                    v-for="t in technicians"
                    :key="t.id"
                    :label="`${t.display_name || t.username}${t.available === false ? '（不可用）' : ''}`"
                    :value="t.id"
                    :disabled="t.available === false"
                  />
                </el-select>
                <el-input v-model="assignReason" placeholder="转派原因（必填）" maxlength="500" class="grow" />
                <el-button type="primary" :loading="assignSubmitting" @click="saveAssign">{{ detail.needs_assignment ? '派工' : '转派' }}</el-button>
              </div>
              <p v-if="!technicians.length" class="muted">暂无可选店员。</p>
            </section>
          </el-tab-pane>

          <el-tab-pane label="案例与相似" name="case">
            <section class="hmi-card block">
              <div class="block-head">
                <h3>案例沉淀</h3>
                <StatusChip
                  v-if="detail.case"
                  :label="CASE_STATUS_META[detail.case.status]?.label ?? detail.case.status"
                  :tone="CASE_STATUS_META[detail.case.status]?.tone ?? 'neutral'"
                  dot
                />
              </div>
              <div class="review-row">
                <span class="hmi-sub">复核：</span>
                <StatusChip :label="detail.review_approved ? '已复核通过' : '未复核'" :tone="detail.review_approved ? 'ok' : 'warn'" dot />
                <el-button class="action-confirm" v-if="isAdmin && detail.status === 'completed' && (!detail.reviewed_at || !detail.review_approved)" size="small" type="success" plain @click="doReview(true)">复核通过</el-button>
                <el-button v-if="isAdmin && detail.status === 'completed' && (!detail.reviewed_at || !detail.review_approved)" size="small" type="danger" plain @click="doReview(false)">驳回</el-button>
              </div>
              <p v-if="detail.review_note" class="muted">复核意见：{{ detail.review_note }}</p>

              <template v-if="detail.case">
                <p class="muted">案例 #{{ detail.case.id }} · {{ fmtIso(detail.case.created_at) }}</p>
                <p v-if="detail.case.review_note" class="muted">审批意见：{{ detail.case.review_note }}</p>
                <p v-if="detail.case.status === 'pending'" class="muted">待管理员批准后才进入知识库检索范围。</p>
                <p v-else-if="detail.case.status === 'rejected'" class="muted">已驳回，可完善后重新提交。</p>
                <el-button
                  v-if="canOperate && detail.case.status === 'rejected'"
                  type="primary"
                  :disabled="detail.status !== 'completed' || !detail.review_approved"
                  :loading="caseSubmitting"
                  @click="submitCase"
                >重新提交案例</el-button>
              </template>
              <template v-else>
                <p class="muted">工单完成并复核通过后，可将本次症状、诊断与维修结果沉淀为案例；无会话工单亦可提交。</p>
                <el-button v-if="canOperate" type="primary" :disabled="detail.status !== 'completed' || !detail.review_approved" :loading="caseSubmitting" @click="submitCase">提交案例待批</el-button>
              </template>
            </section>

            <section class="hmi-card block">
              <h3>相似审核案例</h3>
              <div v-loading="similarLoading">
                <EmptyState v-if="!similar.length && !similarLoading" title="暂无相似案例" compact />
                <ul v-else class="similar-list">
                  <li v-for="c in similar" :key="c.id" class="similar">
                    <div class="similar-head">
                      <span class="similar-title">{{ c.title }}</span>
                      <SeverityBadge v-if="c.severity" :severity="c.severity" compact />
                      <span class="score hmi-mono">匹配 {{ Math.round(c.score * 100) }}%</span>
                    </div>
                    <p class="muted">{{ c.symptoms }}</p>
                    <p v-if="c.repair_result" class="muted">维修结果：{{ c.repair_result }}</p>
                  </li>
                </ul>
              </div>
            </section>
          </el-tab-pane>
        </el-tabs>
      </template>
    </div>

    <el-dialog v-model="inspectDialog" title="完成检测 · 待客户确认" width="min(92vw, 500px)">
      <el-form label-position="top">
        <el-form-item label="检测事实（每行一条）">
          <el-input v-model="inspectForm.facts" type="textarea" :rows="4" maxlength="2000" placeholder="如：单体压差 38mV" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="inspectForm.note" maxlength="500" placeholder="选填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="inspectDialog = false">取消</el-button>
        <el-button class="action-confirm" type="primary" @click="submitInspect">提交检测</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="transferDialog" title="申请转交" width="min(92vw, 500px)">
      <el-form label-position="top">
        <el-form-item label="转交原因（必填）">
          <el-input v-model="transferForm.reason" type="textarea" :rows="3" maxlength="500" show-word-limit placeholder="说明为何需要转交，便于管理员审批" />
        </el-form-item>
        <el-form-item label="补充说明（可选）">
          <el-input v-model="transferForm.note" maxlength="500" placeholder="选填，如当前进度、注意事项" />
        </el-form-item>
        <p class="muted">转交申请由店员发起，不能指定接手人；管理员审批后统一指派同店可用店员。待审批期间可撤回。</p>
      </el-form>
      <template #footer>
        <el-button @click="transferDialog = false">取消</el-button>
        <el-button type="primary" class="action-confirm" :loading="transferSubmitting" @click="submitTransfer">提交申请</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="approveDialog" title="批准转交" width="min(92vw, 500px)">
      <el-form label-position="top">
        <el-form-item label="接手店员（同店可用）">
          <el-select v-model="approveTechId" placeholder="选择接手店员" class="full">
            <el-option
              v-for="t in technicians"
              :key="t.id"
              :label="`${t.display_name || t.username}${t.available === false ? '（不可用）' : ''}`"
              :value="t.id"
              :disabled="t.available === false"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="审批说明（可选）">
          <el-input v-model="approveNote" maxlength="500" placeholder="选填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="approveDialog = false">取消</el-button>
        <el-button type="primary" class="action-confirm" :loading="approving" @click="submitApprove">确认批准</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="repairDialog" :title="repairMode === 'repair-complete' ? '维修完成 · 待交车' : repairForm.simplified ? '快速完工' : '确认交车'" width="min(92vw, 500px)">
      <el-form label-position="top">
        <el-form-item label="维修结果">
          <el-input v-model="repairForm.result" type="textarea" :rows="4" maxlength="2000" show-word-limit placeholder="填写维修结果，将同步车主" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="repairForm.note" maxlength="500" placeholder="选填" />
        </el-form-item>
        <el-alert v-if="repairForm.simplified" type="warning" :closable="false" show-icon
          title="仅在服务和交车都已完成时使用。提交后将跳过剩余步骤，按当前时间记录交车并结束工单。" />
      </el-form>
      <template #footer>
        <el-button @click="repairDialog = false">取消</el-button>
        <el-button type="primary" class="action-confirm" @click="submitRepair">
          {{ repairMode === 'repair-complete' ? '确认维修完成' : repairForm.simplified ? '确认交车并完工' : '确认交车' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="correctDialog" title="纠正 AI 结论" width="min(92vw, 520px)">
      <p class="muted">人工核实后可修正结论，原文保留，工单以纠正后内容为准。</p>
      <el-input v-model="correctForm.text" type="textarea" :rows="5" maxlength="2000" show-word-limit placeholder="输入纠正后的诊断结论" />
      <el-input v-model="correctForm.note" class="block-top" maxlength="500" placeholder="纠正说明（选填）" />
      <template #footer>
        <el-button @click="correctDialog = false">取消</el-button>
        <el-button type="primary" @click="submitCorrect">保存纠正</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="reworkDialog" title="返修重开" width="min(92vw, 500px)">
      <el-form label-position="top">
        <el-form-item label="返修说明">
          <el-input v-model="reworkForm.note" type="textarea" :rows="3" maxlength="1000" placeholder="记录复现症状或返修事项" />
        </el-form-item>
        <el-form-item label="重新预约（选填）">
          <el-date-picker v-model="reworkForm.time" type="datetime" format="YYYY-MM-DD HH:mm" class="full" />
        </el-form-item>
        <p class="muted">返修工单由你负责，系统自动分配工位。</p>
      </el-form>
      <template #footer>
        <el-button @click="reworkDialog = false">取消</el-button>
        <el-button class="action-confirm" type="primary" @click="submitRework">确认返修</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="followDialog" title="回访记录" width="min(92vw, 480px)">
      <el-form label-position="top">
        <el-form-item label="回访结果">
          <el-input v-model="followForm.result" maxlength="32" placeholder="如：已回访满意 / 需返修" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="followForm.note" maxlength="500" placeholder="选填" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="followDialog = false">取消</el-button>
        <el-button type="primary" @click="submitFollow">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.wo-page {
  gap: var(--hmi-gap-3);
}

.error {
  background: var(--hmi-danger-soft);
  border: 1px solid var(--hmi-danger);
  color: var(--hmi-danger);
  border-radius: var(--hmi-radius);
  padding: 0.7rem 0.9rem;
}

.body {
  min-block-size: 140px;
}

.status-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  flex-wrap: wrap;
  padding: 0.7rem 0.8rem;
  margin-block-end: 0.3rem;
}

.status-summary {
  display: flex;
  gap: 1rem;
  flex-wrap: wrap;
}

.kv {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  font-size: var(--hmi-fs-2);
}

.kv span {
  color: var(--hmi-text-3);
}

.kv strong {
  font-weight: 600;
  color: var(--hmi-text);
}

.wo-page { overflow-wrap: anywhere; }
:is(.status-actions, .transfer-actions, .review-row, .hyp-actions, .block-head-actions) :deep(.el-button + .el-button) {
  margin-inline-start: 0;
}
.wo-page :deep(.el-tabs__item) { min-block-size: 44px; }
@media (max-width: 768px), (pointer: coarse) {
  .wo-page :deep(.el-button) { min-block-size: 44px; min-inline-size: 44px; }
}

.status-actions {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.overview-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.7rem;
}

.block {
  padding: 0.8rem 0.9rem;
  margin-block-end: 0.7rem;
}

.block h3 {
  font-size: var(--hmi-fs-4);
  font-weight: 650;
  margin-block-end: 0.45rem;
}

.sub-title {
  margin-block-start: 0.6rem;
}

.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  flex-wrap: wrap;
  margin-block-end: 0.4rem;
}

.block-head-actions {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
}

.vehicle-line {
  font-weight: 600;
  margin-block-end: 0.4rem;
}

.summary-line {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.summary.corrected {
  font-size: var(--hmi-fs-3);
  color: var(--hmi-text);
  line-height: 1.65;
}

.block ul,
.block ol {
  margin: 0.3rem 0 0.3rem 1.2rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.muted {
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-2);
}

.pre {
  white-space: pre-wrap;
  font-size: var(--hmi-fs-2);
  line-height: 1.7;
  color: var(--hmi-text-2);
}

.resource-row {
  display: flex;
  gap: 0.4rem;
  align-items: center;
  flex-wrap: wrap;
  margin-block-end: 0.5rem;
}

.arrange-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr));
  gap: 0.35rem 0.9rem;
  margin-block-end: 0.6rem;
}

.transfer-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.transfer {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius-sm);
  padding: 0.5rem 0.6rem;
}

.transfer-head {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
}

.transfer-route {
  font-weight: 600;
  font-size: var(--hmi-fs-3);
  color: var(--hmi-text);
}

.transfer-time {
  margin-inline-start: auto;
  font-size: var(--hmi-fs-1);
}

.transfer-reason {
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
  margin-block-start: 0.3rem;
}

.transfer-actions {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
  margin-block-start: 0.45rem;
}

.grow {
  flex: 1 1 180px;
  min-inline-size: 0;
}

.dur {
  inline-size: 90px;
  flex: none;
}

.bay {
  inline-size: 120px;
  flex: none;
}

.hyp-list,
.fact-list,
.similar-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.hyp,
.similar {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius-sm);
  padding: 0.5rem 0.6rem;
}

.hyp-head,
.similar-head {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
}

.hyp-title,
.similar-title {
  font-weight: 600;
  font-size: var(--hmi-fs-3);
  color: var(--hmi-text);
}

.hyp-actions {
  display: flex;
  gap: 0.4rem;
  margin-block-start: 0.45rem;
  flex-wrap: wrap;
}

.fact {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius-sm);
  padding: 0.4rem 0.55rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.fact-form {
  display: flex;
  gap: 0.4rem;
  margin-block-start: 0.6rem;
}

.fact-form .el-input {
  flex: 1 1 auto;
}

.review-row {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
  margin-block-end: 0.4rem;
}

.score {
  margin-inline-start: auto;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-accent);
}

.block-top {
  margin-block-start: 0.6rem;
}

.full {
  inline-size: 100%;
}

@media (max-width: 768px) {
  .overview-grid {
    grid-template-columns: 1fr;
  }
}
</style>
