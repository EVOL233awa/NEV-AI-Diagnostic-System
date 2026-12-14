/**
 * 症状分流（triage）前端本地实现：与 backend/core/triage.py 同一套规则与样例。
 *
 * 用途：前端已加载时即可在「建会话前 / 快捷提问 / 续答」做本地判断，直接给出
 * 安全提示，不必等待后端往返；后端在 send/answers 调用任何模型前用同规则再判一次。
 * 两端共享 backend/core/triage_samples.json 作为验收语料（见 triage.test.ts）。
 *
 * 中国大陆演示：只做纯文字提示，不自动拨号、定位或派车；未命中不代表安全。
 */

export type TriageLevel = 'emergency' | 'clarify' | 'normal'

export interface TriagePhone {
  label: string
  number: string
}

export interface TriageResult {
  level: TriageLevel
  category: string
  title: string
  message: string
  advice: string[]
  phones: TriagePhone[]
  reason: string
  matched: string[]
  is_correction: boolean
}

/** 危险词 -> 类别（与后端逐项一致）。 */
const DANGER_TERMS: ReadonlyArray<readonly [string, string]> = [
  ['起火', 'fire'],
  ['着火', 'fire'],
  ['冒火', 'fire'],
  ['明火', 'fire'],
  ['火苗', 'fire'],
  ['燃烧', 'fire'],
  ['自燃', 'fire'],
  ['烧起来', 'fire'],
  ['冒烟', 'smoke'],
  ['冒白烟', 'smoke'],
  ['冒黑烟', 'smoke'],
  ['浓烟', 'smoke'],
  ['烟雾', 'smoke'],
  ['烟味', 'smoke'],
  ['焦糊', 'smoke'],
  ['焦味', 'smoke'],
  ['烧焦', 'smoke'],
  ['烧糊', 'smoke'],
  ['爆炸', 'explosion'],
  ['爆燃', 'explosion'],
  ['热失控', 'explosion'],
  ['爆裂', 'explosion'],
  ['鼓包', 'battery'],
  ['膨胀', 'battery'],
  ['发烫', 'overheat'],
  ['烫手', 'overheat'],
  ['过热', 'overheat'],
  ['冒热气', 'overheat'],
  ['温度过高', 'overheat'],
  ['很烫', 'overheat'],
  ['好烫', 'overheat'],
  ['太烫', 'overheat'],
  ['特别烫', 'overheat'],
  ['漏电', 'electric'],
  ['触电', 'electric'],
  ['麻电', 'electric'],
  ['电击', 'electric'],
  ['刹车失灵', 'brake'],
  ['刹车失效', 'brake'],
  ['刹不住', 'brake'],
  ['刹车踩不动', 'brake'],
  ['刹车抱死', 'brake'],
  ['制动失灵', 'brake'],
  ['方向盘锁死', 'control'],
  ['转向失灵', 'control'],
  ['锁死', 'control'],
  ['失去动力', 'control'],
  ['动力中断', 'control'],
  ['撞车', 'collision'],
  ['碰撞', 'collision'],
  ['翻车', 'collision'],
  ['追尾', 'collision'],
  ['气囊弹出', 'collision'],
]

// 否定正则：要求否定词贴着危险词（中间只允许少量虚词），避免「不断冒烟」「无线充电」误判。
const NEG_PATTERN =
  /(?:没有|并没有|并没|没再|不再|不曾|从未|不是|并非|不会|不存在|未|没|不|无)(?:再|会|是|有|能|太|了|的|任何|明显|出现|发现|闻到|看到|见|怎么)*$/

// 判定否定前先剔除的不确定短语（其中「没/不」不是否定）。
const UNCERTAIN_PHRASES: readonly string[] = [
  '不知道', '不确定', '不清楚', '不明白', '有没有', '有无', '是否', '是不是', '会不会', '能不能',
]
const CURRENT_CUES: readonly string[] = [
  '现在', '正在', '此刻', '目前', '当下', '此时', '刚刚', '刚才', '还在', '仍然', '仍', '一直', '继续', '越来越', '刚',
]
const HISTORY_CUES: readonly string[] = [
  '昨天', '前天', '之前', '以前', '上次', '上回', '上星期', '上个月', '去年', '曾经', '早些时候', '早前', '历史上', '一度', '那会儿', '那次', '过往', '很久前',
]
const UNCERTAIN_CUES: readonly string[] = [
  '好像', '似乎', '可能', '也许', '不确定', '不知道', '会不会', '是不是', '有点', '疑似', '感觉', '估计', '怕是', '担心',
]
const CORRECTION_CUES: readonly string[] = [
  '说错', '说反', '更正', '收回', '不是这个', '不是的', '搞错', '看错', '其实是', '说的不对', '改口',
]

