<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  acceptAppointment,
  fetchAppointmentDialog,
  normalizeSummaryCard,
  oneLine,
  type AppointmentInfo,
} from '../api/client'
import { baySelection, type Technician } from '../api/workOrders'
import DataTable from '../components/DataTable.vue'
import SeverityBadge from '../components/SeverityBadge.vue'
import StatusChip from '../components/StatusChip.vue'
import type { ChipTone, TableColumn } from '../components/ui-types'

const props = withDefaults(
  defineProps<{
    /** 父组件已过滤：pending 无工单 + 管理员可见的历史 accepted 无工单。 */
    appointments: AppointmentInfo[]
    loading: boolean
    bays: string[]
    technicians: Technician[]
    /** admin：必须指派店员；staff：接单即本人负责，不选人。 */
    isAdmin: boolean
  }>(),
  { technicians: () => [], isAdmin: false },
)
const emit = defineEmits<{ refresh: []; accepted: [id: number] }>()

type InboxFilter = '' | 'pending' | 'backfill'

const statusFilter = ref<InboxFilter>('')
const keyword = ref('')
const page = ref(1)
const PAGE_SIZE = 10

const detail = ref<AppointmentInfo | null>(null)
const drawerVisible = ref(false)
const dialogMessages = ref<{ role: string; content: string }[]>([])
const dialogBlocked = ref('')
const accepting = ref<number | null>(null)

const acceptForm = reactive<{
  duration: number
  bayMode: 'auto' | 'manual'
  bay_no: string
  shop_note: string
  tech_id: number | null
}>({
  duration: 60,
  bayMode: 'auto',
  bay_no: '',
  shop_note: '',
  tech_id: null,
})

const columns: TableColumn[] = [
  { key: 'id', label: '预约', width: 82, primary: true },
  { key: 'status', label: '状态', width: 100 },
  { key: 'owner', label: '车主 / 车辆', minWidth: 190 },
  { key: 'appointment_time', label: '到店时间', width: 140 },
  { key: 'summary', label: '摘要 / 说明', minWidth: 220 },
]

/** 待接预约：新建待接单 + 历史遗留「已接单但无工单」，后者由管理员补派店员。 */
const inboxItems = computed(() =>
  props.appointments.filter(
    (a) => a.status === 'pending' || (a.status === 'accepted' && !a.work_order_id),
  ),
)

const filtered = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return inboxItems.value.filter((item) => {
    const isBackfill = item.status === 'accepted'
    if (statusFilter.value === 'pending' && isBackfill) return false
    if (statusFilter.value === 'backfill' && !isBackfill) return false
    if (!q) return true
    return [String(item.id), item.owner_name, item.vehicle, item.summary_card?.summary, item.summary_card?.note]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()
      .includes(q)
  })
})

const paged = computed(() => filtered.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE))

watch([keyword, statusFilter], () => {
  page.value = 1
})

watch(filtered, (list) => {
  const maxPage = Math.max(1, Math.ceil(list.length / PAGE_SIZE))
  if (page.value > maxPage) page.value = maxPage
})

const detailCard = computed(() => normalizeSummaryCard(detail.value?.summary_card))

function isBackfill(a: AppointmentInfo): boolean {
  return a.status === 'accepted' && !a.work_order_id
}

function canAcceptRow(a: AppointmentInfo): boolean {
  if (a.status === 'pending') return true
  return isBackfill(a) && props.isAdmin
}

const rows = computed<Record<string, unknown>[]>(() =>
  paged.value.map((item) => ({
    id: `#${item.id}`,
    status: item.status,
    status_label: isBackfill(item) ? '待补派' : '待接单',
    status_tone: (isBackfill(item) ? 'info' : 'warn') as ChipTone,
    owner: `${item.owner_name || '车主'} · ${item.vehicle || '未关联车辆'}`,
    appointment_time: fmtTime(item.appointment_time),
    summary: item.summary_card ? oneLine(item.summary_card.summary || item.summary_card.note, 50) : '—',
    severity: item.summary_card?.severity ?? '',
    raw: item,
  })),
)

async function openDetail(row: Record<string, unknown>): Promise<void> {
  const source = row.raw as AppointmentInfo | undefined
  if (!source) return
  const a = props.appointments.find((item) => item.id === source.id) ?? source
  detail.value = a
  acceptForm.duration = 60
  acceptForm.bayMode = 'auto'
  acceptForm.bay_no = ''
  acceptForm.shop_note = a.shop_note
  acceptForm.tech_id = null
  dialogMessages.value = []
  dialogBlocked.value = ''
  drawerVisible.value = true
  await loadDialog(a)
}

async function loadDialog(a: AppointmentInfo): Promise<void> {
  if (!a.session_id) {
    dialogBlocked.value = '该预约没有关联诊断会话'
    return
  }
  if (!a.owner_privacy_share) {
    dialogBlocked.value = '车主已关闭「店员可见对话记录」，仅可查看诊断摘要卡'
    return
  }
  try {
    const data = await fetchAppointmentDialog(a.id)
    if (detail.value?.id !== a.id) return
    dialogMessages.value = data.messages
  } catch (e) {
    if (detail.value?.id !== a.id) return
    dialogBlocked.value = errorMessage(e, '对话记录读取失败')
  }
}

