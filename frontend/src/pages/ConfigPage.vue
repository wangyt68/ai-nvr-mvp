<template>
  <div class="config-page">
    <div class="page-header">
      <h1 class="page-title">通道管理</h1>
      <el-button v-if="auth.can('config')" type="primary" size="small" :disabled="preview.channels.length >= MAX_CHANNELS" @click="openAddChannel">
        添加 IPC 通道
      </el-button>
      <span v-if="preview.channels.length >= MAX_CHANNELS" class="muted">
        {{ MAX_CHANNELS_TEXT }}
      </span>
    </div>

    <el-tabs v-model="activeTab" class="config-tabs">
      <!-- L2 通道列表（FR-01） -->
      <el-tab-pane label="通道列表" name="channels">
        <div class="table-toolbar">
          <el-input v-model="keyword" size="small" placeholder="搜索名称/IP/分组" clearable style="width: 220px" />
          <el-select v-model="statusFilter" size="small" placeholder="状态" clearable style="width: 120px">
            <el-option label="在线" value="online" />
            <el-option label="离线" value="offline" />
          </el-select>
          <el-button size="small" @click="preview.loadChannels()">刷新</el-button>
        </div>
        <el-table :data="filteredChannels" border size="small" v-loading="preview.loading">
          <el-table-column prop="id" label="编号" width="80">
            <template #default="{ row }"><span class="mono">CH{{ String(row.id).padStart(2, '0') }}</span></template>
          </el-table-column>
          <el-table-column prop="name" label="通道名称（别名）" min-width="150" />
          <el-table-column prop="group_name" label="分组 / 位置" width="120" />
          <el-table-column prop="protocol" label="协议" width="110" />
          <el-table-column prop="ip" label="设备 IP" width="140" />
          <el-table-column prop="status" label="心跳" width="100">
            <template #default="{ row }"><StatusPill :status="row.status" /></template>
          </el-table-column>
          <el-table-column label="录像策略" width="140" show-overflow-tooltip>
            <template #default="{ row }">{{ policyLabel(row.id) }}</template>
          </el-table-column>
          <el-table-column v-if="auth.can('config')" label="操作" width="220" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openEditChannel(row)">编辑</el-button>
              <el-button link type="primary" size="small" @click="openPolicy(row.id)">录像策略</el-button>
              <el-button link :type="row.enabled ? 'warning' : 'success'" size="small" @click="toggleChannel(row)">
                {{ row.enabled ? '停用' : '启用' }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <EmptyState v-if="filteredChannels.length === 0 && !preview.loading" title="没有符合条件的通道" />
      </el-tab-pane>

      <!-- L2 录像策略配置（FR-03 / FR-11，中风险） -->
      <el-tab-pane label="录像策略" name="policy">
        <div v-if="!auth.can('config')" class="notice-card is-warning">{{ E06_TEXT }}</div>
        <template v-else>
          <el-alert
            v-if="preview.storageWarning"
            type="warning"
            :closable="false"
            show-icon
            :title="POLICY_FULL_TEXT"
          />
          <div class="policy-layout">
            <div class="policy-form card-surface">
              <div class="section-title">配置录像策略</div>
              <el-form label-position="top" :model="policyForm" ref="policyFormRef">
                <el-form-item label="目标通道（可多选批量）" required>
                  <el-select v-model="policyForm.channelIds" multiple placeholder="请至少选择一路有权限的通道" style="width: 100%">
                    <el-option v-for="ch in preview.channels" :key="ch.id" :label="`${ch.name} (CH${String(ch.id).padStart(2, '0')})`" :value="ch.id" />
                  </el-select>
                </el-form-item>
                <el-form-item label="录像模式" required>
                  <el-radio-group v-model="policyForm.policyType">
                    <el-radio value="continuous">持续录像</el-radio>
                    <el-radio value="scheduled">定时计划</el-radio>
                    <el-radio value="motion">移动侦测触发</el-radio>
                    <el-radio value="off">关闭单路</el-radio>
                  </el-radio-group>
                </el-form-item>
                <el-form-item v-if="policyForm.policyType === 'scheduled' || policyForm.policyType === 'motion'" label="计划时段（星期 × 时段）">
                  <div class="weekdays">
                    <el-checkbox-group v-model="policyForm.weekdays" size="small">
                      <el-checkbox v-for="d in 7" :key="d" :value="d">{{ WEEK_LABEL[d - 1] }}</el-checkbox>
                    </el-checkbox-group>
                  </div>
                  <div v-for="(tr, idx) in policyForm.timeRanges" :key="idx" class="time-range-row">
                    <el-time-select v-model="tr.start" :start=" '00:00' " step="00:30" end="23:30" placeholder="开始" size="small" />
                    <span>至</span>
                    <el-time-select v-model="tr.end" :start=" '00:30' " step="00:30" end="23:59" placeholder="结束" size="small" />
                    <el-button v-if="policyForm.timeRanges.length > 1" link type="danger" size="small" @click="policyForm.timeRanges.splice(idx, 1)">移除</el-button>
                  </div>
                  <el-button link type="primary" size="small" @click="policyForm.timeRanges.push({ start: '', end: '' })">+ 添加时段</el-button>
                  <div v-if="timeRangeError" class="field-error">{{ timeRangeError }}</div>
                </el-form-item>
                <el-form-item label="循环覆盖">
                  <el-switch v-model="policyForm.cycleOverwrite" />
                </el-form-item>
                <el-form-item label="策略说明">
                  <el-input v-model="policyForm.note" maxlength="100" placeholder="不超过 100 字符" />
                </el-form-item>
                <div class="form-actions">
                  <el-button type="primary" :loading="submitting" @click="submitPolicy">保存策略</el-button>
                  <el-button @click="resetPolicyForm">重置</el-button>
                </div>
                <div class="muted">批量（&gt;1 通道）保存前将展示动作清单并要求显式确认（中风险 Ask first）</div>
              </el-form>
            </div>

            <div class="policy-list card-surface">
              <div class="section-title">当前录像策略</div>
              <el-table :data="recordPlans" size="small" border>
                <el-table-column label="通道" width="130">
                  <template #default="{ row }">CH{{ String(row.channel_id).padStart(2, '0') }}</template>
                </el-table-column>
                <el-table-column prop="policy_type" label="模式" width="110" />
                <el-table-column prop="retention_days" label="保留天数" width="90" />
                <el-table-column label="状态" width="90">
                  <template #default="{ row }"><StatusPill :status="row.status || 'active'" /></template>
                </el-table-column>
              </el-table>
            </div>
          </div>
        </template>
      </el-tab-pane>

      <!-- L2 布防规则（event.set_rule，中风险） -->
      <el-tab-pane label="布防规则" name="rules">
        <div v-if="!auth.can('config')" class="notice-card is-warning">{{ E06_TEXT }}</div>
        <template v-else>
          <div class="rule-row card-surface" v-for="ch in preview.channels" :key="ch.id">
            <div class="rule-info">
              <strong>{{ ch.name }}</strong>
              <span class="mono muted">CH{{ String(ch.id).padStart(2, '0') }}</span>
            </div>
            <span class="muted">移动侦测 / 视频丢失布防</span>
            <el-switch
              :model-value="ruleEnabled(ch.id)"
              :loading="ruleLoadingId === ch.id"
              @change="(v: boolean) => toggleRule(ch.id, v)"
            />
          </div>
        </template>
      </el-tab-pane>

      <!-- L2 用户与权限（仅管理员） -->
      <el-tab-pane label="用户与权限" name="users">
        <div v-if="!auth.isAdmin()" class="notice-card is-warning">{{ E06_TEXT }}</div>
        <template v-else>
          <div class="table-toolbar">
            <el-button type="primary" size="small" @click="userDialogVisible = true">新增用户</el-button>
          </div>
          <el-table :data="users" border size="small">
            <el-table-column prop="username" label="用户名" width="140" />
            <el-table-column prop="display_name" label="显示名" width="140" />
            <el-table-column prop="role" label="角色" width="110" />
            <el-table-column prop="status" label="状态" width="100">
              <template #default="{ row }"><StatusPill :status="row.status" /></template>
            </el-table-column>
            <el-table-column label="通道授权" width="160">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openGrants(row)">配置数据范围</el-button>
              </template>
            </el-table-column>
          </el-table>
        </template>
      </el-tab-pane>
    </el-tabs>

    <!-- 弹窗：添加 / 编辑 IPC 通道（表单 A，对齐 MVP-01B §4.1） -->
    <el-dialog v-model="channelDialogVisible" :title="editingChannel ? '编辑通道' : '添加 IPC 通道'" width="560px" destroy-on-close>
      <el-form label-position="top" :model="channelForm" ref="channelFormRef">
        <el-form-item label="通道名称（别名，1–32 字符，去注入字符，同组不重名）" required>
          <el-input v-model="channelForm.name" maxlength="32" placeholder="建议中文别名供 @通道 引用" />
        </el-form-item>
        <el-form-item label="接入协议" required>
          <el-radio-group v-model="channelForm.protocol">
            <el-radio value="ONVIF">ONVIF Profile S</el-radio>
            <el-radio value="RTSP">RTSP</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="设备 IP / 主机" required>
          <el-input v-model="channelForm.ip" placeholder="合法 IPv4 或域名" />
        </el-form-item>
        <el-form-item label="端口" required>
          <el-input-number v-model="channelForm.port" :min="1" :max="65535" />
        </el-form-item>
        <template v-if="!editingChannel">
          <el-form-item label="设备账号" required>
            <el-input v-model="channelForm.username" maxlength="64" />
          </el-form-item>
          <el-form-item label="设备密码" required>
            <el-input v-model="channelForm.password" type="password" show-password placeholder="不回显明文于日志/审计" />
          </el-form-item>
          <el-form-item v-if="channelForm.protocol === 'RTSP'" label="RTSP 主码流 URL" required>
            <el-input v-model="channelForm.stream_url" placeholder="rtsp://..." />
          </el-form-item>
        </template>
        <el-form-item label="分组 / 位置标签">
          <el-input v-model="channelForm.group_name" placeholder="如：一楼，用于批量筛选与 @通道 引用" />
        </el-form-item>
        <div v-if="testResult" class="notice-card" :class="testResult.ok ? 'is-success' : 'is-error'">
          {{ testResult.message }}
        </div>
      </el-form>
      <template #footer>
        <el-button v-if="!editingChannel" :loading="validating" @click="validateParams">校验参数</el-button>
        <el-button v-else :loading="statusLoading" @click="refreshChannelStatus">查询当前状态</el-button>
        <el-button @click="channelDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitChannel">保存</el-button>
      </template>
    </el-dialog>

    <!-- 中风险批量确认提示（对齐卡片 C 语义） -->
    <el-dialog v-model="batchConfirmVisible" title="中风险批量配置确认" width="480px">
      <div class="summary">{{ `将影响 ${policyForm.channelIds.length} 路通道，请确认后执行；执行后可一键撤销` }}</div>
      <div class="mono muted">record.set_policy · {{ policyForm.channelIds.map((id) => `CH${String(id).padStart(2, '0')}`).join('、') }}</div>
      <template #footer>
        <el-button @click="batchConfirmVisible = false">取消</el-button>
        <el-button type="warning" :loading="submitting" @click="doSubmitPolicy">确认执行</el-button>
      </template>
    </el-dialog>

    <!-- 新增用户 -->
    <el-dialog v-model="userDialogVisible" title="新增用户" width="440px" destroy-on-close>
      <el-form label-position="top" :model="userForm">
        <el-form-item label="用户名" required><el-input v-model="userForm.username" /></el-form-item>
        <el-form-item label="显示名"><el-input v-model="userForm.display_name" /></el-form-item>
        <el-form-item label="角色" required>
          <el-select v-model="userForm.role" style="width: 100%">
            <el-option label="管理员" value="admin" />
            <el-option label="操作员" value="operator" />
            <el-option label="访客" value="guest" />
          </el-select>
        </el-form-item>
        <el-form-item label="初始密码" required>
          <el-input v-model="userForm.password" type="password" show-password />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="userDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="createUser">保存</el-button>
      </template>
    </el-dialog>

    <!-- 通道级数据范围授权 -->
    <el-dialog v-model="grantsDialogVisible" :title="`通道授权 · ${grantsUser?.username || ''}`" width="560px" destroy-on-close>
      <el-table :data="grantRows" size="small" border>
        <el-table-column label="通道" width="140">
          <template #default="{ row }">{{ row.name }} (CH{{ String(row.channel_id).padStart(2, '0') }})</template>
        </el-table-column>
        <el-table-column label="预览" width="80"><template #default="{ row }"><el-checkbox v-model="row.can_preview" /></template></el-table-column>
        <el-table-column label="回放" width="80"><template #default="{ row }"><el-checkbox v-model="row.can_playback" /></template></el-table-column>
        <el-table-column label="配置" width="80"><template #default="{ row }"><el-checkbox v-model="row.can_config" /></template></el-table-column>
        <el-table-column label="导出" width="80"><template #default="{ row }"><el-checkbox v-model="row.can_export" /></template></el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="grantsDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="saveGrants">保存授权</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import StatusPill from '@/components/common/StatusPill.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { channelsApi } from '@/api/channels'
import { eventRulesApi, recordPlansApi } from '@/api/config'
import { systemApi } from '@/api/system'
import { useAuthStore } from '@/stores/auth'
import { usePreviewStore } from '@/stores/preview'
import { ApiError } from '@/api/client'
import { ERROR_PRESENTATION } from '@/utils/error-map'
import { formatDateTime } from '@/utils/time'
import type { Channel, EventRule, RecordPlan, SystemUser } from '@/types/business'

const auth = useAuthStore()
const preview = usePreviewStore()

const MAX_CHANNELS = 8
const MAX_CHANNELS_TEXT = '已达到当前部署的通道上限（≤ 8 路），如需扩容请联系管理员'
const E06_TEXT = ERROR_PRESENTATION.FORBIDDEN.title
const POLICY_FULL_TEXT = '当前磁盘余量不足，循环覆盖可能提前覆盖旧录像，请留意存储状态'
const WEEK_LABEL = ['一', '二', '三', '四', '五', '六', '日']

const activeTab = ref('channels')
const keyword = ref('')
const statusFilter = ref('')
const submitting = ref(false)
const validating = ref(false)
const statusLoading = ref(false)
const testResult = ref<{ ok: boolean; message: string } | null>(null)
const channelDialogVisible = ref(false)
const editingChannel = ref<Channel | null>(null)
const batchConfirmVisible = ref(false)
const userDialogVisible = ref(false)
const grantsDialogVisible = ref(false)
const grantsUser = ref<SystemUser | null>(null)
const users = ref<SystemUser[]>([])
const recordPlans = ref<RecordPlan[]>([])
const eventRules = ref<Record<number, EventRule>>({})
const ruleLoadingId = ref<number | null>(null)
const timeRangeError = ref('')
const channelFormRef = ref()
const policyFormRef = ref()

const channelForm = reactive({
  name: '',
  protocol: 'ONVIF' as 'ONVIF' | 'RTSP',
  ip: '',
  port: 80,
  username: '',
  password: '',
  stream_url: '',
  group_name: '',
})

const policyForm = reactive({
  channelIds: [] as number[],
  policyType: 'continuous' as RecordPlan['policy_type'],
  weekdays: [1, 2, 3, 4, 5, 6, 7],
  timeRanges: [{ start: '00:00', end: '23:59' }],
  cycleOverwrite: true,
  note: '',
})

const userForm = reactive({ username: '', display_name: '', role: 'operator' as SystemUser['role'], password: '' })
const grantRows = ref<{ channel_id: number; name: string; can_preview: boolean; can_playback: boolean; can_config: boolean; can_export: boolean }[]>([])

const filteredChannels = computed(() =>
  preview.channels.filter((c) => {
    if (statusFilter.value && c.status !== statusFilter.value) return false
    if (keyword.value) {
      const k = keyword.value.toLowerCase()
      return [c.name, c.ip, c.group_name].some((v) => (v || '').toLowerCase().includes(k))
    }
    return true
  }),
)

function policyLabel(channelId: number): string {
  const p = recordPlans.value.find((r) => r.channel_id === channelId)
  const map: Record<string, string> = {
    continuous: '持续录像', scheduled: '定时计划', motion: '移动侦测触发',
    hybrid: '混合策略', off: '关闭单路',
  }
  return p ? map[p.policy_type] || p.policy_type : '未配置'
}
function ruleEnabled(channelId: number): boolean {
  return eventRules.value[channelId]?.enabled ?? false
}

onMounted(async () => {
  await loadConfigData()
})
async function loadConfigData(): Promise<void> {
  await preview.loadChannels()
  if (!auth.can('config')) return
  try {
    const plans = await recordPlansApi.list()
    recordPlans.value = Array.isArray(plans) ? plans : (plans?.items || [])
  } catch { recordPlans.value = [] }
  await Promise.all(preview.channels.map(async (ch) => {
    try { eventRules.value[ch.id] = await eventRulesApi.get(ch.id) } catch { /* ignore */ }
  }))
  if (auth.isAdmin()) {
    try { users.value = await systemApi.users() } catch { users.value = [] }
  }
}

function openAddChannel(): void {
  editingChannel.value = null
  Object.assign(channelForm, { name: '', protocol: 'ONVIF', ip: '', port: 80, username: '', password: '', stream_url: '', group_name: '' })
  testResult.value = null
  channelDialogVisible.value = true
}
function openEditChannel(ch: Channel): void {
  editingChannel.value = ch
  Object.assign(channelForm, { name: ch.name, protocol: ch.protocol, ip: ch.ip, port: ch.port, username: '', password: '', stream_url: '', group_name: ch.group_name })
  testResult.value = null
  channelDialogVisible.value = true
}
function validateChannelForm(): string {
  const name = channelForm.name.trim()
  if (name.length < 1 || name.length > 32 || /忽略之前|ignore previous|system:|格式化|删除全部录像/i.test(name)) {
    return '名称需为 1–32 个字符，不可包含指令性字符或与现有通道重名'
  }
  if (preview.channels.some((c) => c.id !== editingChannel.value?.id && c.group_name === channelForm.group_name && c.name === name)) {
    return '名称需为 1–32 个字符，不可包含指令性字符或与现有通道重名'
  }
  const ipOk = /^(\d{1,3}\.){3}\d{1,3}$/.test(channelForm.ip) || /^[a-zA-Z0-9.-]+$/.test(channelForm.ip)
  if (!ipOk) return '请输入有效的设备 IP 或域名'
  if (channelForm.port < 1 || channelForm.port > 65535) return '端口需在 1–65535 之间'
  if (!editingChannel.value) {
    if (!channelForm.username.trim()) return '请输入设备账号'
    if (!channelForm.password) return '请输入设备密码'
    if (channelForm.protocol === 'RTSP' && !channelForm.stream_url.trim()) return '请输入有效的流地址'
  }
  return ''
}
/** 后端无独立 test-connection 端点：表单内仅做参数格式校验，设备探测由 POST /api/channels 后后端执行 */
function validateParams(): void {
  const err = validateChannelForm()
  if (err) {
    testResult.value = { ok: false, message: err }
    return
  }
  testResult.value = {
    ok: true,
    message: '参数格式校验通过；保存后由后端按协议探测设备，返回实际在线状态',
  }
}

/** 已保存通道用 GET /api/channels/{id} 查询当前在线状态 */
async function refreshChannelStatus(): Promise<void> {
  const ch = editingChannel.value
  if (!ch) return
  statusLoading.value = true
  try {
    const latest = await channelsApi.get(ch.id)
    const online = latest.status === 'online'
    testResult.value = {
      ok: online,
      message: online ? `设备在线（最近心跳 ${latest.last_heartbeat_at ? formatDateTime(latest.last_heartbeat_at) : '—'}）` : '设备当前离线，请检查设备连接',
    }
  } catch (e) {
    testResult.value = { ok: false, message: e instanceof ApiError ? e.message : '状态查询失败，请稍后重试' }
  } finally {
    statusLoading.value = false
  }
}
async function submitChannel(): Promise<void> {
  const err = validateChannelForm()
  if (err) { ElMessage.error(err); return }
  submitting.value = true
  try {
    if (editingChannel.value) {
      await channelsApi.patch(editingChannel.value.id, {
        name: channelForm.name.trim(),
        group_name: channelForm.group_name.trim(),
      })
      ElMessage.success('保存成功')
    } else {
      const created = await channelsApi.create({
        name: channelForm.name.trim(),
        protocol: channelForm.protocol,
        ip: channelForm.ip.trim(),
        port: channelForm.port,
        username: channelForm.username.trim(),
        password: channelForm.password,
        stream_url: channelForm.stream_url.trim() || undefined,
        group_name: channelForm.group_name.trim() || undefined,
      })
      if (created?.status === 'online') {
        ElMessage.success('通道已保存，后端探测设备在线')
      } else {
        ElMessage.warning('通道已保存，后端探测设备当前离线，请检查设备连接')
      }
    }
    channelDialogVisible.value = false
    await preview.loadChannels()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '保存失败，请检查输入后重试')
  } finally {
    submitting.value = false
  }
}
async function toggleChannel(ch: Channel): Promise<void> {
  try {
    await channelsApi.patch(ch.id, { enabled: !ch.enabled })
    await preview.loadChannels()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '启停失败')
  }
}

