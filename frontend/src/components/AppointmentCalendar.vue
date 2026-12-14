<script setup lang="ts">
import { computed } from 'vue'
import { overlaps, type CalendarSlot } from '../api/workOrders'
import WorkOrderStatus from './WorkOrderStatus.vue'

const props = defineProps<{
  date: string
  bays: string[]
  slots: CalendarSlot[]
  loading?: boolean
}>()

const emit = defineEmits<{ pick: [slot: CalendarSlot] }>()

const hhmm = (iso: string): string => (iso ? iso.slice(11, 16) : '--:--')

interface Lane {
  id: string
  name: string
  slots: CalendarSlot[]
}

const lanes = computed<Lane[]>(() => {
  const map = new Map<string, CalendarSlot[]>()
  for (const bay of props.bays) map.set(bay, [])
  const unassignedKey = '__none__'
  map.set(unassignedKey, [])
  for (const slot of props.slots) {
    const key = slot.bay_no && map.has(slot.bay_no) ? slot.bay_no : slot.bay_no ?? unassignedKey
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(slot)
  }
  for (const arr of map.values()) arr.sort((a, b) => a.appointment_time.localeCompare(b.appointment_time))
  const list: Lane[] = props.bays.map((bay) => ({ id: bay, name: `工位 ${bay}`, slots: map.get(bay) ?? [] }))
  const extra = [...map.entries()].filter(([key]) => !props.bays.includes(key))
  for (const [key, slots] of extra) {
    list.push({ id: key, name: key === unassignedKey ? '未分派工位' : `工位 ${key}`, slots })
  }
  return list
})

const conflictIds = computed<Set<number>>(() => {
  const ids = new Set<number>()
  for (const lane of lanes.value) {
    const list = lane.slots
    for (let i = 0; i < list.length; i += 1) {
      for (let j = i + 1; j < list.length; j += 1) {
        if (overlaps(list[i].appointment_time, list[i].end_time, list[j].appointment_time, list[j].end_time)) {
          ids.add(list[i].id)
          ids.add(list[j].id)
        }
      }
    }
  }
  return ids
})

const total = computed(() => props.slots.length)
</script>

<template>
  <div v-loading="loading" class="calendar">
    <div class="cal-head">
      <span class="date hmi-mono">{{ date }}</span>
      <span class="hmi-sub">共 {{ total }} 项，{{ lanes.length }} 个工位</span>
    </div>

    <div v-if="!total && !loading" class="empty hmi-sub">当日暂无预约或工单，可新建工单。</div>

    <div v-else class="lanes">
      <section v-for="lane in lanes" :key="lane.id" class="lane">
        <header class="lane-head">
          <span class="bay">{{ lane.name }}</span>
          <span class="count hmi-mono">{{ lane.slots.length }}</span>
        </header>
        <p v-if="!lane.slots.length" class="lane-empty hmi-sub">空闲</p>
        <button
          v-for="slot in lane.slots"
          :key="slot.id"
          type="button"
          class="slot"
          :class="{ conflict: conflictIds.has(slot.id) }"
          @click="emit('pick', slot)"
        >
          <span class="slot-time hmi-mono">{{ hhmm(slot.appointment_time) }}–{{ hhmm(slot.end_time) }}</span>
          <span class="slot-label">{{ slot.customer_name || slot.order_no }}</span>
          <span class="slot-vehicle hmi-mono">{{ slot.vehicle_plate || '—' }}</span>
          <span class="slot-foot">
            <WorkOrderStatus :status="slot.status" />
            <span v-if="slot.assigned_tech_name" class="tech">{{ slot.assigned_tech_name }}</span>
          </span>
        </button>
      </section>
    </div>

    <p v-if="conflictIds.size" class="conflict-note" role="status">
      有 {{ conflictIds.size }} 项工位时间重叠，请调整工位或时间。
    </p>
  </div>
</template>

<style scoped>
.calendar {
  min-block-size: 120px;
}

.cal-head {
  display: flex;
  align-items: baseline;
  gap: 0.6rem;
  flex-wrap: wrap;
  padding-block-end: 0.5rem;
  margin-block-end: 0.5rem;
  border-block-end: 1px solid var(--hmi-line-soft);
}

.date {
  font-weight: 650;
  font-size: var(--hmi-fs-4);
}

.empty {
  padding-block: 1.2rem;
  text-align: center;
}

.lanes {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 190px), 1fr));
  gap: 0.55rem;
}

.lane {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface-2);
  padding: 0.45rem 0.5rem;
  min-inline-size: 0;
}

.lane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.4rem;
  margin-block-end: 0.35rem;
}

.bay {
  font-size: var(--hmi-fs-2);
  font-weight: 650;
  color: var(--hmi-text-2);
}

.count {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.lane-empty {
  padding-block: 0.3rem;
  font-size: var(--hmi-fs-1);
}

.slot {
  inline-size: 100%;
  display: flex;
  flex-direction: column;
  gap: 1px;
  align-items: flex-start;
  padding: 0.4rem 0.5rem;
  margin-block-end: 0.3rem;
  border: 1px solid var(--hmi-line);
  border-inline-start: 3px solid var(--hmi-accent);
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface);
  color: inherit;
  text-align: start;
  cursor: pointer;
  min-block-size: var(--hmi-target);
}

.slot:hover {
  border-color: var(--hmi-accent-line);
}

.slot.conflict {
  border-inline-start-color: var(--hmi-danger);
  background: var(--hmi-danger-soft);
}

.slot-time {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.slot-label {
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-inline-size: 100%;
}

.slot-vehicle {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.slot-foot {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  flex-wrap: wrap;
}

.tech {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.conflict-note {
  margin-block-start: 0.5rem;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-danger);
}

@media (max-width: 560px) {
  .lanes {
    grid-template-columns: 1fr;
  }
}
</style>
