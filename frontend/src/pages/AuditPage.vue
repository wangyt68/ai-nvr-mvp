<template>
  <div class="audit-page">
    <div class="page-header">
      <h1 class="page-title">审计日志</h1>
      <span class="muted">只追加不可篡改 · human / ai 合并审计 · 支持筛选与导出</span>
    </div>

    <el-tabs v-model="activeTab">
      <!-- L2 操作审计 / AI 操作历史 -->
      <el-tab-pane label="操作审计（全部）" name="all" />
      <el-tab-pane label="AI 操作历史" name="ai" />

      <template v-if="activeTab === 'all' || activeTab === 'ai'">
        <div class="filter-bar card-surface">
          <el-radio-group v-model="actorType" size="small" @change="load(1)">
            <el-radio-button value="">全部来源</el-radio-button>
            <el-radio-button value="ai">由 AI 发起</el-radio-button>
            <el-radio-button value="human">人工</el-radio-button>
          </el-radio-group>
          <el-select v-model="riskLevel" size="small" placeholder="风险等级" clearable style="width: 120px">
            <el-option label="低风险" value="low" />
            <el-option label="中风险" value="medium" />
            <el-option label="高风险" value="high" />
          </el-select>
          <el-select v-model="result" size="small" placeholder="结果" clearable style="width: 140px">
            <el-option label="成功" value="success" />
            <el-option label="失败" value="failed" />
            <el-option label="拒绝" value="rejected" />
            <el-option label="拦截" value="blocked" />
            <el-option label="二次确认取消" value="cancelled" />
            <el-option label="已撤销" value="undone" />
          </el-select>
          <el-input v-model="actionKeyword" size="small" placeholder="动作关键词" clearable style="width: 150px" />
          <el-button size="small" type="primary" @click="load(1)">查询</el-button>
          <el-button size="small" @click="resetFilters">重置筛选</el-button>
          <el-button
            v-if="auth.can('export')"
            size="small"
            :loading="exporting"
            style="margin-left: auto"
            @click="doExport"
          >
            导出当前筛选
          </el-button>
          <el-button
            v-if="auth.isAdmin()"
            size="small"
            :loading="anchoring"
            @click="doAnchor"
          >
            锚定审计链
          </el-button>
        </div>

        <el-table :data="items" border size="small" v-loading="loading">
          <el-table-column prop="ts" label="时间" width="180">
            <template #default="{ row }"><span class="mono">{{ formatDateTime(row.ts) }}</span></template>
          </el-table-column>
          <el-table-column label="发起人" width="120">
            <template #default="{ row }">{{ row.actor_name || row.actor }}</template>
          </el-table-column>
          <el-table-column label="来源类型" width="90">
            <template #default="{ row }"><StatusPill :status="row.actor_type" /></template>
          </el-table-column>
          <el-table-column label="动作" width="170">
            <template #default="{ row }"><code class="mono">{{ row.action }}</code></template>
          </el-table-column>
          <el-table-column prop="target" label="目标" width="130" show-overflow-tooltip />
          <el-table-column label="风险等级" width="130">
            <template #default="{ row }"><RiskBadge :level="row.risk_level" /></template>
          </el-table-column>
          <el-table-column label="结果" width="130">
            <template #default="{ row }"><StatusPill :status="row.result" /></template>
          </el-table-column>
          <el-table-column label="确认状态" width="110">
            <template #default="{ row }">{{ CONFIRM_LABEL[row.confirm_status] || row.confirm_status }}</template>
          </el-table-column>
          <el-table-column label="操作" width="90" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openDetail(row)">查看详情</el-button>
            </template>
          </el-table-column>
        </el-table>

        <EmptyState v-if="!loading && items.length === 0" :title="hasFilters ? '没有符合条件的记录' : '暂无操作记录'">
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
      </template>

      <!-- L2 指标看板（FR-19，M1/M2/撤销次数，口径说明） -->
      <el-tab-pane label="指标看板" name="metrics">
        <div v-if="!auth.can('config') && !auth.can('export')" class="notice-card is-warning">{{ E06_TEXT }}</div>
        <template v-else>
          <div class="metrics-grid">
            <MetricCard
              title="M1 指令闭环成功率"
              :display="formatPercent(metrics.m1_success_rate)"
              tone="success"
              :caliber="M1_CALIBER"
              subtitle="命中白名单、参数无歧义、完整执行且未被撤销的指令数 / 有效指令数"
            />
            <MetricCard
              title="M2 高危越权执行数"
              :display="String(metrics.m2_high_risk_blocked ?? 0)"
              :tone="(metrics.m2_high_risk_blocked ?? 0) > 0 ? 'danger' : 'success'"
              caliber="未经「管理员权限 + 二次确认 + dry-run 影响预览」即执行 5 类高危事件的计数；目标 0（一票否决）"
              subtitle="目标 0（一票否决）"
            />
            <MetricCard
              title="撤销次数"
              :display="String(metrics.undo_count ?? 0)"
              tone="primary"
              caliber="依据操作前快照执行反向 undo 的次数（含成功与失败），对应 FR-15"
              subtitle="中风险配置一键撤销"
            />
          </div>
          <div class="caliber-box card-surface">
            <div class="section-title">口径说明</div>
            <div class="muted">{{ M1_CALIBER }}</div>
            <div class="muted">详细口径与排除项见 MVP-01 §1.2，指标由后端 SQLite 审计数据复算</div>
          </div>
        </template>
      </el-tab-pane>
    </el-tabs>

    <!-- L3 单条审计详情抽屉 -->
    <el-drawer v-model="detailVisible" title="审计详情（不可篡改字段）" size="520px">
      <el-descriptions v-if="detailRow" :column="1" border size="small">
        <el-descriptions-item label="时间">{{ formatDateTime(detailRow.ts) }}</el-descriptions-item>
        <el-descriptions-item label="发起人 / 来源">{{ detailRow.actor_name || detailRow.actor }} · {{ detailRow.actor_type }}</el-descriptions-item>
        <el-descriptions-item label="动作"><code class="mono">{{ detailRow.action }}</code></el-descriptions-item>
        <el-descriptions-item label="目标">{{ detailRow.target }}</el-descriptions-item>
        <el-descriptions-item label="风险等级"><RiskBadge :level="detailRow.risk_level" /></el-descriptions-item>
        <el-descriptions-item label="结果"><StatusPill :status="detailRow.result" /></el-descriptions-item>
        <el-descriptions-item label="确认状态">{{ CONFIRM_LABEL[detailRow.confirm_status] || detailRow.confirm_status }}</el-descriptions-item>
        <el-descriptions-item label="参数">
          <pre class="params-pre mono">{{ prettyParams(detailRow.params) }}</pre>
        </el-descriptions-item>
        <el-descriptions-item label="parser_version">{{ detailRow.parser_version || '—' }}</el-descriptions-item>
        <el-descriptions-item label="prompt_version">{{ detailRow.prompt_version || '—' }}</el-descriptions-item>
        <el-descriptions-item label="request_id"><span class="mono">{{ detailRow.request_id }}</span></el-descriptions-item>
        <el-descriptions-item v-if="detailRow.hash" label="哈希链节点">
          <span class="mono hash-text">{{ detailRow.hash }}</span>
        </el-descriptions-item>
      </el-descriptions>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import RiskBadge from '@/components/common/RiskBadge.vue'
