<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import {
  DIAG_STAGE_LABEL,
  fetchDiagDetail,
  fetchDiagOverview,
  fmtIso,
  listDiagSessions,
  type DiagDetail,
  type DiagOverview,
  type DiagSessionRow,
  type DiagTrace,
} from '../api/client'
import DataTable from '../components/DataTable.vue'
import EmptyState from '../components/EmptyState.vue'
import PageHeader from '../components/layout/PageHeader.vue'
import SeverityBadge from '../components/SeverityBadge.vue'
import StageTimeline from '../components/StageTimeline.vue'
import StatCard from '../components/StatCard.vue'
import StatusChip from '../components/StatusChip.vue'
import type { ChipTone, TableColumn } from '../components/ui-types'

interface DiagPayload {
  severity?: string
  summary?: string
  hypotheses?: { title?: string; evidence_ids?: string[] }[]
  steps?: string[]
  pending_checks?: string[]
}

// 后端 2.3.0 起会话行/详情带 outcome；类型未在本视图所在文件外扩展，这里做局部收窄。
type DiagRow = DiagSessionRow & { outcome?: string }
const OUTCOME_LABEL: Record<string, string> = {
  preliminary: '初步结论',
  needs_visit: '待进店确认',
  insufficient: '证据不足',
  incomplete: '未完成',
  reviewed: '已复核',
  legacy: '历史结论',
}

function outcomeTone(outcome: string): ChipTone {
  if (outcome === 'reviewed' || outcome === 'preliminary') return 'ok'
  if (outcome === 'needs_visit') return 'warn'
  if (outcome === 'incomplete') return 'danger'
  // insufficient / legacy / 未知：中性，避免把弱证据包装成确定结论
  return 'neutral'
}

