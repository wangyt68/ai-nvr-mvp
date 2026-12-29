<template>
  <div class="events-page">
    <div class="page-header">
      <h1 class="page-title">事件列表</h1>
      <span class="muted">时间 / 通道 / 事件类型 / 处理状态筛选，支持确认与忽略</span>
    </div>

    <div class="filter-bar card-surface">
      <div class="quick-ranges">
        <span class="muted">时间范围：</span>
        <el-radio-group v-model="quickRange" size="small" @change="applyQuickRange">
          <el-radio-button value="1h">近 1h</el-radio-button>
          <el-radio-button value="24h">近 24h</el-radio-button>
          <el-radio-button value="7d">近 7 天</el-radio-button>
          <el-radio-button value="custom">自定义</el-radio-button>
        </el-radio-group>
      </div>
      <div v-if="quickRange === 'custom'" class="custom-range">
        <el-date-picker v-model="startMs" type="datetime" value-format="x" placeholder="开始" size="small" />
        <span>至</span>
        <el-date-picker v-model="endMs" type="datetime" value-format="x" placeholder="结束" size="small" />
      </div>
      <el-select v-model="channelIds" multiple collapse-tags placeholder="通道（全部）" size="small" style="width: 200px">
        <el-option v-for="ch in preview.channels" :key="ch.id" :label="`${ch.name} (CH${String(ch.id).padStart(2, '0')})`" :value="ch.id" />
      </el-select>
      <el-select v-model="types" multiple collapse-tags placeholder="事件类型" size="small" style="width: 180px">
        <el-option v-for="(label, key) in TYPE_LABEL" :key="key" :label="label" :value="key" />
      </el-select>
      <el-select v-model="ackStatus" placeholder="处理状态" size="small" clearable style="width: 120px">
        <el-option label="待处理" value="pending" />
        <el-option label="已确认" value="acknowledged" />
        <el-option label="已忽略" value="ignored" />
      </el-select>
      <el-input v-model="keyword" size="small" placeholder="关键词（通道名/详情）" clearable style="width: 180px" />
      <el-button size="small" type="primary" @click="load(1)">查询</el-button>
      <el-button size="small" @click="resetFilters">重置筛选</el-button>
    </div>

    <div class="table-toolbar" v-if="auth.can('config')">
      <el-button size="small" :disabled="selection.length === 0" @click="batchAck('acknowledged')">批量确认</el-button>
      <el-button size="small" :disabled="selection.length === 0" @click="batchAck('ignored')">批量忽略</el-button>
      <span class="muted">已选 {{ selection.length }} 项</span>
    </div>

    <el-table :data="items" border size="small" v-loading="loading" @selection-change="selection = $event" @sort-change="onSortChange">
      <el-table-column v-if="auth.can('config')" type="selection" width="44" />
      <el-table-column prop="id" label="事件 ID" width="110">
        <template #default="{ row }"><span class="mono copyable" @click="copyId(row.id)">{{ row.id }}</span></template>
      </el-table-column>
      <el-table-column prop="ts" label="发生时间" width="180" sortable="custom">
        <template #default="{ row }"><span class="mono">{{ formatDateTime(row.ts) }}</span></template>
      </el-table-column>
      <el-table-column label="通道" width="160">
        <template #default="{ row }">
          <el-button link type="primary" size="small" @click="goPlayback(row.channel_id)">
            {{ channelName(row.channel_id) }} (CH{{ String(row.channel_id).padStart(2, '0') }})
          </el-button>
        </template>
      </el-table-column>
      <el-table-column label="事件类型" width="130">
        <template #default="{ row }">
          <span class="type-tag" :class="`sev-${row.severity}`">{{ TYPE_LABEL[row.type] || row.type }}</span>
        </template>
      </el-table-column>
      <el-table-column label="处理状态" width="110">
        <template #default="{ row }"><StatusPill :status="row.ack_status" /></template>
      </el-table-column>
      <el-table-column prop="description" label="详情" min-width="180" show-overflow-tooltip />
      <el-table-column v-if="auth.can('config')" label="操作" width="150" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" size="small" @click="handleAck(row.id, 'acknowledged')">确认</el-button>
          <el-button link size="small" @click="handleAck(row.id, 'ignored')">忽略</el-button>
          <el-button link size="small" @click="openDetail(row)">详情</el-button>
        </template>
      </el-table-column>
    </el-table>

    <EmptyState
      v-if="!loading && items.length === 0"
      :title="hasFilters ? '没有符合条件的事件' : '当前时间范围内没有事件'"
    >
      <el-button v-if="hasFilters" size="small" @click="resetFilters">重置筛选</el-button>
    </EmptyState>

    <div class="pagination-row">
      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :total="total"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        @size-change="load(1)"
        @current-change="load(page)"
      />
    </div>

    <el-drawer v-model="detailVisible" title="事件详情" size="420px">
      <el-descriptions v-if="detailRow" :column="1" border size="small">
        <el-descriptions-item label="事件 ID"><span class="mono">{{ detailRow.id }}</span></el-descriptions-item>
        <el-descriptions-item label="发生时间">{{ formatDateTime(detailRow.ts) }}</el-descriptions-item>
        <el-descriptions-item label="通道">{{ channelName(detailRow.channel_id) }}</el-descriptions-item>
        <el-descriptions-item label="类型">{{ TYPE_LABEL[detailRow.type] || detailRow.type }}</el-descriptions-item>
        <el-descriptions-item label="级别">{{ detailRow.severity }}</el-descriptions-item>
        <el-descriptions-item label="状态">{{ detailRow.ack_status }}</el-descriptions-item>
        <el-descriptions-item label="摘要">{{ detailRow.description }}</el-descriptions-item>
      </el-descriptions>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import StatusPill from '@/components/common/StatusPill.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { eventsApi, type EventQuery } from '@/api/config'