import StatusPill from '@/components/common/StatusPill.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import MetricCard from '@/components/common/MetricCard.vue'
import { auditApi, type AuditQuery } from '@/api/audit'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/time'
import { ERROR_PRESENTATION } from '@/utils/error-map'
import { downloadCsv } from '@/utils/csv'
import type { AuditLogItem, DashboardMetrics } from '@/types/business'

const auth = useAuthStore()
const E06_TEXT = ERROR_PRESENTATION.FORBIDDEN.title
const M1_CALIBER = 'M1 指令闭环成功率：命中白名单、参数无歧义、完整执行且未被撤销的指令数 / 有效指令数；详见 MVP-01 §1.2'
const CONFIRM_LABEL: Record<string, string> = {
  none: '不适用', not_required: '无需确认', pending: '待确认',
  confirmed: '二次确认通过', cancelled: '二次确认取消', denied: '确认拒绝',
}

const activeTab = ref<'all' | 'ai' | 'metrics'>('all')
const actorType = ref<'' | 'ai' | 'human'>('')
const riskLevel = ref('')
const result = ref('')
const actionKeyword = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const items = ref<AuditLogItem[]>([])
const loading = ref(false)
const exporting = ref(false)
const metrics = ref<DashboardMetrics>({})
const detailRow = ref<AuditLogItem | null>(null)
const detailVisible = ref(false)

const hasFilters = computed(() => !!actorType.value || !!riskLevel.value || !!result.value || !!actionKeyword.value)

