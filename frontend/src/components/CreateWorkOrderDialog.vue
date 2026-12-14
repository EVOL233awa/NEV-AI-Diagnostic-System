<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { localIso, searchVehicles, type VehicleInfo } from '../api/client'
import { auth } from '../stores/auth'
import {
  addMinutes,
  baySelection,
  createWorkOrder,
  detectBayConflicts,
  isValidPhone,
  workOrderErrorMessage,
  vehicleSummaryLine,
  type CalendarSlot,
  type CreateWorkOrderInput,
  type Technician,
} from '../api/workOrders'

const visible = defineModel<boolean>({ default: false })

const props = withDefaults(
  defineProps<{
    bays: string[]
    technicians: Technician[]
    slots?: CalendarSlot[]
    defaultDate?: string
  }>(),
  { slots: () => [], defaultDate: '' },
)

const emit = defineEmits<{ created: [id: number] }>()

/** 管理员建单必须指派店员；店员现场建单只能派给自己。 */
const isAdmin = computed(() => auth.user?.role === 'admin')

type Source = 'walk_in' | 'phone'

const form = reactive<{
  source: Source
  customer_name: string
  customer_phone: string
  contact_authorized: boolean
  contact_note: string
  vehicle_id: number | null
  vehicle_plate: string
  vehicle_brand: string
  vehicle_model: string
  vehicle_year: string
  note: string
  appointment_time: Date | null
  duration_minutes: number
  bay_no: string | null
  assigned_tech_id: number | null
}>({
  source: 'walk_in',
  customer_name: '',
  customer_phone: '',
  contact_authorized: false,
  contact_note: '',
  vehicle_id: null,
  vehicle_plate: '',
  vehicle_brand: '',
  vehicle_model: '',
  vehicle_year: '',
  note: '',
  appointment_time: null,
  duration_minutes: 60,
  bay_no: null,
  assigned_tech_id: null,
})

const submitting = ref(false)
const keyword = ref('')
const searching = ref(false)
const results = ref<VehicleInfo[]>([])
const selectedVehicle = ref<VehicleInfo | null>(null)

function reset(): void {
  form.source = 'walk_in'
  form.customer_name = ''
  form.customer_phone = ''
  form.contact_authorized = false
  form.contact_note = ''
  form.vehicle_id = null
  form.vehicle_plate = ''
  form.vehicle_brand = ''
  form.vehicle_model = ''
  form.vehicle_year = ''
  form.note = ''
  form.appointment_time = null
  form.duration_minutes = 60
  form.bay_no = null
  form.assigned_tech_id = null
  keyword.value = ''
  results.value = []
  selectedVehicle.value = null
}

watch(visible, (open) => {
  if (!open) return
  reset()
  if (props.defaultDate) {
    const [y, m, d] = props.defaultDate.split('-').map(Number)
    if (y && m && d) {
      const suggested = new Date(y, m - 1, d, 9, 0, 0)
      form.appointment_time = suggested > new Date() ? suggested : new Date()
    }
  }
})

async function search(): Promise<void> {
  const q = keyword.value.trim()
  if (!q) {
    ElMessage.warning('请输入车牌 / VIN / 品牌车型关键词')
    return
  }
  searching.value = true
  try {
    results.value = await searchVehicles(q)
    if (!results.value.length) ElMessage.info('未找到匹配车辆，可直接手动录入车辆信息')
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '车辆检索失败'))
  } finally {
    searching.value = false
  }
}

function pickVehicle(v: VehicleInfo): void {
  selectedVehicle.value = v
  form.vehicle_id = v.id
  form.vehicle_plate = v.plate_no
  form.vehicle_brand = v.brand
  form.vehicle_model = v.model_name
  form.vehicle_year = v.model_year
  results.value = []
  keyword.value = ''
}

const conflictWindow = computed<{ start: string; end: string } | null>(() => {
  if (!isAdmin.value || !form.appointment_time || !form.bay_no) return null
  const start = localIso(form.appointment_time)
  return { start, end: addMinutes(start, form.duration_minutes || 60) }
})

const conflicts = computed(() => {
  if (!conflictWindow.value || !form.bay_no) return []
  return detectBayConflicts(props.slots, {
    bay_no: form.bay_no,
    start: conflictWindow.value.start,
    end: conflictWindow.value.end,
  })
})

