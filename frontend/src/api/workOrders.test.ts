import { describe, expect, it } from 'vitest'
import {
  WORK_ORDER_STATUS_META,
  addMinutes,
  baySelection,
  canMarkNoShow,
  canQuickComplete,
  canRescheduleTime,
  canStaffOperate,
  canTransition,
  detectBayConflicts,
  eventActor,
  eventText,
  factText,
  hasPendingTransfer,
  isAdminRole,
  isValidPhone,
  latestPendingTransfer,
  maskPhone,
  nextStatuses,
  normalizePhone,
  overlaps,
  rankSimilarCases,
  scheduleEndTime,
  sortTimeline,
  vehicleSummaryLine,
  type SimilarCase,
  type TransferStatus,
  type WorkOrderEvent,
  type WorkOrderMeta,
} from './workOrders'

describe('normalizePhone / isValidPhone / maskPhone', () => {
  it('去掉空白与连字符，保留国际前缀', () => {
    expect(normalizePhone('138 0013 8000')).toBe('13800138000')
    expect(normalizePhone('138-0013-8000')).toBe('13800138000')
    expect(normalizePhone('+86 138 0013 8000')).toBe('+8613800138000')
  })

  it('宽松校验 7–15 位有效，过短或空判无效', () => {
    expect(isValidPhone('13800138000')).toBe(true)
    expect(isValidPhone('+86 13800138000')).toBe(true)
    expect(isValidPhone('0755-1234567')).toBe(true)
    expect(isValidPhone('12345')).toBe(false)
    expect(isValidPhone('')).toBe(false)
    expect(isValidPhone('电话号')).toBe(false)
  })

  it('脱敏保留前 3 后 4 位，过短则原样（空给占位）', () => {
    expect(maskPhone('13800138000')).toBe('138****8000')
    expect(maskPhone('+86 13800138000')).toBe('861****8000')
    expect(maskPhone('123')).toBe('123')
    expect(maskPhone('')).toBe('—')
  })
})

describe('工作单状态机', () => {
  it('默认流转：待接车→到店→待确认→维修→待交车→完成', () => {
    expect(canTransition('pending', 'arrived')).toBe(true)
    expect(canTransition('arrived', 'awaiting_confirm')).toBe(true)
    expect(canTransition('awaiting_confirm', 'repairing')).toBe(true)
    expect(canTransition('repairing', 'awaiting_delivery')).toBe(true)
    expect(canTransition('awaiting_delivery', 'completed')).toBe(true)
  })

  it('不允许跳步：待接车不能直接完成', () => {
    expect(canTransition('pending', 'completed')).toBe(false)
  })

  it('未到店与主动取消在状态和时间线上分别显示', () => {
    expect(WORK_ORDER_STATUS_META.no_show.label).toBe('未到店')
    expect(eventText({ action: 'no_show' })).toBe('标记未到店')
    expect(eventText({ action: 'cancelled' })).toBe('取消工单')
  })

  it('已完成 / 已取消 / 未到店为终态，无后续流转', () => {
    expect(nextStatuses('completed')).toEqual([])
    expect(nextStatuses('cancelled')).toEqual([])
    expect(nextStatuses('no_show')).toEqual([])
  })

  it('后端 meta.transitions 优先于默认表', () => {
    const meta: WorkOrderMeta = {
      statuses: [],
      bays: ['1', '2', '3'],
      transitions: { pending: ['cancelled'] },
    }
    expect(nextStatuses('pending', meta)).toEqual(['cancelled'])
    expect(nextStatuses('pending')).toContain('arrived')
  })

  it('nextStatuses 返回副本，外部修改不影响内部表', () => {
    const first = nextStatuses('arrived')
    first.push('pending')
    expect(nextStatuses('arrived')).not.toContain('pending')
  })

  it('快速完工可从到店/待确认/维修中/待交车直接完成', () => {
    expect(canQuickComplete('arrived')).toBe(true)
    expect(canQuickComplete('awaiting_confirm')).toBe(true)
    expect(canQuickComplete('repairing')).toBe(true)
    expect(canQuickComplete('awaiting_delivery')).toBe(true)
    expect(canQuickComplete('pending')).toBe(false)
    expect(canQuickComplete('completed')).toBe(false)
  })
})

