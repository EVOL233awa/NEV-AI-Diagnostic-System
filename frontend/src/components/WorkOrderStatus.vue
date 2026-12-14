<script setup lang="ts">
import StatusChip from './StatusChip.vue'
import { WORK_ORDER_STATUS_META, type WorkOrderStatus } from '../api/workOrders'

withDefaults(defineProps<{ status: WorkOrderStatus; dot?: boolean }>(), { dot: true })

const meta = (status: WorkOrderStatus) => WORK_ORDER_STATUS_META[status]
</script>

<template>
  <StatusChip :label="meta(status).label" :tone="meta(status).tone" :dot="dot" />
</template>
