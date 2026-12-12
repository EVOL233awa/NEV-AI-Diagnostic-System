import { nextTick, ref, shallowRef } from 'vue'

/** 什亭之匣启动转场（BA-Motion v0.8.0，UMD，按需注入，不进主包）。 */
type MotionId = 'arona' | 'plana'

interface MotionApi {
  play(
    ctx: CanvasRenderingContext2D,
    id: MotionId,
    opts?: { speed?: number; fit?: 'contain' | 'cover'; onCovered?: () => unknown },
  ): { cancel(): void; finished: Promise<string> }
  prefersReducedMotion(): boolean
}

const SCRIPT_SRC = '/ba/ba-motion.js'
const MAX_DPR = 2

const active = ref(false)
const canvasRef = shallowRef<HTMLCanvasElement | null>(null)
let scriptLoading: Promise<MotionApi> | null = null

function loadMotion(): Promise<MotionApi> {
  if (scriptLoading) return scriptLoading
  scriptLoading = new Promise<MotionApi>((resolve, reject) => {
    const script = document.createElement('script')
    script.src = SCRIPT_SRC
    script.async = true
    script.onload = () => {
      const api = (window as unknown as { BAMotion?: MotionApi }).BAMotion
      if (api) resolve(api)
      else reject(new Error('BAMotion 未挂载到 window'))
    }
    script.onerror = () => {
      scriptLoading = null
      reject(new Error('转场脚本加载失败'))
    }
    document.head.append(script)
  })
  return scriptLoading
}

function resize(): void {
  const el = canvasRef.value
  if (!el) return
  const dpr = Math.min(window.devicePixelRatio || 1, MAX_DPR)
  el.width = Math.max(1, Math.round(el.clientWidth * dpr))
  el.height = Math.max(1, Math.round(el.clientHeight * dpr))
}

/**
 * 播放什亭之匣启动转场：碎片三角收拢 → 满屏徽记幕板 → 向中线压扁揭开。
 * 幕板盖住页面的瞬间执行 `onCovered`（换肤或导航），完成后再揭开；减少动态效果时直接执行。
 */
export async function playBaBoot(onCovered: () => unknown): Promise<void> {
  active.value = true
  await nextTick()
  try {
    const motion = await loadMotion()
    if (motion.prefersReducedMotion()) {
      await onCovered()
      return
    }
    resize()
    window.addEventListener('resize', resize)
    const ctx = canvasRef.value?.getContext('2d')
    if (!ctx) {
      await onCovered()
      return
    }
    const id: MotionId = Math.random() < 0.5 ? 'arona' : 'plana'
    const animation = motion.play(ctx, id, { fit: 'cover', onCovered })
    await animation.finished
  } finally {
    window.removeEventListener('resize', resize)
    active.value = false
  }
}

export function useBaBoot() {
  return { active, canvasRef }
}
