<script setup lang="ts">
/**
 * 服务就绪状态卡（挂载于 superadmin 配置页）。
 *
 * 只消费 /api/health/readiness 的状态标签：存活、数据库、外部配置（未实测）、备份。
 * 接口与组件都不展示路径、URL、密钥或任何配置值；三套主题统一走 --hmi-* 令牌，
 * 五档宽度由 auto-fit 网格自适应（360/390/768/1024/1440）。
 */
import { computed, onMounted, ref } from 'vue'
import { http } from '../api/client'
import StatusChip from './StatusChip.vue'
import type { ChipTone } from './ui-types'

interface ExternalFlags {
  main_model: boolean
  web_search: boolean
  asr: boolean
  embedding: boolean
  rerank: boolean
}

interface BackupStatus {
  available: boolean
  last_status: string
  last_at: string | null
  last_age_seconds: number | null
  managed_count: number
  scheduled: boolean
  retention_keep: number
}

interface ReadinessResp {
  time: string
  liveness: { alive: boolean }
  database: { ready: boolean }
  external: { tested: boolean; configured: ExternalFlags }
  backup: BackupStatus
}

type LoadError = 'forbidden' | 'failed' | null

const loading = ref(false)
const error = ref<LoadError>(null)
const data = ref<ReadinessResp | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const resp = await http.get<ReadinessResp>('/api/health/readiness', { timeout: 8000 })
    data.value = resp.data
  } catch (err: unknown) {
    const status = (err as { response?: { status?: number } }).response?.status
    error.value = status === 401 || status === 403 ? 'forbidden' : 'failed'
    data.value = null
  } finally {
    loading.value = false
  }
}

onMounted(load)

const hasData = computed(() => data.value !== null)
const alive = computed(() => data.value?.liveness.alive === true)
const dbReady = computed(() => data.value?.database.ready === true)
const externalTested = computed(() => data.value?.external.tested === true)
const backup = computed<BackupStatus | null>(() => data.value?.backup ?? null)
const lastChecked = computed(() => formatTime(data.value?.time ?? null))

const externalItems = computed(() => {
  const configured = data.value?.external.configured
  if (!configured) return []
  return [
    { key: 'main_model', label: '主模型', ok: configured.main_model },
    { key: 'web_search', label: '联网检索', ok: configured.web_search },
    { key: 'asr', label: '语音识别', ok: configured.asr },
    { key: 'embedding', label: '向量嵌入', ok: configured.embedding },
    { key: 'rerank', label: '重排', ok: configured.rerank },
  ]
})

const backupChip = computed<{ label: string; tone: ChipTone }>(() => {
  const item = backup.value
  if (!item || item.available === false) return { label: '状态不可用', tone: 'danger' }
  switch (item.last_status) {
    case 'ok':
      return { label: '最近成功', tone: 'ok' }
    case 'none':
      return { label: '尚无备份', tone: 'neutral' }
    case 'error':
      return { label: '最近失败', tone: 'danger' }
    default:
      return { label: '状态未知', tone: 'warn' }
  }
})

const backupDetails = computed(() => {
  const item = backup.value
  if (!item) return []
  return [
    { label: '受管快照', value: `${item.managed_count} 份` },
    { label: '定时备份', value: item.scheduled ? '已开启' : '未开启（默认）' },
    {
      label: '保留策略',
      value: item.retention_keep > 0 ? `保留最近 ${item.retention_keep} 份` : '不自动清理历史',
    },
    { label: '最近备份', value: backupLastLabel(item) },
  ]
})

function backupLastLabel(item: BackupStatus): string {
  if (!item.last_at) return '无记录'
  const age = formatAge(item.last_age_seconds)
  return age ? `${formatTime(item.last_at)}（${age}）` : formatTime(item.last_at)
}