const rows = ref<DiagRow[]>([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const PAGE_SIZE = 20
const overview = ref<DiagOverview | null>(null)

const filters = reactive({ q: '', severity: '', stage: '', status: '' })

const drawerVisible = ref(false)
const detailLoading = ref(false)
const detail = ref<DiagDetail | null>(null)
const detailTab = ref<'chat' | 'evidence' | 'map'>('chat')
const activeId = ref<number | null>(null)

// 宽屏常驻右侧质控概览，窄屏仍走抽屉。
// 阈值按表格最小总宽 826px 反推：窗口宽于 1440px 时左栏才放得下七列，否则固定操作列会压住数据列
const wideQuery = window.matchMedia('(min-width: 1440px)')
const isWide = ref(wideQuery.matches)
function onWideChange(event: MediaQueryListEvent): void {
  isWide.value = event.matches
}
wideQuery.addEventListener('change', onWideChange)

const columns: TableColumn[] = [
  { key: 'updated', label: '更新', width: 104 },
  { key: 'title', label: '会话', minWidth: 170, primary: true },
  { key: 'vehicle', label: '车辆', minWidth: 140 },
  { key: 'stage', label: '阶段', width: 132 },
  { key: 'severity', label: '严重度', width: 116 },
  { key: 'counts', label: '消息 / 证据', width: 84, align: 'right' },
]

const tableRows = computed<Record<string, unknown>[]>(() =>
  rows.value.map((row) => ({
    id: row.id,
    updated: fmtIso(row.updated_at).slice(5),
    title: row.title,
    owner: row.owner.username,
    vehicle: vehicleLabel(row),
    vehicle_name: vehicleName(row),
    vehicle_plate: row.vehicle?.plate_no ?? '',
    stage: row.stage,
    stage_inferred: row.stage_inferred,
    severity: row.severity,
    outcome: row.outcome ?? '',
    counts: `${row.message_count} / ${row.evidence_count}`,
    raw: row,
  })),
)

const percent = (value: number): string => `${Math.round(value * 100)}%`

const stageTrail = computed(() => {
  const info = detail.value?.session
  if (!info) return []
  if (info.stage_history.length) return info.stage_history
  return [{ stage: info.stage, at: '' }]
})

const detailVehicleName = computed(() => {
  const vehicle = detail.value?.vehicle
  if (!vehicle) return ''
  return [vehicle.brand, vehicle.model_name, vehicle.model_year].filter(Boolean).join(' ') || `车辆 #${vehicle.id}`
})

const detailMileage = computed(() => {
  const mileage = detail.value?.vehicle?.mileage
  return mileage != null ? `${mileage.toLocaleString()} km` : '未记录'
})

// 会话当前可用结论的 outcome（后端已剔除工具耗尽未出结论者）
const sessionOutcome = computed<string>(() => {
  const info = detail.value?.session as Record<string, unknown> | undefined
  return typeof info?.outcome === 'string' ? info.outcome : ''
})

// 经后端校验的证据索引：message_id|title → 真实命中（仅含落库并映射到的证据）。
// 模型自带的编号（如臆造 E999、纯网页）若未通过后端校验，则不在此索引里，
// 视图据此把它们标为「无效引用/仅网页待确认」，不伪装成已知原因。
interface EvidenceEntry {
  keys: string[]
  linked: boolean
  webOnly: boolean
}
const evidenceIndex = computed<Map<string, EvidenceEntry>>(() => {
  const index = new Map<string, EvidenceEntry>()
  const data = detail.value
  if (!data) return index
  for (const item of data.evidence_map) {
    const webOnly = Boolean((item as unknown as { web_only?: boolean }).web_only)
    index.set(`${item.message_id}|${item.title}`, {
      keys: item.evidence.map((trace) => trace.evidence_key),
      linked: item.linked,
      webOnly,
    })
  }
  return index
})

function evidenceKeys(messageId: number, title: string | undefined): string[] {
  return evidenceIndex.value.get(`${messageId}|${title ?? ''}`)?.keys ?? []
}

function evidenceNote(messageId: number, title: string | undefined): string {
  const entry = evidenceIndex.value.get(`${messageId}|${title ?? ''}`)
  if (entry?.webOnly) return '仅网页证据·待确认'
  return '无效引用（未关联证据）'
}

function mapEvidenceNote(linked: boolean, webOnly: boolean): string {
  if (linked) return ''
  return webOnly ? '仅网页证据，待人工确认（不计入关联）' : '未关联有效知识库证据（不自造原因）'
}

function mapWebOnly(item: DiagDetail['evidence_map'][number]): boolean {
  return Boolean((item as unknown as { web_only?: boolean }).web_only)
}

function stageStep(stage: string): number {
  return { intake: 1, hypothesis: 2, verification: 3, conclusion: 4 }[stage] ?? 1
}

function asDiag(value: Record<string, unknown> | null): DiagPayload {
  return (value ?? {}) as DiagPayload
}

function vehicleName(row: DiagSessionRow): string {
  if (!row.vehicle) return '未关联车辆'
  return [row.vehicle.brand, row.vehicle.model_name].filter(Boolean).join(' ') || `车辆 #${row.vehicle.id}`
}

function vehicleLabel(row: DiagSessionRow): string {
  if (!row.vehicle) return '未关联车辆'
  return [row.vehicle.brand, row.vehicle.model_name, row.vehicle.plate_no].filter(Boolean).join(' ') || `车辆 #${row.vehicle.id}`
}

function stageTone(stage: string): ChipTone {
  if (stage === 'conclusion') return 'ok'
  if (stage === 'verification') return 'accent'
  if (stage === 'hypothesis') return 'warn'
  return 'neutral'
}

function traceTitle(trace: DiagTrace): string {
  return trace.title || trace.domain || (trace.kind === 'kb' ? '知识库' : '网页结果')
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const body = await listDiagSessions({
      q: filters.q.trim() || undefined,
      severity: filters.severity || undefined,
      stage: filters.stage || undefined,
      status: filters.status || undefined,
      limit: PAGE_SIZE,
      offset: (page.value - 1) * PAGE_SIZE,
    })
    rows.value = body.items
    total.value = body.total
  } catch (e) {
    ElMessage.error(extractError(e))
  } finally {
    loading.value = false
  }
}

async function loadOverview(): Promise<void> {
  try {
    overview.value = await fetchDiagOverview()
  } catch (e) {
    ElMessage.error(extractError(e))
  }
}

function search(): void {
  page.value = 1
  void load()
}

function reset(): void {
  Object.assign(filters, { q: '', severity: '', stage: '', status: '' })
  search()
}

function onPage(value: number): void {
  page.value = value
  void load()
}

let selectSeq = 0

async function selectRow(row: Record<string, unknown>): Promise<void> {
  const source = row.raw as DiagSessionRow | undefined
  if (!source) return
  const seq = ++selectSeq
  activeId.value = source.id
  detailLoading.value = true
  detailTab.value = 'chat'
  detail.value = null
  try {
    const data = await fetchDiagDetail(source.id)
    // 快速切换会话时，晚到的旧响应不能覆盖当前选中项
    if (seq !== selectSeq) return
    detail.value = data
  } catch (e) {
    if (seq !== selectSeq) return
    ElMessage.error(extractError(e))
  } finally {
    if (seq === selectSeq) detailLoading.value = false
  }
}

function onRowClick(row: Record<string, unknown>): void {
  if (isWide.value) {
    void selectRow(row)
    return
  }
  void openDetail(row)
}

async function openDetail(row: Record<string, unknown>): Promise<void> {
  drawerVisible.value = true
  await selectRow(row)
}

function extractError(e: unknown): string {
  const resp = (e as { response?: { data?: { detail?: string } } }).response
  return resp?.data?.detail ?? '操作失败'
}

onMounted(() => {
  void load()
  void loadOverview()
})

onBeforeUnmount(() => {
  wideQuery.removeEventListener('change', onWideChange)
})
</script>

<template>
  <div class="page">
    <PageHeader title="诊断质控" subtitle="阶段时间线 · 假设↔证据映射 · 车主授权后才展示原文">
      <template #actions>
        <el-button :icon="Refresh" @click="load()">刷新</el-button>
      </template>
    </PageHeader>

    <div v-if="overview" class="hmi-grid hmi-grid--stats diag-kpis">
      <StatCard label="今日会话" :value="overview.today_sessions" tone="accent" hint="今日新建诊断" />
      <StatCard label="进行中" :value="overview.active_sessions" tone="info" hint="未结束会话" />
      <StatCard label="已出结论" :value="overview.conclusion_sessions" tone="ok" hint="结构化诊断" />
      <StatCard label="结论覆盖率" :value="percent(overview.conclusion_rate)" tone="ok" hint="已出结论 / 总会话" />
      <StatCard label="假设关联证据" :value="percent(overview.evidence_link_rate)" tone="warn" hint="带证据编号的假设" />
      <StatCard label="证据条目" :value="overview.evidence_total" tone="default" hint="知识库 + 网页命中" />
    </div>

    <section class="filters hmi-card">
      <el-input v-model="filters.q" placeholder="车牌 / VIN / 车主 / 会话标题" clearable class="q" aria-label="搜索诊断会话" @keyup.enter="search" />
      <el-select v-model="filters.severity" placeholder="严重度" clearable class="sel" aria-label="按严重度筛选">
        <el-option label="红色" value="red" />
        <el-option label="黄色" value="yellow" />
        <el-option label="绿色" value="green" />
      </el-select>
      <el-select v-model="filters.stage" placeholder="阶段" clearable class="sel" aria-label="按阶段筛选">
        <el-option v-for="(label, value) in DIAG_STAGE_LABEL" :key="value" :label="label" :value="value" />
      </el-select>
      <el-select v-model="filters.status" placeholder="状态" clearable class="sel" aria-label="按会话状态筛选">
        <el-option label="进行中" value="active" />
        <el-option label="已结束" value="closed" />
      </el-select>
      <el-button type="primary" @click="search">筛选</el-button>
      <el-button @click="reset">重置</el-button>
    </section>

    <div class="v2-split">
      <DataTable
        :rows="tableRows"
        :columns="columns"
        :loading="loading"
        :active-row-key="activeId"
        :action-width="64"
        empty-text="没有符合条件的诊断会话"
        mobile-title-key="title"
        @row-click="onRowClick"
      >
        <template #cell-updated="{ row }">
          <span class="hmi-mono small">{{ row.updated }}</span>
        </template>
        <template #cell-title="{ row }">
          <div class="session-cell">
            <strong>{{ row.title }}</strong>
            <span class="hmi-sub">{{ row.owner || '—' }}</span>
          </div>
        </template>
        <template #cell-vehicle="{ row }">
          <div class="session-cell">
            <strong>{{ row.vehicle_name }}</strong>
            <span v-if="row.vehicle_plate" class="hmi-sub hmi-mono">{{ row.vehicle_plate }}</span>
          </div>
        </template>
        <template #cell-stage="{ row }">
          <div class="stage-cell">
            <span class="v2-stage" :data-step="stageStep(String(row.stage))">
              <i></i><i></i><i></i><i></i>
              <em>{{ DIAG_STAGE_LABEL[String(row.stage)] ?? String(row.stage) }}</em>
            </span>
            <span v-if="row.stage_inferred" class="inferred">推断</span>
          </div>
        </template>
        <template #cell-severity="{ row }">
          <div class="sev-cell">
            <SeverityBadge v-if="row.severity" :severity="String(row.severity)" />
            <span v-else class="muted">—</span>
            <StatusChip
              v-if="row.outcome && row.outcome !== 'legacy'"
              :label="OUTCOME_LABEL[String(row.outcome)] ?? String(row.outcome)"
              :tone="outcomeTone(String(row.outcome))"
            />
          </div>
        </template>
        <template #cell-counts="{ row }">
          <span class="hmi-mono">{{ row.counts }}</span>
        </template>
        <template #actions="{ row }">
          <el-button size="small" text type="primary" @click.stop="openDetail(row)">质控</el-button>
        </template>
      </DataTable>

      <aside v-loading="detailLoading" class="v2-detail" :aria-busy="detailLoading">
        <template v-if="detail">
          <header class="v2-detail__head">
            <div>
              <b>{{ detail.session.title }}</b>
              <small class="hmi-mono">会话 #{{ detail.session.id }} · {{ detail.owner.username || '—' }}</small>
            </div>
            <StatusChip
              v-if="sessionOutcome"
              :label="OUTCOME_LABEL[sessionOutcome] ?? sessionOutcome"
              :tone="outcomeTone(sessionOutcome)"
            />
            <StatusChip
              :label="detail.session.status === 'active' ? '进行中' : '已结束'"
              :tone="detail.session.status === 'active' ? 'accent' : 'neutral'"
              dot
            />
          </header>

          <div class="v2-detail__body">
            <p v-if="!detail.raw_included" class="v2-note">
              车主未授权查看原文：对话与检索词已脱敏，阶段、证据与关联仍可质控。
            </p>

            <section v-if="detail.vehicle" class="v2-block">
              <h3>车辆</h3>
              <dl class="v2-kv">
                <div class="span">
                  <dt>车型</dt>
                  <dd>{{ detailVehicleName }}</dd>
                </div>
                <div>
                  <dt>车牌</dt>
                  <dd class="hmi-mono">{{ detail.vehicle.plate_no || '无车牌' }}</dd>
                </div>
                <div>
                  <dt>里程</dt>
                  <dd class="hmi-mono">{{ detailMileage }}</dd>
                </div>
              </dl>
            </section>

            <section class="v2-block">
              <h3>阶段时间线</h3>
              <ol class="v2-timeline">
                <li v-for="(item, index) in stageTrail" :key="`${item.stage}-${index}`" :class="{ current: index === stageTrail.length - 1 }">
                  <b>{{ DIAG_STAGE_LABEL[item.stage] ?? item.stage }}</b>
                  <time class="hmi-mono">{{ item.at ? fmtIso(item.at) : '—' }}</time>
                </li>
              </ol>
              <p v-if="detail.session.stage_inferred" class="v2-hint">阶段由消息形状推断</p>
            </section>

            <section class="v2-block">
              <h3>证据链（{{ detail.traces.length }}）</h3>
              <EmptyState v-if="detail.traces.length === 0" title="本轮没有检索证据" compact />
              <ul v-else class="v2-evidence">
                <li v-for="trace in detail.traces" :key="trace.id">
                  <span class="src">{{ trace.kind === 'kb' ? '知识库' : '网页' }}</span>
                  <b :title="traceTitle(trace)">{{ traceTitle(trace) }}</b>
                  <span class="conf hmi-mono">{{ trace.score.toFixed(2) }}</span>
                </li>
              </ul>
            </section>
          </div>

          <footer class="v2-detail__foot">
            <el-button size="small" @click="drawerVisible = true">查看完整详情</el-button>
          </footer>
        </template>
        <EmptyState v-else-if="!detailLoading" title="选择左侧会话查看质控概览" compact />
      </aside>
    </div>

    <el-pagination
      v-if="total > PAGE_SIZE"
      class="pager"
      layout="total, prev, pager, next"
      :page-size="PAGE_SIZE"
      :total="total"
      :current-page="page"
      @current-change="onPage"
    />

    <el-drawer v-model="drawerVisible" title="诊断质控详情" size="min(96vw, 780px)">
      <div v-loading="detailLoading" class="detail">
        <template v-if="detail">
          <el-alert
            v-if="!detail.raw_included"
            type="warning"
            :closable="false"
            show-icon
            title="车主未授权查看原文"
            description="对话内容与检索词已脱敏；阶段、严重度摘要、知识库标题/章节与证据关联仍可用于质控。"
          />
          <el-alert
            v-else
            type="success"
            :closable="false"
            show-icon
            title="车主已授权查看原文"
            description="本次查看已记入审计日志。"
          />

          <section class="detail-head">
            <div>
              <h3>{{ detail.session.title }}</h3>
              <p class="hmi-sub">
                车主 {{ detail.owner.username || '—' }} · {{ detail.session.status === 'active' ? '进行中' : '已结束' }}
                · 创建 {{ fmtIso(detail.session.created_at) }} · 更新 {{ fmtIso(detail.session.updated_at) }}
              </p>
              <p v-if="detail.vehicle" class="hmi-sub">
                {{ [detail.vehicle.brand, detail.vehicle.model_name, detail.vehicle.model_year].filter(Boolean).join(' ') }}
                · {{ detail.vehicle.plate_no || '无车牌' }}
                · {{ detail.vehicle.mileage != null ? `${detail.vehicle.mileage.toLocaleString()} km` : '里程未记录' }}
              </p>
            </div>
            <div class="head-tags">
              <StatusChip v-if="detail.session.stage" :label="DIAG_STAGE_LABEL[detail.session.stage]" :tone="stageTone(detail.session.stage)" />
              <StatusChip v-if="sessionOutcome" :label="OUTCOME_LABEL[sessionOutcome] ?? sessionOutcome" :tone="outcomeTone(sessionOutcome)" />
              <StatusChip :label="`证据 ${detail.traces.length}`" tone="info" />
              <StatusChip :label="`假设 ${detail.counts.linked_hypotheses}/${detail.counts.hypotheses}`" tone="neutral" />
            </div>
          </section>

          <StageTimeline :history="stageTrail" :inferred="detail.session.stage_inferred" />

          <el-tabs v-model="detailTab">
            <el-tab-pane label="对话" name="chat">
              <EmptyState v-if="detail.messages.length === 0" title="没有对话内容" compact />
              <div v-else class="chat-list">
                <article v-for="message in detail.messages" :key="message.id" class="chat-row">
                  <header class="chat-head">
                    <StatusChip :label="message.role === 'user' ? '车主' : 'AI 诊断'" :tone="message.role === 'user' ? 'neutral' : 'accent'" />
                    <span class="hmi-sub">{{ fmtIso(message.created_at) }}</span>
                  </header>
                  <p class="chat-text">{{ message.content }}</p>
                  <div v-if="message.diag" class="diag-box">
                    <div class="diag-line">
                      <SeverityBadge v-if="asDiag(message.diag).severity" :severity="asDiag(message.diag).severity ?? ''" />
                      <span>{{ asDiag(message.diag).summary }}</span>
                    </div>
                    <ul v-if="asDiag(message.diag).hypotheses?.length" class="diag-list">
                      <li v-for="(h, i) in asDiag(message.diag).hypotheses" :key="i">
                        {{ h.title }}
                        <template v-if="h.evidence_ids?.length">
                          <span v-if="evidenceKeys(message.id, h.title).length" class="keys">
                            <span v-for="key in evidenceKeys(message.id, h.title)" :key="key" class="key hmi-mono">{{ key }}</span>
                          </span>
                          <span v-else class="unlinked">{{ evidenceNote(message.id, h.title) }}</span>
                        </template>
                        <span v-else class="unlinked">未关联证据</span>
                      </li>
                    </ul>
                    <p v-if="asDiag(message.diag).pending_checks?.length" class="pending">
                      待确认：{{ asDiag(message.diag).pending_checks?.join('；') }}
                    </p>
                  </div>
                </article>
              </div>
            </el-tab-pane>

            <el-tab-pane :label="`证据链（${detail.traces.length}）`" name="evidence">
              <EmptyState v-if="detail.traces.length === 0" title="本轮没有检索证据" compact />
              <div v-else class="evidence-list">
                <article v-for="trace in detail.traces" :key="trace.id" class="evidence-row">
                  <div class="evidence-top">
                    <span class="key hmi-mono">{{ trace.evidence_key }}</span>
                    <StatusChip :label="trace.kind === 'kb' ? '知识库' : '网页'" :tone="trace.kind === 'kb' ? 'info' : 'neutral'" />
                    <span class="evidence-title">{{ traceTitle(trace) }}</span>
                    <span class="score hmi-mono">{{ trace.score.toFixed(3) }}</span>
                  </div>
                  <p v-if="trace.section_path" class="hmi-sub">{{ trace.section_path }}</p>
                  <p class="evidence-query">{{ trace.query }}</p>
                  <p v-if="trace.snippet" class="evidence-snippet">{{ trace.snippet }}</p>
                </article>
              </div>
            </el-tab-pane>

            <el-tab-pane :label="`假设映射（${detail.counts.linked_hypotheses}/${detail.counts.hypotheses}）`" name="map">
              <EmptyState v-if="detail.evidence_map.length === 0" title="还没有结构化诊断假设" compact />
              <div v-for="(item, i) in detail.evidence_map" :key="i" class="map-row">
                <div class="map-title">
                  <StatusChip :label="item.linked ? '已关联' : '未关联'" :tone="item.linked ? 'ok' : 'neutral'" />
                  <span>{{ item.title || '（未命名假设）' }}</span>
                </div>
                <div class="map-evidence">
                  <span v-for="trace in item.evidence" :key="trace.id" class="map-chip">
                    <b class="hmi-mono">{{ trace.evidence_key }}</b> {{ traceTitle(trace) }}
                  </span>
                  <span v-if="!item.linked" class="muted">{{ mapEvidenceNote(item.linked, mapWebOnly(item)) }}</span>
                </div>
              </div>
            </el-tab-pane>
          </el-tabs>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.filters {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  padding: 0.7rem 0.8rem;
}

.q {
  inline-size: min(100%, 280px);
}

.sel {
  inline-size: 118px;
}

.small {
  font-size: var(--hmi-fs-1);
}

/* 严重度 + 结论状态纵向堆叠：单一窄列内展示两个语义标签，全部复用主题令牌 */
.sev-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}