function validate(): string {
  if (!form.customer_name.trim()) return '请填写客户姓名'
  if (form.source === 'phone') {
    if (!form.customer_phone.trim()) return '电话建单需填写联系电话'
    if (!isValidPhone(form.customer_phone)) return '联系电话格式不正确'
    if (!form.contact_authorized) return '电话建单需确认已获得客户联系方式授权'
  } else if (form.customer_phone.trim() && !isValidPhone(form.customer_phone)) {
    return '联系电话格式不正确'
  }
  if (form.customer_phone.trim() && !form.contact_authorized) {
    return '填写联系电话需先勾选客户授权'
  }
  if (!form.vehicle_id && !form.vehicle_plate.trim() && !(form.vehicle_brand.trim() && form.vehicle_model.trim())) {
    return '请至少填写车牌，或品牌 + 车型，或选择已登记车辆'
  }
  if (isAdmin.value && !form.assigned_tech_id) return '管理员建单需选择承接店员'
  if (isAdmin.value && form.bay_no && !form.appointment_time) return '指定工位前请选择预约到店时间'
  if (conflicts.value.length) return '所选工位在该时段已有安排，请调整工位或时间'
  return ''
}

async function submit(): Promise<void> {
  const problem = validate()
  if (problem) {
    ElMessage.warning(problem)
    return
  }
  submitting.value = true
  try {
    const input: CreateWorkOrderInput = {
      customer_name: form.customer_name.trim(),
      customer_phone: form.customer_phone.trim(),
      contact_authorized: form.contact_authorized,
      contact_note: form.contact_note.trim(),
      vehicle_id: form.vehicle_id,
      vehicle_plate: form.vehicle_plate.trim(),
      vehicle_brand: form.vehicle_brand.trim(),
      vehicle_model: form.vehicle_model.trim(),
      vehicle_year: form.vehicle_year.trim(),
      note: form.note.trim(),
      appointment_time: form.appointment_time ? localIso(form.appointment_time) : null,
      duration_minutes: form.duration_minutes || 60,
      ...baySelection(isAdmin.value, form.bay_no),
      ...(isAdmin.value ? { assigned_tech_id: form.assigned_tech_id } : {}),
    }
    const res = await createWorkOrder(input)
    ElMessage.success(`工单 ${res.order_no} 已创建`)
    emit('created', res.id)
    visible.value = false
  } catch (e) {
    ElMessage.error(workOrderErrorMessage(e, '建单失败'))
  } finally {
    submitting.value = false
  }
}

const pickedLine = computed(() => (selectedVehicle.value ? vehicleSummaryLine(selectedVehicle.value) : ''))
</script>

