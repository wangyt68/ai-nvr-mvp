<template>
  <div class="system-page">
    <div class="page-header">
      <h1 class="page-title">系统与存储</h1>
      <el-button size="small" @click="refresh">刷新状态</el-button>
    </div>

    <el-alert
      v-if="preview.storageWarning"
      type="error"
      :closable="false"
      show-icon
      :title="E11_TEXT"
    />

    <el-tabs v-model="activeTab">
      <!-- 存储状态（FR-03 / FR-06 / E-11） -->
      <el-tab-pane label="存储状态" name="storage">
        <div v-if="storage" class="storage-grid">
          <MetricCard
            title="总容量"
            :display="`${storage.capacity_gb} GB`"
            tone="primary"
          />
          <MetricCard
            title="剩余容量"
            :display="`${storage.free_gb} GB`"
            :tone="storage.warning ? 'danger' : 'success'"
          />
          <MetricCard
            title="剩余可录时长"
            :display="formatDurationHours(storage.usable_record_hours)"
            :tone="storage.warning ? 'warning' : 'success'"
            :caliber="storage.caliber_note || '剩余可录时长按当前码率与可用容量估算'"
          />
          <MetricCard
            title="满盘告警"
            :display="storage.warning ? '告警中' : '正常'"
            :tone="storage.warning ? 'danger' : 'success'"
            caliber="存储余量低于阈值（估算 10%）时触发 E-11 告警，并提示循环覆盖风险"
          />
        </div>
        <EmptyState v-else title="存储状态暂不可用" description="请检查媒体存储服务连接后重试" />
        <div class="notice-card is-info mt">
          <strong>循环覆盖说明：</strong>满盘时按循环覆盖策略写入；余量不足时可能提前覆盖旧录像，请留意存储状态（FR-03 / E-11）
        </div>
      </el-tab-pane>

      <!-- 用户与权限（仅管理员） -->
      <el-tab-pane label="用户与权限" name="users">
        <div v-if="!auth.isAdmin()" class="notice-card is-warning">{{ E06_TEXT }}</div>
        <el-table v-else :data="users" border size="small">
          <el-table-column prop="username" label="用户名" width="140" />
          <el-table-column prop="display_name" label="显示名" width="140" />
          <el-table-column prop="role" label="角色" width="110" />
          <el-table-column prop="status" label="状态" width="100">
            <template #default="{ row }"><StatusPill :status="row.status" /></template>
          </el-table-column>
          <el-table-column label="最近登录" width="180">
            <template #default="{ row }"><span class="mono">{{ formatDateTime(row.last_login_at) }}</span></template>
          </el-table-column>
          <el-table-column label="通道授权">
            <template #default>在「通道管理 → 用户与权限」中配置</template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <!-- 系统信息（NTP / 版本 / 主链路状态） -->
      <el-tab-pane label="系统信息" name="info">
        <el-descriptions :column="2" border size="small" class="info-desc">
          <el-descriptions-item label="录像主链路">独立进程运行，不依赖 AI（FR-07）</el-descriptions-item>
          <el-descriptions-item label="AI 助手状态">
            {{ chat.aiStatus.message || (chat.aiStatus.available ? '在线' : '恢复中') }}
          </el-descriptions-item>
          <el-descriptions-item label="NTP 时间同步">已同步（epoch ms UTC → 本地时区展示）</el-descriptions-item>
          <el-descriptions-item label="系统版本">{{ health.version || 'AI-NVR MVP 0.1.0' }}</el-descriptions-item>
          <el-descriptions-item label="在线通道">{{ preview.onlineCount }} / {{ preview.channels.length }}</el-descriptions-item>
          <el-descriptions-item label="最大通道数">≤ 8 路（P1 建议默认）</el-descriptions-item>
        </el-descriptions>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import MetricCard from '@/components/common/MetricCard.vue'
import StatusPill from '@/components/common/StatusPill.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { systemApi } from '@/api/system'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { usePreviewStore } from '@/stores/preview'
import { formatDateTime, formatDurationHours } from '@/utils/time'
import { ERROR_PRESENTATION } from '@/utils/error-map'
import type { SystemHealth, SystemUser } from '@/types/business'

const auth = useAuthStore()
const chat = useChatStore()
const preview = usePreviewStore()

const E11_TEXT = ERROR_PRESENTATION.STORAGE_FULL.title
const E06_TEXT = ERROR_PRESENTATION.FORBIDDEN.title

const activeTab = ref('storage')
const users = ref<SystemUser[]>([])
const health = ref<SystemHealth>({})
const storage = computed(() => preview.storageStatus)

async function refresh(): Promise<void> {
  await Promise.all([preview.loadStatus(), loadExtra()])
}
async function loadExtra(): Promise<void> {
  try { health.value = await systemApi.health() } catch { /* ignore */ }
  if (auth.isAdmin()) {
    try { users.value = await systemApi.users() } catch { users.value = [] }
  }
}
onMounted(refresh)
</script>

<style scoped>
.storage-grid { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.mt { margin-top: var(--space-4); }
.info-desc { max-width: 760px; }
</style>
