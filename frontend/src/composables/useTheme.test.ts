import { beforeEach, describe, expect, it, vi } from 'vitest'

const updatePreferences = vi.fn()
const patchStoredUser = vi.fn()
const syncClickFx = vi.fn()
const auth = { token: '', user: null as { theme?: string } | null }

vi.mock('../api/client', () => ({ updatePreferences: (mode: string) => updatePreferences(mode) }))
vi.mock('../stores/auth', () => ({ auth, patchStoredUser: (patch: unknown) => patchStoredUser(patch) }))
vi.mock('./baClickFx', () => ({ syncClickFx: (active: boolean) => syncClickFx(active) }))

async function loadTheme() {
  vi.resetModules()
  return import('./useTheme')
}

function classes(): string {
  return document.documentElement.className
}

beforeEach(() => {
  localStorage.clear()
  document.documentElement.className = ''
  document.head.innerHTML = '<meta name="theme-color" content="" />'
  // jsdom 不实现 matchMedia；系统外观固定为浅色
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia
  auth.token = ''
  auth.user = null
  updatePreferences.mockReset()
  patchStoredUser.mockReset()
  syncClickFx.mockReset()
})

describe('useTheme', () => {
  it('没有本地偏好时默认跟随系统', async () => {
    const { useTheme, initTheme } = await loadTheme()
    initTheme()
    expect(useTheme().theme.value).toBe('system')
    expect(classes()).toContain('light')
    expect(syncClickFx).toHaveBeenLastCalledWith(false)
  })

  it('系统变化只影响跟随系统，不覆盖主动选择的蔚蓝档案', async () => {
    const listener = vi.fn()
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener = listener
    window.matchMedia = () => media
    const { initTheme, applyUserTheme } = await loadTheme()
    initTheme()
    const change = listener.mock.calls[0][1]
    change({ matches: true })
    expect(classes()).toBe('dark')
    applyUserTheme('ba')
    change({ matches: false })
    expect(classes()).toContain('ba-theme')
    applyUserTheme('system')
    expect(classes()).toBe('light')
  })

  it('未知的本地值回退为跟随系统', async () => {
    localStorage.setItem('nev2_theme', 'blue')
    const { useTheme } = await loadTheme()
    expect(useTheme().theme.value).toBe('system')
  })

  it('蔚蓝档案外观只挂 ba 类并同步点击光效与浏览器主题色', async () => {
    const { applyUserTheme } = await loadTheme()
    applyUserTheme('ba')
    expect(classes().split(' ').sort()).toEqual(['ba', 'ba-theme'])
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#b7e0f6')
    expect(syncClickFx).toHaveBeenLastCalledWith(true)
  })

  it('切回深色时移除 ba 类并停用点击光效', async () => {
    const { applyUserTheme } = await loadTheme()
    applyUserTheme('ba')
    applyUserTheme('dark')
    expect(classes()).toBe('dark')
    expect(syncClickFx).toHaveBeenLastCalledWith(false)
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#080d10')
  })

  it('未登录时主动切换只写本地，并记下显式选择', async () => {
    const { setTheme, useTheme } = await loadTheme()
    await setTheme('ba')
    expect(localStorage.getItem('nev2_theme')).toBe('ba')
    expect(useTheme().explicitChoice.value).toBe(true)
    expect(updatePreferences).not.toHaveBeenCalled()
  })

  it('登录后主动切换写服务端偏好', async () => {
    auth.token = 'token'
    const { setTheme } = await loadTheme()
    await setTheme('light')
    expect(updatePreferences).toHaveBeenCalledWith('light')
    expect(patchStoredUser).toHaveBeenCalledWith({ theme: 'light' })
  })

  it('主动选择跨页面刷新保留，登录时不会被服务端旧偏好覆盖', async () => {
    const first = await loadTheme()
    await first.setTheme('ba')
    // 重新打开登录页：模块重新初始化，只剩 localStorage
    const second = await loadTheme()
    expect(second.useTheme().explicitChoice.value).toBe(true)
    expect(second.useTheme().theme.value).toBe('ba')
  })

  it('套用账号偏好不算主动选择', async () => {
    const { applyUserTheme, useTheme } = await loadTheme()
    applyUserTheme('dark')
    expect(useTheme().explicitChoice.value).toBe(false)
  })

  it('偏好接口失败时视觉不回滚、不抛错', async () => {
    auth.token = 'token'
    updatePreferences.mockRejectedValueOnce(new Error('offline'))
    const { setTheme, useTheme } = await loadTheme()
    await expect(setTheme('ba')).resolves.toBeUndefined()
    expect(useTheme().resolved.value).toBe('ba')
    expect(classes()).toContain('ba')
  })
})