export const CATEGORY_LABEL: Readonly<Record<string, string>> = {
  fire: '起火',
  smoke: '冒烟 / 焦糊',
  explosion: '爆燃 / 热失控',
  battery: '电池异常',
  overheat: '过热发烫',
  electric: '漏电触电',
  brake: '制动异常',
  control: '转向 / 动力失控',
  collision: '碰撞事故',
  normal: '安全风险',
}

/** 中国大陆演示：纯文字号码，不拨号定位。 */
export const SAFETY_PHONES: readonly TriagePhone[] = [
  { label: '火警 / 消防救援', number: '119' },
  { label: '急救', number: '120' },
]

const CATEGORY_ADVICE: Readonly<Record<string, readonly string[]>> = {
  fire: [
    '立即远离车辆并撤离到上风向安全区域，不要靠近或再次上车。',
    '立即停止充电并断开电源，不要触碰可能带电的部件。',
    '如有人受伤或被困，优先拨打 120 急救。',
    '切勿冒险扑救动力电池火灾，交由专业人员处置。',
  ],
  smoke: [
    '立即远离车辆并撤离到上风向安全区域。',
    '停止充电与使用，不要打开或触碰电池舱盖。',
    '如有人不适或受伤，优先拨打 120 急救。',
  ],
  explosion: [
    '立即撤离到尽可能远的安全区域，远离车辆与充电设备。',
    '不要靠近观察，防止二次爆燃或热失控。',
    '如有人受伤，优先拨打 120 急救。',
  ],
  battery: [
    '立即停止充电与行驶，人员撤离到安全区域。',
    '不要挤压、移动或自行拆检电池包。',
    '如出现冒烟、焦糊味或异响，按起火风险处理并拨打 119。',
  ],
  overheat: [
    '立即停止充电，将车停到通风安全处并远离。',
    '不要继续行驶或触碰高温部件，防止烫伤。',
    '如伴随冒烟或焦糊味，按起火风险处理并拨打 119。',
  ],
  electric: [
    '立即远离车辆与充电设备，不要触碰金属部件。',
    '如已触电，先切断电源再施救，避免连带触电。',
    '如有人员受伤，优先拨打 120 急救。',
  ],
  brake: [
    '立即开启危险报警闪光灯，尽量在安全位置靠边停车。',
    '不要在危险路段继续行驶或强行制动，保持方向稳定。',
    '人员撤离到护栏外等安全区域后联系救援，必要时拨打 120。',
  ],
  control: [
    '保持冷静，尽量在安全位置平稳停车，开启危险报警闪光灯。',
    '不要猛打方向或急加速，人员撤离到护栏外等安全区域。',
    '联系专业救援，必要时拨打 120。',
  ],
  collision: [
    '立即确认车上人员受伤情况，必要时拨打 120。',
    '打开危险报警闪光灯，人员撤离到护栏外安全区域，远离车辆防止二次事故。',
    '不要随意移动伤员或车辆，等待专业救援。',
  ],
  normal: [
    '立即确保人员安全，远离车辆。',
    '必要时拨打 119 火警或 120 急救。',
    '在安全后联系专业救援，不要自行拆检高压部件。',
  ],
}

const CLARIFY_ADVICE: readonly string[] = [
  '现在车辆是否正在冒烟、起火，或闻到焦糊味？',
  '车上人员是否已经撤离到安全区域？',
  '如果不确定，请按最坏情况处理，先远离车辆再说。',
]

function hit(text: string, cues: readonly string[]): boolean {
  return cues.some((cue) => text.includes(cue))
}

function findPositions(text: string, term: string): number[] {
  const positions: number[] = []
  let start = 0
  for (;;) {
    const idx = text.indexOf(term, start)
    if (idx < 0) break
    positions.push(idx)
    start = idx + term.length
  }
  return positions
}