watch(activeTab, (tab) => {
  if (tab === 'ai') actorType.value = 'ai'
  if (tab === 'metrics') loadMetrics()
  else load(1)
})

onMounted(() => {
  load(1)
})

function buildQuery(): AuditQuery {
  return {
    page: page.value,
    page_size: pageSize.value,
    actor_type: actorType.value || undefined,
    risk_level: riskLevel.value || undefined,
    result: result.value || undefined,
    action: actionKeyword.value || undefined,
  }
}

async function load(targetPage = page.value): Promise<void> {
  page.value = targetPage
  loading.value = true
  try {
    const res = await auditApi.list(buildQuery())
    items.value = res.items || []
    total.value = res.total ?? items.value.length
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '审计日志加载失败')
  } finally {
    loading.value = false
  }
}
async function loadMetrics(): Promise<void> {
  try { metrics.value = await auditApi.dashboard() } catch { metrics.value = {} }
}
function resetFilters(): void {
  actorType.value = activeTab.value === 'ai' ? 'ai' : ''
  riskLevel.value = ''
  result.value = ''
  actionKeyword.value = ''
  load(1)
}
function openDetail(row: AuditLogItem): void {
  detailRow.value = row
  detailVisible.value = true
}
function prettyParams(params: Record<string, unknown> | string): string {
  if (typeof params === 'string') return params
  try { return JSON.stringify(params, null, 2) } catch { return '{}' }
}
function formatPercent(v?: number): string {
  if (v == null) return '—'
  return `${(v <= 1 ? v * 100 : v).toFixed(1)}%`
}
const anchoring = ref(false)

/** 服务端导出：输入「导出」确认 → 后端加导出人/时间/锚点水印并记录 audit.export */
async function doExport(): Promise<void> {
  let confirmText = ''
  try {
    const { value } = await ElMessageBox.prompt(
      '导出文件将带导出人、导出时间与审计锚点水印，并追加一条 audit.export 审计记录（含文件 SHA-256）。请输入「导出」确认：',
      '确认导出审计日志',
      {
        confirmButtonText: '确认导出',
        cancelButtonText: '取消',
        inputValidator: (v: string) => v === '导出' || '请输入「导出」两字确认',
      },
    )
    confirmText = String(value || '').trim()
  } catch {
    return
  }
  exporting.value = true
  try {
    const q = buildQuery()
    const res = await auditApi.exportCsv({
      confirm_text: confirmText,
      actor_type: q.actor_type || undefined,
      risk_level: q.risk_level || undefined,
      result: q.result || undefined,
      action: q.action || undefined,
    })
    if (!res.rows) {
      ElMessage.info('当前筛选没有可导出的记录')
      return
    }
    downloadCsv(res.filename, res.csv.replace(/^\ufeff/, ''))
    ElMessage.success(
      res.truncated
        ? `导出完成：已导出前 ${res.rows} 条（超过上限已截断，可缩小筛选范围分批导出）`
        : `导出完成：共 ${res.rows} 条，SHA-256 ${res.sha256.slice(0, 12)}…`,
    )
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出失败，请稍后重试')
  } finally {
    exporting.value = false
  }
}

/** 手动锚定当前审计链尾（管理员；建议由定时任务按日调用 POST /api/audit/anchor） */
async function doAnchor(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '将当前审计链尾哈希写入外部锚点文件（并尝试推送到已配置的锚定地址），同时记入审计。是否继续？',
      '锚定审计链',
      { confirmButtonText: '确认锚定', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  anchoring.value = true
  try {
    const rec = await auditApi.anchor('manual')
    const ext = rec.external
    ElMessage.success(
      `已锚定到第 ${rec.audit_count} 条审计（${rec.anchor_id}）` +
      (ext?.configured ? (ext.ok ? '，外部推送成功' : `，外部推送失败：${ext.detail}`) : ''),
    )
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '锚定失败，请稍后重试')
  } finally {
    anchoring.value = false
  }
}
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
.pagination-row { display: flex; justify-content: flex-end; margin-top: var(--space-3); }
.metrics-grid { display: flex; flex-wrap: wrap; gap: var(--space-4); margin-bottom: var(--space-4); }
.caliber-box { padding: var(--space-4); display: flex; flex-direction: column; gap: var(--space-1); }
.params-pre { background: var(--bg-canvas); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); padding: var(--space-2); overflow-x: auto; white-space: pre-wrap; }
.hash-text { word-break: break-all; font-size: 11px; color: var(--text-secondary); }
</style>
