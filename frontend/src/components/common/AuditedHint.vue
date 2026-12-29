<template>
  <span v-if="audited" class="audited-hint" title="拒绝/拦截/取消与执行结果均写入不可篡改审计日志（FR-18/M5）">
    <el-icon :size="12"><DocumentChecked /></el-icon>
    已记入审计
  </span>
</template>

<script setup lang="ts">
import { DocumentChecked } from '@element-plus/icons-vue'

defineProps<{ audited?: boolean | null }>()
</script>