<template>
  <el-dialog v-model="visible" title="新建工单" width="min(94vw, 560px)" align-center append-to-body class="wo-dialog">
    <el-form label-position="top" @submit.prevent>
      <el-form-item label="建单方式">
        <el-radio-group v-model="form.source">
          <el-radio-button value="walk_in">到店建单</el-radio-button>
          <el-radio-button value="phone">电话建单</el-radio-button>
        </el-radio-group>
        <p class="hint">电话建单需获得客户授权；到店建单可不填联系电话。</p>
      </el-form-item>

      <div class="grid-2">
        <el-form-item label="客户姓名（必填）">
          <el-input v-model="form.customer_name" maxlength="32" placeholder="如：张先生" />
        </el-form-item>
        <el-form-item :label="form.source === 'phone' ? '联系电话（必填）' : '联系电话'">
          <el-input v-model="form.customer_phone" maxlength="32" placeholder="手机号或固话" inputmode="tel" />
        </el-form-item>
      </div>
      <el-form-item>
        <el-checkbox v-model="form.contact_authorized">已获得客户授权，可用于本次服务联系</el-checkbox>
      </el-form-item>
      <el-form-item label="联系方式备注">
        <el-input v-model="form.contact_note" maxlength="120" placeholder="选填，如：优先微信 / 下午联系" />
      </el-form-item>

      <el-form-item label="检索已登记车辆（可选）">
        <div class="search-bar">
          <el-input v-model="keyword" placeholder="车牌 / VIN / 品牌车型" clearable @keyup.enter="search" />
          <el-button :loading="searching" @click="search">检索</el-button>
        </div>
      </el-form-item>
      <div v-if="results.length" class="results">
        <button v-for="v in results" :key="v.id" type="button" class="result" @click="pickVehicle(v)">
          <span class="r-title">{{ [v.brand, v.model_name, v.model_year].filter(Boolean).join(' ') || '未命名车辆' }}</span>
          <span class="r-sub hmi-mono">{{ v.plate_no || '无车牌' }} · {{ v.vin || '无 VIN' }}</span>
        </button>
      </div>
      <p v-if="pickedLine" class="picked">已选择：{{ pickedLine }}</p>

      <el-form-item label="车辆信息（可只填车牌，或品牌 + 车型）">
        <div class="grid-2 vehicle-fields">
          <el-input v-model="form.vehicle_plate" maxlength="16" placeholder="车牌" />
          <el-input v-model="form.vehicle_brand" maxlength="64" placeholder="品牌，如 比亚迪" />
          <el-input v-model="form.vehicle_model" maxlength="64" placeholder="车型，如 汉" />
          <el-input v-model="form.vehicle_year" maxlength="16" placeholder="年款，如 2023" />
        </div>
      </el-form-item>

      <el-form-item label="故障 / 服务描述">
        <el-input v-model="form.note" type="textarea" :rows="3" maxlength="1000" show-word-limit placeholder="客户描述的故障现象或到店诉求" />
      </el-form-item>

      <div :class="isAdmin ? 'grid-3' : 'grid-2'">
        <el-form-item label="预约到店时间">
          <el-date-picker v-model="form.appointment_time" type="datetime" format="YYYY-MM-DD HH:mm" placeholder="选填" class="full" />
        </el-form-item>
        <el-form-item label="预计时长（分钟）">
          <el-input v-model.number="form.duration_minutes" type="number" min="15" max="480" />
        </el-form-item>
        <el-form-item v-if="isAdmin" label="工位">
          <el-select v-model="form.bay_no" clearable placeholder="自动分配" class="full">
            <el-option v-for="b in bays" :key="b" :label="`工位 ${b}`" :value="b" />
          </el-select>
        </el-form-item>
      </div>
      <el-form-item v-if="isAdmin" label="承接店员（必选）">
        <el-select v-model="form.assigned_tech_id" filterable placeholder="选择承接店员" class="full">
          <el-option v-for="t in technicians" :key="t.id" :label="t.display_name || t.username" :value="t.id" />
        </el-select>
        <p v-if="!technicians.length" class="hint">当前没有可指派的店员账号，无法建单。</p>
      </el-form-item>
      <el-form-item v-else label="负责店员">
        <p class="hint">由本人负责：{{ auth.user?.display_name || auth.user?.username || '当前账号' }}</p>
      </el-form-item>

      <el-alert
        v-if="conflicts.length"
        type="error"
        :closable="false"
        show-icon
        title="工位时间冲突"
        :description="`该工位在你选择的时段已有 ${conflicts.length} 项安排，请调整工位或时间。`"
      />
    </el-form>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button class="action-confirm" type="primary" :loading="submitting" @click="submit">创建工单</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 0.7rem;
}

.grid-3 {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 0 0.7rem;
}

.full {
  inline-size: 100%;
}

.hint {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
  line-height: 1.5;
}

.vehicle-fields {
  inline-size: 100%;
  row-gap: 0.7rem;
}

.search-bar {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content;
  align-items: center;
  gap: 0.5rem;
  inline-size: 100%;
}

.results {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  margin-block-end: 0.6rem;
  max-block-size: 160px;
  overflow-y: auto;
}

.result {
  display: flex;
  flex-direction: column;
  gap: 1px;
  align-items: flex-start;
  padding: 0.45rem 0.55rem;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface-2);
  cursor: pointer;
  text-align: start;
  min-block-size: var(--hmi-target);
}

.result:hover {
  border-color: var(--hmi-accent-line);
}

.r-title {
  font-size: var(--hmi-fs-2);
  font-weight: 600;
  color: var(--hmi-text);
}

.r-sub {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.picked {
  margin-block-end: 0.6rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-ok);
}

@media (max-width: 560px) {
  .grid-2,
  .grid-3 {
    grid-template-columns: 1fr;
  }
}
</style>
