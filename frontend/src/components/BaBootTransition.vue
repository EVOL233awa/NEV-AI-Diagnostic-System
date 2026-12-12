<script setup lang="ts">
import { useBaBoot } from '../composables/useBaBoot'

const { active, canvasRef } = useBaBoot()
</script>

<template>
  <canvas v-if="active" ref="canvasRef" class="ba-boot" aria-hidden="true"></canvas>
</template>

<style>
/* 覆盖在业务区上方（含 Element Plus 的消息与弹层）：只负责显示，不拦截输入，也不参与焦点顺序 */
.ba-boot {
  position: fixed;
  inset: 0;
  inline-size: 100vw;
  block-size: 100vh;
  block-size: 100dvh;
  z-index: 2147483000;
  pointer-events: none;
}
</style>