function formatTime(value: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function formatAge(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return ''
  if (seconds < 60) return '刚刚'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  return `${Math.floor(seconds / 86400)} 天前`
}
</script>

<template>
  <section class="readiness" aria-labelledby="readiness-title" :aria-busy="loading">
    <div class="readiness__head">
      <div>
        <h3 id="readiness-title" class="readiness__title">服务就绪状态</h3>
        <p class="hint">区分存活、数据库、外部配置与备份；仅展示状态，不显示路径或配置值。</p>
      </div>
      <el-button size="small" :loading="loading" @click="load">刷新</el-button>
    </div>

    <p v-if="error" class="state state--error" role="alert">
      {{ error === 'forbidden' ? '需要超级管理员权限才能查看服务状态。' : '暂时无法获取服务状态，请稍后重试。' }}
    </p>
    <p v-else-if="!hasData && loading" class="state">正在获取状态…</p>

    <div v-else-if="hasData" class="grid">
      <article class="card">
        <h4 class="card__title">服务存活</h4>
        <StatusChip :label="alive ? '运行中' : '未响应'" :tone="alive ? 'ok' : 'danger'" dot />
        <p class="desc">进程可正常响应健康请求。</p>
      </article>

      <article class="card">
        <h4 class="card__title">数据库就绪</h4>
        <StatusChip :label="dbReady ? '就绪' : '未就绪'" :tone="dbReady ? 'ok' : 'danger'" dot />
        <p class="desc">主库可执行只读查询；不返回库位置。</p>
      </article>

      <article class="card">
        <h4 class="card__title">外部配置</h4>
        <StatusChip :label="externalTested ? '已实测' : '未实测'" :tone="externalTested ? 'ok' : 'warn'" dot />
        <p class="desc">仅表示配置项已填写，本页不做真实连通性测试。</p>
        <ul class="flags">
          <li v-for="item in externalItems" :key="item.key" class="flag">
            <span class="flag__label">{{ item.label }}</span>
            <span class="flag__value" :class="item.ok ? 'is-on' : 'is-off'">
              <span class="flag__dot" aria-hidden="true"></span>{{ item.ok ? '已配置' : '未配置' }}
            </span>
          </li>
        </ul>
      </article>

      <article class="card">
        <h4 class="card__title">备份</h4>
        <StatusChip :label="backupChip.label" :tone="backupChip.tone" dot />
        <ul class="meta">
          <li v-for="item in backupDetails" :key="item.label">
            <span>{{ item.label }}</span><span class="meta__value">{{ item.value }}</span>
          </li>
        </ul>
      </article>
    </div>

    <p v-if="hasData && lastChecked !== '—'" class="checked">状态时间：{{ lastChecked }}</p>
  </section>
</template>

<style scoped>
.readiness {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 0.95rem 1rem;
  background: var(--hmi-surface);
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius-lg);
  box-shadow: var(--hmi-shadow-1);
}

.readiness__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.readiness__title {
  margin: 0;
  font-size: var(--hmi-fs-5);
  font-weight: 650;
  color: var(--hmi-text);
  line-height: var(--hmi-lh-tight);
}

.hint {
  margin: 0.2rem 0 0;
  max-inline-size: 62ch;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-2);
}

.grid {
  display: grid;
  gap: var(--hmi-gap-3);
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 210px), 1fr));
}

.card {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  min-inline-size: 0;
  padding: 0.8rem 0.9rem;
  background: linear-gradient(160deg, rgba(255, 255, 255, 0.022), transparent 55%), var(--hmi-surface-2);
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
}

.card__title {
  margin: 0;
  font-size: var(--hmi-fs-3);
  font-weight: 650;
  color: var(--hmi-text-2);
}

.desc {
  margin: 0;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
  line-height: var(--hmi-lh);
}

.flags,
.meta {
  margin: 0.1rem 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}

.flag,
.meta li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.flag__label {
  min-inline-size: 0;
}

.flag__value {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  flex: none;
  font-weight: 550;
}

.flag__dot {
  inline-size: 6px;
  block-size: 6px;
  border-radius: 50%;
  background: currentColor;
}

.flag__value.is-on {
  color: var(--hmi-ok);
}

.flag__value.is-off {
  color: var(--hmi-text-3);
}

.meta__value {
  color: var(--hmi-text);
  font-variant-numeric: tabular-nums;
  text-align: end;
}

.state {
  margin: 0;
  padding: 0.6rem 0.75rem;
  border: 1px dashed var(--hmi-line);
  border-radius: var(--hmi-radius);
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-2);
}

.state--error {
  color: var(--hmi-danger);
  border-color: var(--hmi-danger-soft);
  background: var(--hmi-danger-soft);
}

.checked {
  margin: 0;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
  font-variant-numeric: tabular-nums;
}

@media (max-width: 480px) {
  .readiness {
    padding: 0.8rem;
  }

  .readiness__head {
    flex-direction: column;
    align-items: stretch;
  }
}

@media (prefers-reduced-motion: reduce) {
  .readiness {
    scroll-behavior: auto;
  }
}
</style>
