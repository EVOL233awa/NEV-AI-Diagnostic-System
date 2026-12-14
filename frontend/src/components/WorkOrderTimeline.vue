<script setup lang="ts">
import { computed } from 'vue'
import { fmtIso } from '../api/client'
import { eventActor, eventAt, eventText, sortTimeline, type WorkOrderEvent } from '../api/workOrders'
import type { ChipTone } from './ui-types'

const props = withDefaults(defineProps<{ events: WorkOrderEvent[]; limit?: number }>(), { limit: 0 })

const ACTION_TONE: Record<string, ChipTone> = {
  created: 'neutral',
  updated: 'neutral',
  assigned: 'info',
  scheduled: 'info',
  arrived: 'accent',
  no_show: 'danger',
  cancelled: 'danger',
  inspected: 'warn',
  customer_confirmed: 'info',
  customer_declined: 'warn',
  repair_completed: 'warn',
  completed: 'ok',
  hypothesis_updated: 'warn',
  corrected: 'info',
  reviewed: 'info',
  follow_up: 'info',
}

const items = computed(() => {
  const sorted = sortTimeline(props.events)
  return props.limit > 0 ? sorted.slice(-props.limit) : sorted
})

const toneOf = (action: string | undefined): ChipTone => (action ? ACTION_TONE[action] ?? 'neutral' : 'neutral')
</script>

<template>
  <div class="wo-timeline">
    <ol v-if="items.length" class="list">
      <li v-for="(event, i) in items" :key="event.id ?? i" class="item" :data-tone="toneOf(event.action)">
        <span class="dot" aria-hidden="true"></span>
        <div class="body">
          <div class="meta">
            <span class="actor">{{ eventActor(event) }}</span>
            <span v-if="event.created_at" class="time hmi-mono">{{ fmtIso(eventAt(event)) }}</span>
          </div>
          <p class="text">{{ eventText(event) }}</p>
        </div>
      </li>
    </ol>
    <p v-else class="empty hmi-sub">暂无时间线记录</p>
  </div>
</template>

<style scoped>
.list {
  list-style: none;
  margin: 0;
  padding: 0 0 0 0.9rem;
  border-inline-start: 1px solid var(--hmi-line);
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
}

.item {
  position: relative;
}

.dot {
  position: absolute;
  inset-inline-start: -1.22rem;
  inset-block-start: 0.35rem;
  inline-size: 9px;
  block-size: 9px;
  border-radius: 50%;
  background: var(--hmi-line-strong);
  border: 2px solid var(--hmi-bg);
}

.item[data-tone='accent'] .dot { background: var(--hmi-accent); }
.item[data-tone='info'] .dot { background: var(--hmi-info); }
.item[data-tone='warn'] .dot { background: var(--hmi-warn); }
.item[data-tone='ok'] .dot { background: var(--hmi-ok); }
.item[data-tone='danger'] .dot { background: var(--hmi-danger); }

.meta {
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.actor {
  font-size: var(--hmi-fs-2);
  font-weight: 600;
  color: var(--hmi-text-2);
}

.time {
  color: var(--hmi-text-3);
  font-size: 0.64rem;
}

.text {
  margin-block-start: 0.1rem;
  font-size: var(--hmi-fs-2);
  line-height: 1.6;
  color: var(--hmi-text-2);
  white-space: pre-wrap;
}

.empty {
  padding-block: 0.4rem;
}
</style>
