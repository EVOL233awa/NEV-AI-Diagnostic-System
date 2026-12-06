import { describe, expect, it } from 'vitest'
import { localIso, normalizeSummaryCard } from './client'

describe('normalizeSummaryCard', () => {
  it('无摘要卡返回 null，页面据此显示「没有关联诊断结论」', () => {
    expect(normalizeSummaryCard(null)).toBeNull()
    expect(normalizeSummaryCard(undefined)).toBeNull()
  })

  it('只有车主备注时补齐数组字段，避免模板读 length 抛错', () => {
    const card = normalizeSummaryCard({ note: '顺便帮我看看胎压', generated_at: '2026-11-17T05:41:00' })
    expect(card).toEqual({
      severity: '',
      summary: '',
      hypotheses: [],
      steps: [],
      pending_checks: [],
      note: '顺便帮我看看胎压',
    })
  })

  it('完整摘要卡原样保留', () => {
    const card = normalizeSummaryCard({
      severity: 'yellow',
      summary: '建议到店检查',
      hypotheses: ['电池可用容量下降'],
      steps: ['读取 BMS 数据'],
      pending_checks: ['单体压差是否超过 50mV'],
      generated_at: '2026-11-17T05:41:00',
    })
    expect(card?.severity).toBe('yellow')
    expect(card?.hypotheses).toEqual(['电池可用容量下降'])
    expect(card?.pending_checks).toEqual(['单体压差是否超过 50mV'])
  })
})

describe('localIso', () => {
  it('按本地时区格式化，不能退化成 UTC（东八区凌晨会算成前一天）', () => {
    const local = new Date(2026, 0, 2, 1, 0, 0)
    expect(localIso(local)).toBe('2026-01-02T01:00:00')
    expect(localIso(local).slice(0, 10)).toBe('2026-01-02')
  })
})
