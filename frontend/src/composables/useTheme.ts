import { computed, ref } from 'vue'
import { updatePreferences } from '../api/client'
import { auth, patchStoredUser } from '../stores/auth'
import { syncClickFx } from './baClickFx'

export type ThemeMode = 'system' | 'light' | 'dark' | 'ba'
export type ResolvedTheme = 'light' | 'dark' | 'ba'

/** 外观选项的显示名；`ba` 在界面上叫「蔚蓝档案」。 */
export const THEME_OPTIONS: ReadonlyArray<{ value: ThemeMode; label: string }> = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'ba', label: '蔚蓝档案' },
]

const STORAGE_KEY = 'nev2_theme'
/** 用户主动选过外观的标记：跨页面刷新保留，登录成功后以本地选择为准。 */
const EXPLICIT_KEY = 'nev2_theme_explicit'
const THEME_COLORS: Record<ResolvedTheme, string> = {
  light: '#f4f7f8',
  dark: '#080d10',
  ba: '#b7e0f6',
}
const media = typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null
const systemDark = ref(media?.matches ?? false)

function normalize(value: string | null | undefined): ThemeMode {
  return value === 'light' || value === 'dark' || value === 'ba' || value === 'system' ? value : 'system'
}

function storedTheme(): ThemeMode {
  return normalize(localStorage.getItem(STORAGE_KEY) ?? auth.user?.theme)
}

const theme = ref<ThemeMode>(storedTheme())
const resolved = computed<ResolvedTheme>(() =>
  theme.value === 'system' ? (systemDark.value ? 'dark' : 'light') : theme.value,
)
/** 本地是否已有用户主动选过的外观：登录成功时不再用服务端旧偏好覆盖。 */
const explicitChoice = ref(localStorage.getItem(EXPLICIT_KEY) === '1')

function apply(): void {
  const root = document.documentElement
  root.classList.toggle('dark', resolved.value === 'dark')
  root.classList.toggle('light', resolved.value === 'light')
  root.classList.toggle('ba', resolved.value === 'ba')
  // 点击光效适配层按 .ba-theme 判定作用域；视觉样式只挂在 html.ba 上
  root.classList.toggle('ba-theme', resolved.value === 'ba')
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) meta.setAttribute('content', THEME_COLORS[resolved.value])
  syncClickFx(resolved.value === 'ba')
}

/** 启动时应用本地偏好；跟随系统时监听系统外观变化。 */
export function initTheme(): void {
  apply()
  media?.addEventListener('change', (event) => {
    systemDark.value = event.matches
    if (theme.value === 'system') apply()
  })
}

/** 登录成功、拿到服务端用户偏好后同步视觉（不回写接口，也不算用户主动选择）。 */
export function applyUserTheme(preference: string | null | undefined): void {
  theme.value = normalize(preference)
  localStorage.setItem(STORAGE_KEY, theme.value)
  apply()
}

/** 用户主动切换：先本地生效，再写服务端偏好；接口失败不回滚视觉状态。 */
export async function setTheme(mode: ThemeMode): Promise<void> {
  explicitChoice.value = true
  localStorage.setItem(EXPLICIT_KEY, '1')
  applyUserTheme(mode)
  if (!auth.token) return
  try {
    await updatePreferences(mode)
    patchStoredUser({ theme: mode })
  } catch {
    // 偏好同步失败不阻塞使用；下次登录会以服务端旧值为准
  }
}

export function useTheme() {
  return {
    theme,
    resolved,
    isSystem: computed(() => theme.value === 'system'),
    explicitChoice: computed(() => explicitChoice.value),
    setTheme,
  }
}