import { useAuthStore } from '@/stores/auth'
import { usePreviewStore } from '@/stores/preview'
import { recentRange, formatDateTime } from '@/utils/time'
import type { EventItem } from '@/types/business'

const router = useRouter()
const auth = useAuthStore()
const preview = usePreviewStore()

const TYPE_LABEL: Record<string, string> = {
  motion_detection: '移动侦测',
  video_loss: '视频丢失',
  device_offline: '设备离线',
  disk_error: '磁盘异常',
  illegal_login: '非法登录',
}

const quickRange = ref<'1h' | '24h' | '7d' | 'custom'>('24h')
const startMs = ref(recentRange(24).start)
const endMs = ref(recentRange(24).end)
const channelIds = ref<number[]>([])
const types = ref<string[]>([])
const ackStatus = ref('')
const keyword = ref('')
const sortOrder = ref<'desc' | 'asc'>('desc')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const items = ref<EventItem[]>([])
const selection = ref<EventItem[]>([])
const loading = ref(false)
const detailRow = ref<EventItem | null>(null)
const detailVisible = ref(false)

const hasFilters = computed(() =>
  channelIds.value.length > 0 || types.value.length > 0 || !!ackStatus.value || !!keyword.value,
)

function applyQuickRange(): void {
  const hours = quickRange.value === '1h' ? 1 : quickRange.value === '7d' ? 168 : 24
  const r = recentRange(hours)
  startMs.value = r.start
  endMs.value = r.end
  load(1)
}

function resetFilters(): void {
  quickRange.value = '24h'
  applyQuickRange()
  channelIds.value = []
  types.value = []
  ackStatus.value = ''
  keyword.value = ''
  load(1)
}

function buildQuery(): EventQuery {
  return {
    start: startMs.value,
    end: endMs.value,
    page: page.value,
    page_size: pageSize.value,
    channel_ids: channelIds.value.length ? channelIds.value : undefined,
    type: types.value.length ? types.value.join(',') : undefined,
    status: ackStatus.value || undefined,
    keyword: keyword.value || undefined,
    sort: sortOrder.value,
  }
}

async function load(targetPage = page.value): Promise<void> {
  page.value = targetPage
  loading.value = true
  try {
    const res = await eventsApi.list(buildQuery())
    items.value = res.events || []
    total.value = res.total ?? items.value.length
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '事件列表加载失败')
  } finally {
    loading.value = false
  }
}

function onSortChange(sort: { order?: string | null }): void {
  sortOrder.value = sort.order === 'ascending' ? 'asc' : 'desc'
  load(1)
}

function channelName(id: number): string {
  return preview.channels.find((c) => c.id === id)?.name || `${id} 号通道`
}

async function handleAck(eventId: number, status: 'acknowledged' | 'ignored'): Promise<void> {
  try {
    await eventsApi.ack(eventId, status)
    ElMessage.success('操作已保存')
    await load(page.value)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '处理失败')
  }
}
async function batchAck(status: 'acknowledged' | 'ignored'): Promise<void> {
  try {
    await Promise.all(selection.value.map((r) => eventsApi.ack(r.id, status)))
    ElMessage.success('批量处理完成')
    await load(1)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '批量处理失败')
  }
}
function openDetail(row: EventItem): void {
  detailRow.value = row
  detailVisible.value = true
}
function goPlayback(channelId: number): void {
  router.push({ path: '/playback', query: { channel_id: String(channelId) } })
}
function copyId(id: number): void {
  void navigator.clipboard?.writeText(String(id))
  ElMessage.success('事件 ID 已复制')
}

onMounted(() => {
  preview.loadChannels()
  load(1)
})
</script>

<style scoped>
.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-3);
}
.quick-ranges, .custom-range { display: inline-flex; align-items: center; gap: var(--space-2); }
.table-toolbar { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); }
.pagination-row { display: flex; justify-content: flex-end; margin-top: var(--space-3); }
.copyable { cursor: pointer; color: var(--text-secondary); }
.copyable:hover { color: var(--primary); }
.type-tag { display: inline-block; padding: 2px 8px; border-radius: var(--radius-pill); font-size: var(--fs-aux); }
.sev-info { background: var(--info-soft); color: var(--info); }
.sev-warning { background: var(--warning-soft); color: var(--warning); }
.sev-critical { background: var(--danger-soft); color: var(--danger); }
</style>