.session-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.session-cell strong {
  font-weight: 600;
}

.stage-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
}

.inferred {
  color: var(--hmi-text-3);
  font-size: 0.62rem;
  white-space: nowrap;
}

.muted {
  color: var(--hmi-text-3);
}

.pager {
  margin-block-start: 0.7rem;
  justify-content: flex-end;
}

.detail {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  min-block-size: 200px;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.7rem;
  flex-wrap: wrap;
}

.detail-head h3 {
  font-size: 1rem;
  font-weight: 650;
}

.head-tags {
  display: flex;
  gap: 0.3rem;
  flex-wrap: wrap;
}

.chat-list,
.evidence-list {
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}

.chat-row {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius);
  padding: 0.6rem 0.7rem;
  background: var(--hmi-surface);
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}

.chat-text {
  white-space: pre-wrap;
  margin-block: 0.4rem;
  font-size: var(--hmi-fs-2);
  line-height: 1.65;
  color: var(--hmi-text-2);
}

.diag-box {
  border-block-start: 1px dashed var(--hmi-line);
  padding-block-start: 0.45rem;
}

.diag-line {
  display: flex;
  gap: 0.4rem;
  align-items: center;
  font-size: var(--hmi-fs-2);
  flex-wrap: wrap;
}

.diag-list {
  margin: 0.35rem 0 0;
  padding-inline-start: 1.1rem;
  font-size: var(--hmi-fs-2);
  line-height: 1.6;
  color: var(--hmi-text-2);
}