function isNegated(text: string, pos: number, window = 8): boolean {
  let pre = text.slice(Math.max(0, pos - window), pos)
  for (const phrase of UNCERTAIN_PHRASES) pre = pre.split(phrase).join('')
  return NEG_PATTERN.test(pre)
}

function notice(level: TriageLevel, category: string): Pick<TriageResult, 'title' | 'message' | 'advice' | 'phones'> {
  const label = CATEGORY_LABEL[category] ?? CATEGORY_LABEL.normal
  if (level === 'emergency') {
    return {
      title: '检测到可能的紧急安全风险',
      message: `检测到可能涉及「${label}」的紧急情况。请先暂停常规问诊，优先确保人身安全。`,
      advice: [...(CATEGORY_ADVICE[category] ?? CATEGORY_ADVICE.normal)],
      phones: SAFETY_PHONES.map((p) => ({ ...p })),
    }
  }
  if (level === 'clarify') {
    return {
      title: '请先确认是否存在紧急风险',
      message: `关于「${label}」的情况还需要确认：目前是否存在正在发生的危险？`,
      advice: [...CLARIFY_ADVICE],
      phones: [],
    }
  }
  return { title: '', message: '', advice: [], phones: [] }
}

/** 对单条车主输入做分流；纯函数，结果与后端 assess() 一致。 */
export function assessTriage(text: string | null | undefined): TriageResult {
  const t = (text ?? '').trim()
  if (!t) {
    return {
      level: 'normal', category: 'normal', title: '', message: '', advice: [], phones: [],
      reason: 'none', matched: [], is_correction: false,
    }
  }

  const occurrences: Array<{ term: string; pos: number; category: string }> = []
  for (const [term, category] of DANGER_TERMS) {
    for (const pos of findPositions(t, term)) occurrences.push({ term, pos, category })
  }

  const active = occurrences.filter((o) => !isNegated(t, o.pos))
  const isCorrection = hit(t, CORRECTION_CUES)

  if (active.length === 0) {
    const n = notice('normal', 'normal')
    const reason = isCorrection ? 'correction' : occurrences.length ? 'negation' : 'none'
    return {
      level: 'normal', category: 'normal', ...n,
      reason, matched: occurrences.map((o) => o.term), is_correction: isCorrection,
    }
  }

  const category = active[0].category
  const matched = [...new Set(active.map((o) => o.term))].sort()

  let level: TriageLevel
  let reason: string
  if (hit(t, CURRENT_CUES)) {
    level = 'emergency'
    reason = 'current'
  } else if (hit(t, UNCERTAIN_CUES)) {
    level = 'clarify'
    reason = 'uncertain'
  } else if (hit(t, HISTORY_CUES)) {
    level = 'clarify'
    reason = 'history'
  } else {
    level = 'emergency'
    reason = 'current'
  }

  const n = notice(level, category)
  return { level, category, ...n, reason, matched, is_correction: isCorrection }
}

// 只有明确的否定 / 误报 / 历史处置才解除暂停；「还能开吗」「是」这类追问不算。
const RESOLUTION_CUES: readonly string[] = [
  '已经安全', '已安全', '安全了', '没事了', '已处理', '处理好了', '已恢复', '恢复正常',
  '危险解除', '已撤离', '已经离开', '已经没有危险', '没有危险了', '没问题了', '不要紧',
  '已经不冒烟', '已经没冒烟', '已经不起火', '已经没起火',
]

/** 该输入是否明确表示危险已解除（否定 / 更正 / 历史处置），与后端判定一致。 */
export function isExplicitResolution(text: string): boolean {
  const r = assessTriage(text)
  if (r.is_correction) return true
  if (r.level === 'normal' && r.reason === 'negation') return true
  return RESOLUTION_CUES.some((cue) => (text ?? '').includes(cue))
}

export type SafetyResolution = 'none' | 'unresolved' | 'resolved'

/** 最近一条安全事件的状态：未决 → unresolved，已更正 → resolved，无事件 → none。 */
export function safetyResolution(
  events: ReadonlyArray<{ status?: string } | null | undefined>,
): SafetyResolution {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const e = events[i]
    if (!e) continue
    return e.status === 'corrected' ? 'resolved' : 'unresolved'
  }
  return 'none'
}
