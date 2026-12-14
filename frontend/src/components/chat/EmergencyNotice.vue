<script setup lang="ts">
/**
 * 紧急求助提示卡：展示分流结论（紧急 / 待确认），四角色通用、三主题自适应。
 * 只复用全局主题令牌与语义色；不依赖颜色单独表达（有图标、状态文字与 aria）。
 * 中国大陆演示：只展示 119/120 文字，不自动拨号、定位或派车。
 */
import { computed } from 'vue'
import type { TriageResult } from '../../utils/triage'

const props = withDefaults(
  defineProps<{
    event: TriageResult & { status?: 'active' | 'clarify' | 'corrected' }
    role?: string
    busy?: boolean
  }>(),
  { role: 'owner', busy: false },
)

defineEmits<{ correct: [] }>()

const statusLabel = (status?: string, level?: string): string => {
  if (status === 'corrected') return '已更正为安全'
  if (status === 'clarify' || (!status && level === 'clarify')) return '待确认'
  return '紧急'
}

/** 店员/管理端看到求助时的角色提示（四种角色都渲染同一卡片，仅补充现场处置口径）。 */
const roleHint = computed(() => {
  if (props.role === 'staff') return '店员端：请优先协助现场人员撤离并联系救援。'
  if (props.role === 'admin') return '管理端：请优先确认现场安全，必要时转人工处置。'
  return ''
})
</script>

<template>
  <section
    class="safety"
    :data-level="props.event.level"
    :data-status="props.event.status ?? 'active'"
    role="alert"
    aria-live="assertive"
  >
    <header class="safety-head">
      <span class="safety-mark" aria-hidden="true">!</span>
      <div class="safety-headtext">
        <p class="safety-title">{{ props.event.title || '安全提示' }}</p>
        <span class="safety-status" :data-status="props.event.status ?? 'active'">
          {{ statusLabel(props.event.status, props.event.level) }}
        </span>
      </div>
    </header>

    <p v-if="props.event.message" class="safety-msg">{{ props.event.message }}</p>
    <p v-if="roleHint" class="safety-role">{{ roleHint }}</p>

    <ul v-if="props.event.advice.length" class="safety-advice">
      <li v-for="(line, i) in props.event.advice" :key="i">{{ line }}</li>
    </ul>

    <div v-if="props.event.phones.length" class="safety-phones">
      <span v-for="p in props.event.phones" :key="p.number" class="safety-phone">
        <strong>{{ p.number }}</strong>
        <span>{{ p.label }}</span>
      </span>
      <p class="safety-note">中国大陆演示：请自行拨打以上号码，系统不会自动拨号、定位或派车。</p>
    </div>

    <div v-if="props.event.status !== 'corrected'" class="safety-actions">
      <el-button
        size="small"
        type="danger"
        plain
        :disabled="props.busy"
        @click="$emit('correct')"
      >
        不是紧急情况 / 我已安全
      </el-button>
    </div>

    <p class="safety-disclaimer">安全提示不替代专业判断；未命中不代表安全。</p>
  </section>
</template>

<style scoped>
.safety {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.75rem 0.9rem;
  border-radius: var(--hmi-radius);
  border: 1px solid var(--hmi-danger-soft);
  border-inline-start: 4px solid var(--hmi-danger);
  background: var(--hmi-danger-soft);
  color: var(--hmi-text);
  max-inline-size: 100%;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.safety[data-level='clarify'] {
  border-inline-start-color: var(--hmi-warn);
  border-color: var(--hmi-warn-soft);
  background: var(--hmi-warn-soft);
}

.safety[data-status='corrected'] {
  border-inline-start-color: var(--hmi-line-strong);
  border-color: var(--hmi-line-soft);
  background: var(--hmi-surface);
  opacity: 0.9;
}

.safety-head {
  display: flex;
  align-items: flex-start;
  gap: 0.55rem;
}

.safety-mark {
  flex: none;
  inline-size: 22px;
  block-size: 22px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  color: var(--hmi-on-accent);
  background: var(--hmi-danger);
}

.safety[data-level='clarify'] .safety-mark {
  background: var(--hmi-warn);
  color: var(--hmi-bg-deep);
}

.safety-headtext {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
  min-inline-size: 0;
}

.safety-title {
  font-size: var(--hmi-fs-4);
  font-weight: 700;
  line-height: 1.4;
}

.safety-status {
  font-size: var(--hmi-fs-1);
  font-weight: 600;
  padding: 0.05rem 0.45rem;
  border-radius: 999px;
  border: 1px solid currentColor;
  color: var(--hmi-danger);
}

.safety-status[data-status='clarify'] {
  color: var(--hmi-warn);
}

.safety-status[data-status='corrected'] {
  color: var(--hmi-text-3);
}

.safety-msg {
  margin: 0;
  font-size: var(--hmi-fs-3);
  line-height: 1.6;
}

.safety-role {
  margin: 0;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.safety-advice {
  margin: 0;
  padding-inline-start: 1.1rem;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.safety-phones {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem 0.8rem;
  padding: 0.45rem 0.6rem;
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface);
  border: 1px solid var(--hmi-line-soft);
}

.safety-phone {
  display: inline-flex;
  align-items: baseline;
  gap: 0.3rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.safety-phone strong {
  font-size: var(--hmi-fs-4);
  color: var(--hmi-danger);
  letter-spacing: 0.04em;
}

.safety[data-level='clarify'] .safety-phone strong {
  color: var(--hmi-warn);
}

.safety-note {
  inline-size: 100%;
  margin: 0;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.safety-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}

.safety-disclaimer {
  margin: 0;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

@media (max-width: 520px) {
  .safety {
    padding: 0.65rem 0.7rem;
  }

  .safety-title {
    font-size: var(--hmi-fs-3);
  }
}
</style>
