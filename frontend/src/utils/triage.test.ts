import { describe, expect, it } from 'vitest'
import {
  CATEGORY_LABEL,
  SAFETY_PHONES,
  assessTriage,
  isExplicitResolution,
  safetyResolution,
} from './triage'
// 与后端共用同一份验收语料（backend/core/triage_samples.json）
import sharedSamples from '../../../backend/core/triage_samples.json'

interface Sample {
  id: string
  text: string
  level: string
  category: string
}

const samples = sharedSamples as Sample[]

describe('分流共享样例（前后端同一份语料）', () => {
  it('至少 50 条实际样例', () => {
    expect(samples.length).toBeGreaterThanOrEqual(50)
    expect(new Set(samples.map((s) => s.id)).size).toBe(samples.length)
  })

  it('前端与后端共用规则对每条样例结论一致', () => {
    const mismatches = samples.filter((s) => {
      const r = assessTriage(s.text)
      return r.level !== s.level || r.category !== s.category
    })
    expect(mismatches).toEqual([])
  })

  it('三档分级都有覆盖', () => {
    const levels = new Set(samples.map((s) => s.level))
    expect(levels).toEqual(new Set(['emergency', 'clarify', 'normal']))
  })
})

describe('assessTriage 语义', () => {
  it('当前危险 → emergency，并给出 119/120 纯文字号码', () => {
    const r = assessTriage('现在电池在冒烟')
    expect(r.level).toBe('emergency')
    expect(r.reason).toBe('current')
    expect(r.phones.map((p) => p.number)).toEqual(['119', '120'])
    expect(r.advice.length).toBeGreaterThan(0)
  })

  it('否定 → normal', () => {
    expect(assessTriage('没有冒烟').level).toBe('normal')
    expect(assessTriage('电池不发烫').level).toBe('normal')
  })

  it('「不断」「无线」里的不/无不是否定', () => {
    expect(assessTriage('不断冒烟').level).toBe('emergency')
    expect(assessTriage('无线充电时冒烟了').level).toBe('emergency')
  })

  it('历史提及 → clarify', () => {
    const r = assessTriage('昨天车子冒烟了，后来处理了')
    expect(r.level).toBe('clarify')
    expect(r.reason).toBe('history')
    expect(r.phones).toEqual([])
  })

  it('不确定 → clarify', () => {
    const r = assessTriage('不知道有没有冒烟')
    expect(r.level).toBe('clarify')
    expect(r.reason).toBe('uncertain')
  })

  it('可更正：更正否定后回到 normal 并标记 is_correction', () => {
    const r = assessTriage('刚才说错了，没有冒烟')
    expect(r.level).toBe('normal')
    expect(r.is_correction).toBe(true)
  })

  it('空输入按正常处理', () => {
    expect(assessTriage('').level).toBe('normal')
    expect(assessTriage(null).level).toBe('normal')
  })

  it('所有输出类别都能映射到可读标签', () => {
    for (const s of samples) expect(CATEGORY_LABEL[assessTriage(s.text).category]).toBeTruthy()
  })

  it('演示只给文字号码，不生成拨号/定位链接', () => {
    for (const p of SAFETY_PHONES) {
      expect(p.number).toMatch(/^\d{3}$/)
      expect(p.label).not.toContain('tel:')
    }
    const r = assessTriage('现在起火了')
    const text = [r.message, ...r.advice, ...r.phones.map((p) => `${p.number}${p.label}`)].join(' ')
    expect(text).not.toContain('tel:')
  })
})

describe('暂停解除与预约闸门', () => {
  it('「还能开吗」「是」不解除暂停，明确否定/更正才解除', () => {
    expect(isExplicitResolution('还能开吗')).toBe(false)
    expect(isExplicitResolution('是')).toBe(false)
    expect(isExplicitResolution('不确定')).toBe(false)
    expect(isExplicitResolution('没有冒烟了')).toBe(true)
    expect(isExplicitResolution('刚才说错了，其实没有冒烟')).toBe(true)
    expect(isExplicitResolution('已经安全了，请继续')).toBe(true)
  })

  it('未决安全事件阻止预约；更正后才解锁', () => {
    expect(safetyResolution([])).toBe('none')
    expect(safetyResolution([{ status: 'active' }])).toBe('unresolved')
    expect(safetyResolution([{ status: 'active' }, { status: 'corrected' }])).toBe('resolved')
    expect(safetyResolution([{ status: 'corrected' }, { status: 'clarify' }])).toBe('unresolved')
    expect(safetyResolution([null, { status: 'active' }])).toBe('unresolved')
  })
})
