<script setup lang="ts">
import { computed } from 'vue'
import type { KbApplicability, getKbScopeOptions } from '../api/client'

const scope = defineModel<KbApplicability>({ required: true })
const props = defineProps<{ options?: Awaited<ReturnType<typeof getKbScopeOptions>> }>()
const fields = computed(() => [
  { key: 'brand', label: '品牌', values: props.options?.brands },
  { key: 'series', label: '车系', values: props.options?.series },
  { key: 'model_year', label: '年款', values: props.options?.model_years },
  { key: 'trim', label: '配置', values: props.options?.trims },
  { key: 'power_type', label: '动力形式', values: ['EV', 'PHEV', 'REEV', 'ICE'] },
] as const)
</script>

<template>
  <fieldset>
    <legend>适用车辆</legend>
    <p class="hmi-sub">留空表示不限。车辆必须匹配所有已填写条件。</p>
    <div class="scope-grid">
      <el-form-item v-for="field in fields" :key="field.key" :label="field.label">
        <el-select v-model="scope[field.key]" filterable clearable :allow-create="field.key !== 'power_type'"
          default-first-option :placeholder="field.key === 'power_type' ? '不限' : '选择或输入后回车'">
          <el-option v-for="v in field.values" :key="v" :label="v" :value="v" />
        </el-select>
      </el-form-item>
      <el-form-item label="来源版本"><el-input v-model="scope.source_version" maxlength="80" placeholder="如：手册第 3 版" /></el-form-item>
    </div>
  </fieldset>
</template>

<style scoped>
fieldset { min-inline-size: 0; border: 0; margin: 0; padding: 0; }
legend { padding: 0; font-weight: 600; }
.scope-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: 0 0.75rem; }
.scope-grid > * { min-inline-size: 0; }
</style>