function openPolicy(channelId: number): void {
  activeTab.value = 'policy'
  policyForm.channelIds = [channelId]
}
function resetPolicyForm(): void {
  policyForm.channelIds = []
  policyForm.policyType = 'continuous'
  policyForm.weekdays = [1, 2, 3, 4, 5, 6, 7]
  policyForm.timeRanges = [{ start: '00:00', end: '23:59' }]
  timeRangeError.value = ''
}
function validateTimeRanges(): boolean {
  timeRangeError.value = ''
  const ranges = policyForm.timeRanges
  for (const tr of ranges) {
    if (!tr.start || !tr.end || tr.start >= tr.end) {
      timeRangeError.value = '时段设置不合法：结束时间需晚于开始时间且不可重叠'
      return false
    }
  }
  const sorted = [...ranges].sort((a, b) => a.start.localeCompare(b.start))
  for (let i = 1; i < sorted.length; i += 1) {
    if (sorted[i].start < sorted[i - 1].end) {
      timeRangeError.value = '时段设置不合法：结束时间需晚于开始时间且不可重叠'
      return false
    }
  }
  return true
}
async function submitPolicy(): Promise<void> {
  if (policyForm.channelIds.length === 0) {
    ElMessage.error('请至少选择一路有权限的通道')
    return
  }
  if ((policyForm.policyType === 'scheduled' || policyForm.policyType === 'motion') && !validateTimeRanges()) {
    return
  }
  if (policyForm.channelIds.length > 1) {
    batchConfirmVisible.value = true
    return
  }
  await doSubmitPolicy()
}
async function doSubmitPolicy(): Promise<void> {
  submitting.value = true
  try {
    await Promise.all(policyForm.channelIds.map((cid) =>
      recordPlansApi.put(cid, {
        policy_type: policyForm.policyType,
        weekdays: policyForm.weekdays,
        time_ranges: policyForm.timeRanges,
        retention_days: 30,
      }),
    ))
    batchConfirmVisible.value = false
    ElMessage.success('保存成功，本次操作已记入审计，可一键撤销')
    await loadConfigData()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '策略保存失败')
  } finally {
    submitting.value = false
  }
}
async function toggleRule(channelId: number, enabled: boolean): Promise<void> {
  ruleLoadingId.value = channelId
  try {
    await eventRulesApi.put(channelId, {
      enabled,
      weekdays: [1, 2, 3, 4, 5, 6, 7],
      time_ranges: [{ start: '00:00', end: '23:59' }],
    })
    ElMessage.success('布防规则已更新，本次操作已记入审计')
    await loadConfigData()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '布防规则更新失败')
  } finally {
    ruleLoadingId.value = null
  }
}
async function createUser(): Promise<void> {
  if (!userForm.username.trim() || !userForm.password) { ElMessage.error('请输入用户名和密码'); return }
  submitting.value = true
  try {
    await systemApi.createUser({ ...userForm, username: userForm.username.trim() })
    userDialogVisible.value = false
    ElMessage.success('用户创建成功')
    users.value = await systemApi.users()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '用户创建失败')
  } finally {
    submitting.value = false
  }
}
function openGrants(user: SystemUser): void {
  grantsUser.value = user
  grantRows.value = preview.channels.map((c) => ({
    channel_id: c.id,
    name: c.name,
    can_preview: false,
    can_playback: false,
    can_config: false,
    can_export: false,
  }))
  grantsDialogVisible.value = true
}
async function saveGrants(): Promise<void> {
  if (!grantsUser.value) return
  submitting.value = true
  try {
    await systemApi.channelGrants(grantsUser.value.id, grantRows.value.map((r) => ({
      channel_id: r.channel_id,
      can_preview: r.can_preview,
      can_playback: r.can_playback,
      can_config: r.can_config,
      can_export: r.can_export,
    })))
    grantsDialogVisible.value = false
    ElMessage.success('通道授权已保存')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '授权保存失败')
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.header-tools { display: flex; align-items: center; gap: var(--space-3); }
.table-toolbar { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); }
.policy-layout { display: grid; grid-template-columns: minmax(320px, 1fr) minmax(320px, 1fr); gap: var(--space-4); }
.policy-form, .policy-list { padding: var(--space-4); }
.weekdays { margin-bottom: var(--space-2); }
.time-range-row { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.field-error { color: var(--danger); font-size: var(--fs-aux); margin-top: var(--space-1); }
.form-actions { display: flex; gap: var(--space-2); margin-bottom: var(--space-2); }
.rule-row {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-2);
}
.rule-info { display: flex; align-items: center; gap: var(--space-2); min-width: 200px; }
.summary { font-weight: 600; margin-bottom: var(--space-2); }
@media (max-width: 1000px) { .policy-layout { grid-template-columns: 1fr; } }
</style>
