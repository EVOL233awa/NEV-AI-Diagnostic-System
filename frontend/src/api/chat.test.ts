import { describe, expect, it } from 'vitest'
import { diagOutcomeMeta } from './chat'

describe('diagOutcomeMeta（配合诊断组 outcome 字段）', () => {
  it('六个状态各有展示口径', () => {
    expect(diagOutcomeMeta('preliminary')?.label).toBe('初步判断')
    expect(diagOutcomeMeta('needs_visit')?.label).toBe('建议到店')
    expect(diagOutcomeMeta('insufficient')?.label).toBe('信息不足')
    expect(diagOutcomeMeta('incomplete')?.label).toBe('诊断未完成')
    expect(diagOutcomeMeta('reviewed')?.label).toBe('已人工复核')
    expect(diagOutcomeMeta('legacy')?.label).toBe('历史结论')
  })

  it('incomplete 隐藏诊断内容并允许人工直接预约', () => {
    const meta = diagOutcomeMeta('incomplete')
    expect(meta?.hideDiagnosis).toBe(true)
    expect(meta?.bookable).toBe(true)
    expect(meta?.tone).toBe('danger')
  })

  it('needs_visit / insufficient 可预约但不隐藏', () => {
    for (const key of ['needs_visit', 'insufficient']) {
      const meta = diagOutcomeMeta(key)
      expect(meta?.bookable).toBe(true)
      expect(meta?.hideDiagnosis).toBe(false)
    }
  })

  it('reviewed 不再提示预约', () => {
    expect(diagOutcomeMeta('reviewed')?.bookable).toBe(false)
  })

  it('缺省/未知 outcome 返回 null，保持旧诊断卡样式', () => {
    expect(diagOutcomeMeta(undefined)).toBeNull()
    expect(diagOutcomeMeta(null)).toBeNull()
    expect(diagOutcomeMeta('whatever')).toBeNull()
  })
})