.keys {
  display: inline-flex;
  gap: 0.2rem;
  margin-inline-start: 0.35rem;
}

.key {
  color: var(--hmi-accent);
  font-size: var(--hmi-fs-1);
}

.unlinked {
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
  margin-inline-start: 0.35rem;
}

.pending {
  margin-block-start: 0.3rem;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
}

.evidence-row {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius);
  padding: 0.55rem 0.65rem;
  background: var(--hmi-surface);
}

.evidence-top {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
}

.evidence-title {
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text);
}

.score {
  margin-inline-start: auto;
  color: var(--hmi-text-3);
  font-size: var(--hmi-fs-1);
}

.evidence-query {
  margin-block-start: 0.3rem;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.evidence-snippet {
  margin-block-start: 0.25rem;
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
  line-height: 1.55;
}

.map-row {
  border: 1px solid var(--hmi-line-soft);
  border-radius: var(--hmi-radius);
  padding: 0.55rem 0.65rem;
  margin-block-end: 0.5rem;
}

.map-title {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  font-size: var(--hmi-fs-3);
}

.map-evidence {
  display: flex;
  gap: 0.3rem;
  flex-wrap: wrap;
  margin-block-start: 0.4rem;
}

.map-chip {
  padding: 0.15rem 0.45rem;
  border: 1px solid var(--hmi-line);
  border-radius: 999px;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-2);
}

