<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { auth } from '../stores/auth'
import { ElMessage } from 'element-plus'
import {
  fmtIso,
  listAppointments,
  type AppointmentInfo,
} from '../api/client'
import {
  WORK_ORDER_STATUS_META,
  fetchCalendar,
  fetchTechnicians,
  fetchWorkOrderMeta,
  listWorkOrders,
  workOrderErrorMessage,
  type CalendarSlot,
  type Technician,
  type WorkOrderCalendar,
  type WorkOrderMeta,
  type WorkOrderStatus,
  type WorkOrderSummary,
} from '../api/workOrders'
import AppointmentCalendar from '../components/AppointmentCalendar.vue'
import CreateWorkOrderDialog from '../components/CreateWorkOrderDialog.vue'
import DataTable from '../components/DataTable.vue'
import AppointmentInbox from './AppointmentInbox.vue'
import PageHeader from '../components/layout/PageHeader.vue'
import StatusChip from '../components/StatusChip.vue'
import WorkOrderStatusBadge from '../components/WorkOrderStatus.vue'
import type { TableColumn } from '../components/ui-types'

const router = useRouter()

const isAdmin = computed(() => auth.user?.role === 'admin')
const activeTab = ref<'orders' | 'calendar' | 'appointments'>(isAdmin.value ? 'orders' : 'appointments')
const scope = ref<'active' | 'history' | 'transfers' | 'unassigned'>('active')

const orders = ref<WorkOrderSummary[]>([])
const ordersTotal = ref(0)
const page = ref(1)
const pageSize = 20
let requestId = 0
const ordersLoading = ref(false)
const statusFilter = ref<WorkOrderStatus | ''>('')
const keyword = ref('')

const meta = ref<WorkOrderMeta | null>(null)
const technicians = ref<Technician[]>([])

const appointments = ref<AppointmentInfo[]>([])
const appointmentsLoading = ref(false)

const calDate = ref(todayStr())
const calendar = ref<WorkOrderCalendar>({ date: '', bays: ['1', '2', '3'], slots: [] })
const calLoading = ref(false)

const createVisible = ref(false)

const STATUS_OPTIONS = (Object.keys(WORK_ORDER_STATUS_META) as WorkOrderStatus[]).map((value) => ({
  value,
  label: WORK_ORDER_STATUS_META[value].label,
}))

const visibleStatuses = computed(() => STATUS_OPTIONS.filter(({ value }) =>
  ['completed', 'cancelled', 'no_show'].includes(value) === (scope.value === 'history'),
))

const pendingAppointments = computed(() =>
  appointments.value.filter((a) => !a.work_order_id && (a.status === 'pending' || (isAdmin.value && a.status === 'accepted'))),
)

const columns: TableColumn[] = [
  { key: 'order_no', label: '工单', width: 130, primary: true },
  { key: 'status', label: '状态', width: 110 },
  { key: 'customer', label: '客户 / 车辆', minWidth: 200 },
  { key: 'appointment_time', label: '预约 / 到店时间', width: 150 },
  { key: 'resource', label: '工位 / 技师', minWidth: 130 },
  { key: 'case', label: '案例', width: 100 },
]

const rows = computed<Record<string, unknown>[]>(() =>
  orders.value.map((o) => ({
    id: o.id,
    order_no: o.order_no,
    status: o.status,
    pendingTransfer: o.transfer_pending,
    needsAssignment: o.needs_assignment,
    status_label: WORK_ORDER_STATUS_META[o.status]?.label ?? o.status,
    status_tone: WORK_ORDER_STATUS_META[o.status]?.tone ?? 'neutral',
    customer: `${o.customer_name || '客户'} · ${o.vehicle_line || o.vehicle_plate || '未登记车辆'}`,
    appointment_time: o.appointment_time ? fmtIso(o.appointment_time) : o.arrived_at ? `到店 ${fmtIso(o.arrived_at)}` : '—',
    resource: [o.bay_no ? `工位 ${o.bay_no}` : o.status === 'pending' ? '到店时分配' : '—', o.assigned_tech_name || ''].filter(Boolean).join(' · '),
    case: o.case_status ?? '',
    raw: o,
  })),
)

