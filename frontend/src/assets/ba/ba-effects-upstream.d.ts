/** 上游 ba-click-fx 宿主适配层（未修改的 vendor 引擎 + 本地挂载层）的类型声明。 */
export interface BaUpstreamEffects {
  ready(): Promise<unknown>
  clear(): void
  emit(x: number, y: number): Promise<void>
  setEnabled(value: boolean): void
  getConfig(): unknown
  destroy(): void
}

export function install(options?: { root?: Document | Element; enabled?: boolean }): BaUpstreamEffects
