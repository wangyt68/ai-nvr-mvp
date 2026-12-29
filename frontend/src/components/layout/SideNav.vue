<template>
  <nav class="side-nav">
    <div
      v-for="item in items"
      :key="item.path"
      class="nav-item"
      :class="{ active: isActive(item.path), disabled: !item.visible }"
      :title="item.visible ? item.label : '当前账号无此入口权限'"
      @click="onPick(item)"
    >
      <el-icon :size="18"><component :is="item.icon" /></el-icon>
      <span>{{ item.label }}</span>
      <el-tooltip v-if="!item.visible" content="当前账号无此入口权限（展示层收敛，以后端校验为准）" placement="right">
        <el-icon class="lock-icon" :size="12"><Lock /></el-icon>
      </el-tooltip>
    </div>
    <div class="nav-foot muted">
      传统 GUI 与 AI 助手双轨并行<br />
      AI 故障时本界面 100% 可用
    </div>
  </nav>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Lock } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

/** 6 个一级入口（MVP-01B §1.3），展示层按角色收敛，后端为最终裁决 */
const items = computed(() => [
  { path: '/preview', label: '实时预览', icon: 'Monitor', visible: auth.can('preview') },
  { path: '/playback', label: '回放取证', icon: 'VideoPlay', visible: auth.can('playback') },
  { path: '/config', label: '通道管理', icon: 'Setting', visible: auth.can('preview') },
  { path: '/events', label: '事件列表', icon: 'Odometer', visible: auth.can('playback') || auth.can('preview') },
  {
    path: '/insights',
    label: '智能洞察',
    icon: 'DataLine',
    visible: auth.can('playback') || auth.can('config') || auth.can('export'),
  },
  { path: '/system', label: '系统与存储', icon: 'DataAnalysis', visible: auth.isLoggedIn },
  {
    path: '/audit',
    label: '审计日志',
    icon: 'Document',
    visible: auth.can('export') || auth.can('config'),
  },
])

function isActive(path: string): boolean {
  return route.path === path || route.path.startsWith(`${path}/`)
}

function onPick(item: { path: string; visible: boolean }): void {
  if (!item.visible) return
  router.push(item.path)
}
</script>

<style scoped>
.side-nav {
  width: var(--layout-sidenav);
  flex-shrink: 0;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-subtle);
  display: flex;
  flex-direction: column;
  padding-top: var(--space-2);
}
.nav-item {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  height: var(--row-height);
  padding: 0 var(--space-4);
  cursor: pointer;
  color: var(--text-secondary);
  border-left: 3px solid transparent;
  font-size: var(--fs-body);
  user-select: none;
}
.nav-item:hover:not(.disabled) { background: var(--bg-hover); color: var(--text-primary); }
.nav-item.active {
  background: var(--primary-soft);
  color: var(--text-primary);
  border-left-color: var(--primary);
  font-weight: 600;
}
.nav-item.disabled { opacity: 0.45; cursor: not-allowed; }
.lock-icon { margin-left: auto; }
.nav-foot {
  margin-top: auto;
  padding: var(--space-4);
  border-top: 1px solid var(--border-subtle);
  line-height: 1.5;
}
</style>