describe('overlaps / addMinutes / detectBayConflicts', () => {
  const slots = [
    { id: 1, order_no: 'WO-1', bay_no: '1', appointment_time: '2026-03-01T09:00:00', end_time: '2026-03-01T10:00:00' },
    { id: 2, order_no: 'WO-2', bay_no: '2', appointment_time: '2026-03-01T10:00:00', end_time: '2026-03-01T11:00:00' },
  ]

  it('半开区间：首尾相接不算冲突', () => {
    expect(overlaps('2026-03-01T09:00:00', '2026-03-01T10:00:00', '2026-03-01T10:00:00', '2026-03-01T11:00:00')).toBe(false)
    expect(overlaps('2026-03-01T09:30:00', '2026-03-01T10:30:00', '2026-03-01T10:00:00', '2026-03-01T11:00:00')).toBe(true)
  })

  it('addMinutes 按本地分钟推算结束时间', () => {
    expect(addMinutes('2026-03-01T09:00:00', 60)).toBe('2026-03-01T10:00:00')
    expect(addMinutes('2026-03-01T23:30:00', 45)).toBe('2026-03-02T00:15:00')
    expect(addMinutes('bad', 60)).toBe('bad')
  })

  it('同工位时间重叠报冲突', () => {
    const conflicts = detectBayConflicts(slots, {
      bay_no: '1',
      start: '2026-03-01T09:30:00',
      end: '2026-03-01T09:45:00',
    })
    expect(conflicts.map((c) => c.with_id)).toEqual([1])
  })

  it('不同工位或 exclude_id 自身不误报', () => {
    expect(
      detectBayConflicts(slots, { bay_no: '3', start: '2026-03-01T09:30:00', end: '2026-03-01T09:45:00' }),
    ).toEqual([])
    expect(
      detectBayConflicts(slots, {
        bay_no: '1',
        start: '2026-03-01T09:00:00',
        end: '2026-03-01T10:00:00',
        exclude_id: 1,
      }),
    ).toEqual([])
  })
})

describe('sortTimeline / eventText', () => {
  const events: WorkOrderEvent[] = [
    { id: 2, created_at: '2026-03-01T10:00:00', actor_name: '技师', action: 'arrived', note: '到店' },
    { id: 1, created_at: '2026-03-01T09:00:00', actor_name: '店员', action: 'created', note: '建单' },
    { id: 3, created_at: '2026-03-01T10:00:00', actor_name: '系统', action: 'updated' },
  ]

  it('按 created_at 升序，时间相同保持原顺序（稳定）', () => {
    expect(sortTimeline(events).map((e) => e.id)).toEqual([1, 2, 3])
  })

  it('不修改原数组', () => {
    const before = events.map((e) => e.id)
    sortTimeline(events)
    expect(events.map((e) => e.id)).toEqual(before)
  })

  it('动作码转中文短语并拼接备注', () => {
    expect(eventText(events[1])).toBe('创建工单 · 建单')
    expect(eventActor(events[1])).toBe('店员')
    expect(eventText(events[0])).toBe('到店接车 · 到店')
    expect(eventText(events[2])).toBe('更新工单')
  })
})

describe('factText / vehicleSummaryLine', () => {
  it('检测事实兼容字符串与结构化对象', () => {
    expect(factText('单体压差 38mV')).toBe('单体压差 38mV')
    expect(factText({ label: '单体压差', value: '38', unit: 'mV' })).toBe('单体压差：38 mV')
  })

  it('车辆一句话拼接品牌车型年款与车牌，缺失项跳过', () => {
    expect(
      vehicleSummaryLine({ brand: '比亚迪', model_name: '汉', model_year: '2023', plate_no: '桂A·8D001' }),
    ).toBe('比亚迪 汉 2023 · 桂A·8D001')
    expect(vehicleSummaryLine({ brand: '比亚迪', plate_no: '' })).toBe('比亚迪')
  })
})

describe('rankSimilarCases', () => {
  it('按匹配分从高到低，分数相同保持原序', () => {
    const cases: SimilarCase[] = [
      { id: 1, title: 'A', symptoms: '', diagnosis: '', repair_result: '', severity: 'red', plate_no: '', score: 0.4, reviewed_at: null },
      { id: 2, title: 'B', symptoms: '', diagnosis: '', repair_result: '', severity: 'red', plate_no: '', score: 0.9, reviewed_at: null },
      { id: 3, title: 'C', symptoms: '', diagnosis: '', repair_result: '', severity: 'red', plate_no: '', score: 0.4, reviewed_at: null },
    ]
    expect(rankSimilarCases(cases).map((c) => c.id)).toEqual([2, 1, 3])
  })
})