async function accept(): Promise<void> {
  const a = detail.value
  if (!a) return
  const duration = Math.round(Number(acceptForm.duration) || 0)
  if (duration < 15 || duration > 480) {
    ElMessage.warning('预计时长需在 15–480 分钟之间')
    return
  }
  if (props.isAdmin && !acceptForm.tech_id) {
    ElMessage.warning('请选择负责店员')
    return
  }
  const manualBay = props.isAdmin && acceptForm.bayMode === 'manual'
  if (manualBay && !acceptForm.bay_no) {
    ElMessage.warning('请选择指定工位')
    return
  }
  accepting.value = a.id
  try {
    const res = await acceptAppointment(a.id, {
      duration_minutes: duration,
      shop_note: acceptForm.shop_note.trim(),
      ...(props.isAdmin ? { tech_id: acceptForm.tech_id ?? undefined } : {}),
      ...baySelection(props.isAdmin, manualBay ? acceptForm.bay_no : null),
    })
    ElMessage.success(props.isAdmin ? '已指派店员并生成工单' : '已接单并生成工单')
    drawerVisible.value = false
    emit('refresh')
    emit('accepted', res.work_order_id)
  } catch (e) {
    ElMessage.error(errorMessage(e, '接单失败'))
  } finally {
    accepting.value = null
  }
}

function errorMessage(e: unknown, fallback: string): string {
  const detail = (e as { response?: { data?: { detail?: string | { message?: string } } } }).response?.data?.detail
  return typeof detail === 'string' ? detail : detail?.message ?? fallback
}

function toneOf(value: unknown): ChipTone {
  return typeof value === 'string' ? (value as ChipTone) : 'neutral'
}

function fmtTime(iso: string | null): string {
  return iso ? iso.replace('T', ' ').slice(0, 16) : '—'
}
</script>

<template>
  <div class="inbox">
    <section class="toolbar hmi-card">
      <el-radio-group v-if="isAdmin" v-model="statusFilter">
        <el-radio-button value="">全部</el-radio-button>
        <el-radio-button value="pending">待接单</el-radio-button>
        <el-radio-button value="backfill">待补派</el-radio-button>
      </el-radio-group>
      <el-input v-model="keyword" placeholder="搜索预约号 / 车主 / 车辆 / 摘要" clearable class="search" aria-label="搜索预约" />
    </section>

    <DataTable
      :rows="rows"
      :columns="columns"
      :loading="loading"
      empty-text="暂无待接预约"
      mobile-title-key="id"
      @row-click="openDetail"
    >
      <template #cell-id="{ row }">
        <span class="hmi-mono id-cell">{{ row.id }}</span>
      </template>
      <template #cell-status="{ row }">
        <StatusChip :label="String(row.status_label)" :tone="toneOf(row.status_tone)" dot />
      </template>
      <template #cell-summary="{ row }">
        <div class="summary-cell">
          <SeverityBadge v-if="row.severity" :severity="String(row.severity)" compact />
          <span>{{ row.summary }}</span>
        </div>
      </template>
      <template #actions="{ row }">
        <el-button size="small" text type="primary" @click.stop="openDetail(row)">受理</el-button>
      </template>
    </DataTable>

    <el-pagination
      v-if="filtered.length > PAGE_SIZE"
      class="pager"
      layout="total, prev, pager, next"
      :page-size="PAGE_SIZE"
      :total="filtered.length"
      :current-page="page"
      @current-change="page = $event"
    />

    <el-drawer v-model="drawerVisible" :title="detail ? `预约 #${detail.id}` : ''" size="min(96vw, 500px)">
      <template v-if="detail">
        <div class="detail-head">
          <div>
            <p class="owner">{{ detail.owner_name }} · {{ detail.vehicle || '未关联车辆' }}</p>
            <p class="hmi-sub">到店时间 {{ fmtTime(detail.appointment_time) }}</p>
          </div>
          <StatusChip
            :label="isBackfill(detail) ? '待补派' : '待接单'"
            :tone="isBackfill(detail) ? 'info' : 'warn'"
            dot
          />
        </div>

        <p v-if="detail.shop_note" class="muted">门店备注：{{ detail.shop_note }}</p>

        <section v-if="detailCard" class="detail-block summary-card">
          <h3>预约摘要</h3>
          <div class="summary-line">
            <SeverityBadge :severity="detailCard.severity" />
            <span>{{ detailCard.summary || '（无诊断结论）' }}</span>
          </div>
          <ul v-if="detailCard.hypotheses.length">
            <li v-for="h in detailCard.hypotheses" :key="h">{{ h }}</li>
          </ul>
          <ol v-if="detailCard.steps.length">
            <li v-for="s in detailCard.steps" :key="s">{{ s }}</li>
          </ol>
          <p v-if="detailCard.pending_checks.length" class="muted">
            待确认：{{ detailCard.pending_checks.join('；') }}
          </p>
          <p v-if="detailCard.note" class="muted">车主说明：{{ detailCard.note }}</p>
        </section>

        <section class="detail-block">
          <h3>对话记录</h3>
          <div v-if="dialogMessages.length" class="dialog-list">
            <div v-for="(m, i) in dialogMessages" :key="i" class="msg" :class="m.role">
              <span class="msg-role">{{ m.role === 'user' ? '车主' : 'AI' }}</span>
              <span>{{ m.content }}</span>
            </div>
          </div>
          <p v-else class="muted">{{ dialogBlocked || '暂无对话' }}</p>
        </section>

        <section v-if="canAcceptRow(detail)" class="detail-block">
          <h3>{{ isBackfill(detail) ? '补派并建单' : isAdmin ? '指派负责店员' : '接单安排' }}</h3>
          <div :class="{ 'grid-2': isAdmin }">
            <label class="field">
              <span class="field-label">预计时长（分钟）</span>
              <el-input v-model.number="acceptForm.duration" type="number" min="15" max="480" />
            </label>
            <label v-if="isAdmin" class="field">
              <span class="field-label">指派店员（必选）</span>
              <el-select v-model="acceptForm.tech_id" filterable placeholder="选择承接店员" class="full">
                <el-option
                  v-for="t in technicians"
                  :key="t.id"
                  :label="t.display_name || t.username"
                  :value="t.id"
                  :disabled="t.available === false"
                />
              </el-select>
              <span v-if="!technicians.length" class="muted">当前没有可指派的店员账号</span>
            </label>
          </div>

          <label v-if="isAdmin" class="field gap-top">
            <span class="field-label">工位分配</span>
            <el-radio-group v-model="acceptForm.bayMode">
              <el-radio-button value="auto">自动分配</el-radio-button>
              <el-radio-button value="manual">指定工位</el-radio-button>
            </el-radio-group>
          </label>
          <label v-if="isAdmin && acceptForm.bayMode === 'manual'" class="field gap-top">
            <span class="field-label">工位号</span>
            <el-select v-model="acceptForm.bay_no" placeholder="选择工位" aria-label="指定工位">
              <el-option v-for="bay in bays" :key="bay" :value="bay" :label="`工位 ${bay}`" />
            </el-select>
          </label>

          <label class="field gap-top">
            <span class="field-label">门店备注</span>
            <el-input v-model="acceptForm.shop_note" maxlength="500" placeholder="如：备件已备 / 优先处理" />
          </label>

          <div class="actions">
            <el-button class="action-confirm" type="primary" :loading="accepting === detail.id" @click="accept">
              {{ isBackfill(detail) ? '补派并建单' : isAdmin ? '确认指派' : '确认接单' }}
            </el-button>
          </div>
        </section>

        <section v-else-if="isBackfill(detail)" class="detail-block">
          <p class="muted">该预约已接单但尚未生成工单，需由管理员选择店员补派。</p>
        </section>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.inbox,