function todayStr(): string {
  const d = new Date()
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function searchOrders(): void {
  page.value = 1
  void loadOrders()
}

async function loadOrders(): Promise<void> {
  const request = ++requestId
  ordersLoading.value = true
  try {
    const res = await listWorkOrders({
      scope: scope.value,
      status: statusFilter.value,
      q: keyword.value.trim() || undefined,
      limit: pageSize,
      offset: (page.value - 1) * pageSize,
    })
    if (request !== requestId) return
    orders.value = res.orders
    ordersTotal.value = res.total
  } catch (e) {
    if (request === requestId) ElMessage.error(workOrderErrorMessage(e, '加载工单失败'))
  } finally {
    if (request === requestId) ordersLoading.value = false
  }
}

async function loadAppointments(): Promise<void> {
  appointmentsLoading.value = true
  try {
    appointments.value = await listAppointments()
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '加载预约失败'))
  } finally {
    appointmentsLoading.value = false
  }
}

async function loadResources(): Promise<void> {
  try {
    meta.value = await fetchWorkOrderMeta()
  } catch {
    meta.value = null
  }
  if (!isAdmin.value) return
  try {
    technicians.value = await fetchTechnicians()
  } catch {
    technicians.value = []
  }
}

async function loadCalendar(): Promise<void> {
  calLoading.value = true
  try {
    calendar.value = await fetchCalendar(calDate.value)
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '加载日历失败'))
  } finally {
    calLoading.value = false
  }
}

function openOrder(id: number): void {
  void router.push(`/staff/work-orders/${id}`)
}

function onRowClick(row: Record<string, unknown>): void {
  const raw = row.raw as WorkOrderSummary | undefined
  if (raw) openOrder(raw.id)
}

function onSlotPick(slot: CalendarSlot): void {
  openOrder(slot.id)
}

function onCreated(id: number): void {
  void loadOrders()
  openOrder(id)
}

watch([scope, statusFilter], searchOrders)
watch(scope, () => { statusFilter.value = '' }, { flush: 'sync' })
watch(activeTab, (tab) => {
  if (tab === 'orders') void loadOrders()
  if (tab === 'calendar') void loadCalendar()
  if (tab === 'appointments') void loadAppointments()
})
watch(calDate, () => {
  if (activeTab.value === 'calendar') void loadCalendar()
})

function refreshTab(): void {
  if (activeTab.value === 'calendar') void loadCalendar()
  if (activeTab.value === 'orders') void loadOrders()
  void loadAppointments()
}

const pollTimer = window.setInterval(loadAppointments, 30000)
onUnmounted(() => window.clearInterval(pollTimer))

onMounted(() => {
  void loadResources()
  void loadOrders()
  void loadAppointments()
})
</script>