describe('角色权限（isAdminRole / canStaffOperate）', () => {
  it('仅 admin 视为管理员', () => {
    expect(isAdminRole('admin')).toBe(true)
    expect(isAdminRole('staff')).toBe(false)
    expect(isAdminRole('owner')).toBe(false)
    expect(isAdminRole(null)).toBe(false)
  })

  it('店员仅能操作分配给自己的工单', () => {
    expect(canStaffOperate('staff', 7, 7)).toBe(true)
    expect(canStaffOperate('staff', 7, 8)).toBe(false)
    expect(canStaffOperate('staff', 7, null)).toBe(false)
  })

  it('管理员与未知用户均不可执行生命周期操作', () => {
    expect(canStaffOperate('admin', 1, 1)).toBe(false)
    expect(canStaffOperate('staff', null, null)).toBe(false)
  })
})

describe('未到预约时间不开放未到店（canMarkNoShow）', () => {
  const start = '2026-03-01T09:00:00'
  const before = Date.parse('2026-03-01T08:59:00')
  const after = Date.parse('2026-03-01T09:30:00')

  it('预约时间未到不允许标记未到店', () => {
    expect(canMarkNoShow(start, before)).toBe(false)
  })

  it('到达/超过预约时间后可标记未到店', () => {
    expect(canMarkNoShow(start, Date.parse(start))).toBe(true)
    expect(canMarkNoShow(start, after)).toBe(true)
  })

  it('无预约时间或时间非法时放行', () => {
    expect(canMarkNoShow(null, before)).toBe(true)
    expect(canMarkNoShow('bad-time', before)).toBe(true)
  })
})

describe('管理员排期边界（canRescheduleTime / scheduleEndTime）', () => {
  it('店员不发送残留工位，管理员可以指定或恢复自动分配', () => {
    expect(baySelection(false, '2')).not.toHaveProperty('bay_no')
    expect(baySelection(true, '2')).toEqual({ bay_no: '2' })
    expect(baySelection(true, '')).not.toHaveProperty('bay_no')
    expect(baySelection(true, null)).not.toHaveProperty('bay_no')
  })

  it('未预约到店后以实际开始时间排期，不再补填预约时间', () => {
    expect(canRescheduleTime(null, true)).toBe(false)
  })

  it('关联车主预约的时间不可改，非预约工单可改', () => {
    expect(canRescheduleTime(null)).toBe(true)
    expect(canRescheduleTime(undefined)).toBe(true)
    expect(canRescheduleTime(123)).toBe(false)
  })

  it('结束时间 = 开始 + 用时', () => {
    expect(scheduleEndTime('2026-03-01T09:00:00', 90)).toBe('2026-03-01T10:30:00')
    expect(scheduleEndTime(null, 60)).toBeNull()
    expect(scheduleEndTime('2026-03-01T09:00:00', null)).toBe('2026-03-01T09:00:00')
  })
})

describe('转交状态（hasPendingTransfer / latestPendingTransfer）', () => {
  const rows: Array<{ id: number; status: TransferStatus }> = [
    { id: 3, status: 'approved' },
    { id: 2, status: 'pending' },
    { id: 1, status: 'withdrawn' },
  ]

  it('存在待审批项即为 true', () => {
    expect(hasPendingTransfer(rows)).toBe(true)
    expect(hasPendingTransfer([{ status: 'approved' }])).toBe(false)
    expect(hasPendingTransfer(null)).toBe(false)
  })

  it('取最新一条待审批（数组最新在前）', () => {
    expect(latestPendingTransfer(rows)?.id).toBe(2)
    expect(latestPendingTransfer([{ id: 9, status: 'rejected' }])).toBeNull()
    expect(latestPendingTransfer(undefined)).toBeNull()
  })
})

describe('转交时间线动作码', () => {
  it('申请/批准/驳回/撤回/转派动作码转中文', () => {
    expect(eventText({ action: 'transfer_requested' })).toBe('申请转交')
    expect(eventText({ action: 'transfer_approved' })).toBe('批准转交')
    expect(eventText({ action: 'transfer_rejected' })).toBe('驳回转交')
    expect(eventText({ action: 'transfer_withdrawn' })).toBe('撤回转交')
    expect(eventText({ action: 'transfer_reassigned' })).toBe('转派工单')
  })
})