@media (min-width: 641px) and (max-width: 900px) {
  .diag-kpis {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

/* ---------- 表格 + 常驻质控概览 ---------- */
.v2-split {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: var(--hmi-gap-4);
  align-items: stretch;
}

.v2-stage {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.v2-stage i {
  inline-size: 10px;
  block-size: 4px;
  border-radius: 1px;
  background: var(--hmi-line-strong);
}

.v2-stage em {
  font-style: normal;
  font-size: var(--hmi-fs-3);
  color: var(--hmi-text-2);
  white-space: nowrap;
}

.v2-stage[data-step='1'] i:nth-child(-n + 1),
.v2-stage[data-step='2'] i:nth-child(-n + 2),
.v2-stage[data-step='3'] i:nth-child(-n + 3),
.v2-stage[data-step='4'] i:nth-child(-n + 4) {
  background: var(--hmi-text-2);
}

.v2-detail {
  display: flex;
  flex-direction: column;
  min-inline-size: 0;
  min-block-size: 320px;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius);
  background: var(--hmi-surface);
}

.v2-detail__head {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border-block-end: 1px solid var(--hmi-line);
}

.v2-detail__head b {
  display: block;
  font-size: var(--hmi-fs-4);
  font-weight: 600;
}

.v2-detail__head small {
  margin-block-start: 2px;
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.v2-detail__head :deep(.chip) {
  margin-inline-start: auto;
}

.v2-detail__body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 14px;
}

.v2-detail__foot {
  display: flex;
  justify-content: flex-end;
  margin-block-start: auto;
  padding: 10px 14px;
  border-block-start: 1px solid var(--hmi-line);
}

.v2-note {
  padding: 8px 10px;
  border: 1px solid var(--hmi-line);
  border-radius: var(--hmi-radius-sm);
  background: var(--hmi-surface-2);
  font-size: var(--hmi-fs-2);
  color: var(--hmi-text-2);
}

.v2-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.v2-block h3 {
  font-size: var(--hmi-fs-1);
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--hmi-text-3);
}

.v2-hint {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.v2-kv {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin: 0;
}

.v2-kv .span {
  grid-column: 1 / -1;
}

.v2-kv dt {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.v2-kv dd {
  margin: 1px 0 0;
  font-size: var(--hmi-fs-3);
  color: var(--hmi-text);
}

.v2-timeline {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}

.v2-timeline li {
  position: relative;
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 0 0 12px 18px;
}

.v2-timeline li:last-child {
  padding-block-end: 0;
}

.v2-timeline li::before {
  content: '';
  position: absolute;
  inset-block-start: 6px;
  inset-inline-start: 3px;
  inline-size: 1px;
  block-size: calc(100% - 6px);
  background: var(--hmi-line-strong);
}

.v2-timeline li:last-child::before {
  display: none;
}

.v2-timeline li::after {
  content: '';
  position: absolute;
  inset-block-start: 5px;
  inset-inline-start: 0;
  inline-size: 7px;
  block-size: 7px;
  border-radius: 50%;
  background: var(--hmi-text-2);
}

.v2-timeline li.current::after {
  box-shadow: 0 0 0 3px var(--hmi-accent-soft);
}

.v2-timeline b {
  font-size: var(--hmi-fs-3);
  font-weight: 600;
}

.v2-timeline time {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.v2-evidence {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}

.v2-evidence li {
  display: grid;
  grid-template-columns: 52px minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  padding: 7px 0;
  border-block-start: 1px solid var(--hmi-line-soft);
}

.v2-evidence li:first-child {
  border-block-start: 0;
  padding-block-start: 0;
}

.v2-evidence .src {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-3);
}

.v2-evidence b {
  font-size: var(--hmi-fs-3);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.v2-evidence .conf {
  font-size: var(--hmi-fs-1);
  color: var(--hmi-text-2);
}

@media (max-width: 1439.98px) {
  .v2-split {
    grid-template-columns: 1fr;
  }

  .v2-detail {
    display: none;
  }
}

@media (max-width: 640px) {
  .filters {
    flex-direction: column;
  }

  .q,
  .sel {
    inline-size: 100%;
  }
}
</style>
