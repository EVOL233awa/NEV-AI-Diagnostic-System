type ClickFxInstance = {
  setEnabled(value: boolean): void
  destroy(): void
}

let instance: ClickFxInstance | null = null
let loading: Promise<ClickFxInstance | null> | null = null

/**
 * 蔚蓝档案外观下按需挂载上游 ba-click-fx 引擎（vendor 约 1.1MB，只在首次进入该外观时加载）；
 * 切回其他外观时停用并释放引擎，未进入过该外观的会话不会下载 vendor。
 */
export function syncClickFx(active: boolean): void {
  if (instance) {
    instance.setEnabled(active)
    return
  }
  if (!active || loading) return
  loading = import('../assets/ba/ba-effects-upstream.js')
    .then((module) => {
      instance = module.install()
      return instance
    })
    .catch((error: unknown) => {
      console.error('点击光效加载失败', error)
      return null
    })
    .finally(() => {
      loading = null
    })
}