.detail-block,
.detail-head {
  overflow-wrap: anywhere;
}

.actions :deep(.el-button) {
  min-block-size: 44px;
  margin: 0;
}

.pager {
  flex-wrap: wrap;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
  padding: 0.7rem 0.8rem;
}

.search:only-child {
  margin-inline-start: 0;
  inline-size: 100%;
}

.search {
  margin-inline-start: auto;
  inline-size: min(100%, 280px);
}

.id-cell {
  color: var(--hmi-accent);
  font-weight: 600;
}

.summary-cell {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  flex-wrap: wrap;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.pager {
  margin-block-start: 0.7rem;
  justify-content: flex-end;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.6rem;
  padding-block-end: 0.6rem;
  border-block-end: 1px solid var(--hmi-line-soft);
}

.owner {
  font-size: var(--hmi-fs-4);
  font-weight: 600;
}

.detail-block {
  margin-block-start: 0.9rem;
}

.detail-block h3 {
  font-size: var(--hmi-fs-3);
  font-weight: 650;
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

.summary-card ul,
.summary-card ol {
  margin: 0.3rem 0 0.3rem 1.2rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.muted {
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-2);
}

.dialog-list {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  max-block-size: 35vh;
  overflow-y: auto;
}

.msg {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 0.4rem 0.55rem;
  border-radius: var(--hmi-radius-sm);
  margin-block-end: 0.2rem;
  background: var(--hmi-surface);
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
  white-space: pre-wrap;
}

.msg.user {
  background: var(--hmi-accent-soft);
}

.msg-role {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 0.6rem;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.field-label {
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-3);
}

.full {
  inline-size: 100%;
}

.actions {
  display: flex;
  gap: 0.5rem;
  margin-block-start: 0.6rem;
  flex-wrap: wrap;
}

.gap-top {
  margin-block-start: 0.5rem;
}

@media (max-width: 640px) {
  .search {
    margin-inline-start: 0;
    inline-size: 100%;
  }

  .grid-2 {
    grid-template-columns: 1fr;
  }
}
</style>