<template>
  <div class="page">
    <PageHeader :title="isAdmin ? '门店调度' : '预约与维修'"
      :subtitle="isAdmin ? '指派店员、协调工位、审批转交与复核结果' : '确认接单后由你负责，系统自动建单并分配工位'">
      <template #actions>
        <StatusChip v-if="pendingAppointments.length" :label="`${pendingAppointments.length} 个待接预约`" tone="warn" dot />
        <el-button @click="refreshTab">刷新</el-button>
        <el-button type="primary" @click="createVisible = true">{{ isAdmin ? '建单并指派' : '新建工单' }}</el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activeTab" class="tabs">
      <el-tab-pane :label="isAdmin ? '预约指派' : '待接预约'" name="appointments">
        <AppointmentInbox :appointments="pendingAppointments" :loading="appointmentsLoading" :is-admin="isAdmin"
          :bays="meta?.bays ?? ['1', '2', '3']" :technicians="technicians" @accepted="openOrder" @refresh="loadAppointments" />
      </el-tab-pane>
      <el-tab-pane :label="isAdmin ? '全店工单' : '我的工单'" name="orders">
        <el-radio-group v-model="scope" aria-label="工单范围" class="order-scope">
          <el-radio-button value="active">在办工单</el-radio-button>
          <el-radio-button v-if="isAdmin" value="transfers">转交审批</el-radio-button>
          <el-radio-button v-if="isAdmin" value="unassigned">待调度</el-radio-button>
          <el-radio-button value="history">历史记录</el-radio-button>
        </el-radio-group>
        <section class="toolbar hmi-card">
          <el-select v-model="statusFilter" placeholder="全部状态" clearable class="status-sel" aria-label="按状态筛选">
            <el-option v-for="opt in visibleStatuses" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
          <el-input
            v-model="keyword"
            placeholder="搜索工单号 / 客户 / 车牌"
            clearable
            class="search"
            aria-label="搜索工单"
            @keyup.enter="searchOrders" @clear="searchOrders"
          />
          <el-button @click="searchOrders">查询</el-button>
          <span class="hmi-sub total">共 {{ ordersTotal }} 单</span>
        </section>

        <DataTable
          :rows="rows"
          :columns="columns"
          :loading="ordersLoading"
          empty-text="暂无工单"
          mobile-title-key="order_no"
          @row-click="onRowClick"
        >
          <template #cell-order_no="{ row }">
            <span class="hmi-mono id-cell">{{ row.order_no }}</span>
          </template>
          <template #cell-status="{ row }">
            <WorkOrderStatusBadge :status="row.status as WorkOrderStatus" />
            <StatusChip v-if="row.needsAssignment" label="待调度" tone="warn" />
            <StatusChip v-if="row.pendingTransfer" label="转交待审" tone="info" />
          </template>
          <template #cell-case="{ row }">
            <StatusChip v-if="row.case === 'pending'" label="待批" tone="warn" />
            <StatusChip v-else-if="row.case === 'approved'" label="已入库" tone="ok" />
            <StatusChip v-else-if="row.case === 'rejected'" label="已驳回" tone="danger" />
            <span v-else class="muted">—</span>
          </template>
          <template #actions="{ row }">
            <el-button size="small" text type="primary" @click.stop="onRowClick(row)">{{ isAdmin ? (row.pendingTransfer ? '审批' : '查看') : '工作台' }}</el-button>
          </template>
        </DataTable>
        <el-pagination v-if="ordersTotal > pageSize" v-model:current-page="page" :page-size="pageSize" :total="ordersTotal" layout="prev, pager, next" :pager-count="5" @current-change="loadOrders" />
      </el-tab-pane>

      <el-tab-pane :label="isAdmin ? '全店排期' : '我的排期'" name="calendar">
        <section class="toolbar hmi-card">
          <el-date-picker v-model="calDate" type="date" format="YYYY-MM-DD" value-format="YYYY-MM-DD" class="date-pick" aria-label="选择日期" />
          <el-button @click="loadCalendar">刷新</el-button>
          <span class="hmi-sub total">点击时段进入工单工作台</span>
        </section>
        <section class="hmi-card cal-card">
          <AppointmentCalendar
            :date="calDate"
            :bays="calendar.bays.length ? calendar.bays : ['1', '2', '3']"
            :slots="calendar.slots"
            :loading="calLoading"
            @pick="onSlotPick"
          />
        </section>
      </el-tab-pane>

    </el-tabs>

    <CreateWorkOrderDialog
      v-model="createVisible"
      :bays="meta?.bays ?? ['1', '2', '3']"
      :technicians="technicians"
      :slots="calendar.slots"
      :default-date="activeTab === 'calendar' ? calDate : ''"
      @created="onCreated"
    />
  </div>
</template>

<style scoped>
.order-scope { gap: 0.4rem; margin-block-end: 0.8rem; }

.tabs {
  margin-block-start: -0.2rem;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
  padding: 0.7rem 0.8rem;
  margin-block-end: 0.7rem;
}

.status-sel {
  inline-size: 150px;
}

.search {
  inline-size: min(100%, 280px);
}

.date-pick {
  inline-size: 160px;
}

.total {
  margin-inline-start: auto;
}

.cal-card {
  padding: 0.8rem 0.9rem;
}

.id-cell {
  color: var(--hmi-accent);
  font-weight: 600;
}

.muted {
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-2);
}

@media (max-width: 640px) {
  .search,
  .status-sel,
  .date-pick {
    inline-size: 100%;
  }

  .total {
    margin-inline-start: 0;
  }
}
</style>
