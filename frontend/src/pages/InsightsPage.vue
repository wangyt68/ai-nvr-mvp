<template>
  <div class="insights-page">
    <div class="page-header">
      <h1 class="page-title">智能洞察</h1>
      <span class="muted">语义检索 · 每日摘要 · 告警复核 · 事件卡 · 只读调查 · 技能包与记忆 · 规则回放（默认只读，写操作留审计）</span>
    </div>

    <el-tabs v-model="tab" class="insights-tabs">
      <!-- ==================== 语义检索 ==================== -->
      <el-tab-pane label="语义检索" name="search">
        <div class="filter-bar card-surface">
          <el-input
            v-model="q"
            size="small"
            clearable
            placeholder="自然语言：昨天西门移动侦测 / 最近 2 小时翻越 / 前天晚间录像"
            style="width: 380px"
            @keyup.enter="doSearch"
          />
          <el-select v-model="searchChannels" multiple collapse-tags placeholder="通道（全部）" size="small" style="width: 190px">
            <el-option v-for="ch in preview.channels" :key="ch.id" :label="ch.name" :value="ch.id" />
          </el-select>
          <el-select v-model="searchKinds" multiple collapse-tags placeholder="范围（事件+录像）" size="small" style="width: 190px">
            <el-option label="事件" value="event" />
            <el-option label="录像片段" value="recording" />
          </el-select>
          <el-button size="small" type="primary" :loading="searching" @click="doSearch">检索</el-button>
          <span class="divider" />
          <el-input-number v-model="preSec" size="small" :min="0" :max="60" controls-position="right" style="width: 92px" />
          <span class="muted">前/后/合并(秒)</span>
          <el-input-number v-model="postSec" size="small" :min="0" :max="300" controls-position="right" style="width: 92px" />
          <el-input-number v-model="gapSec" size="small" :min="0" :max="60" controls-position="right" style="width: 92px" />
          <el-button
            v-if="auth.can('export')"
            size="small"
            :disabled="!searchResult"
            :loading="exporting"
            @click="doSmartExport"
          >导出片段</el-button>
        </div>

        <div v-if="searchResult" class="card-surface block">
          <div class="row">
            <strong>{{ searchResult.summary_text }}</strong>
            <span class="muted" v-if="searchResult.parsed?.time_range">
              时间：{{ searchResult.parsed.time_range.label }}（{{ formatDateTime(searchResult.parsed.time_range.start) }} ~ {{ formatDateTime(searchResult.parsed.time_range.end) }}）
            </span>
          </div>
          <div class="tag-row">
            <el-tag v-for="kw in searchResult.parsed?.keywords || []" :key="`kw-${kw}`" size="small" type="info">{{ kw }}</el-tag>
            <el-tag v-for="t in searchResult.parsed?.event_types || []" :key="`t-${t}`" size="small">{{ typeLabel(t) }}</el-tag>
            <el-tag v-for="c in searchResult.parsed?.channels || []" :key="`c-${c.id}`" size="small" type="success">{{ c.name }}</el-tag>
            <span class="muted">事件 {{ searchResult.counts?.event ?? 0 }} 条 / 录像 {{ searchResult.counts?.recording ?? 0 }} 段</span>
          </div>
          <div v-for="w in searchResult.warnings || []" :key="w" class="muted warn-line">{{ w }}</div>
        </div>

        <div v-if="exportResult" class="card-surface block">
          <div class="row">
            <strong>{{ exportResult.summary_text }}</strong>
            <span class="muted">合计 {{ exportResult.total_duration_sec }} 秒</span>
          </div>
          <el-alert type="info" :closable="false" show-icon :title="exportResult.note" class="mb-2" />
          <el-table :data="exportResult.items" border size="small">
            <el-table-column label="通道" width="150">
              <template #default="{ row }">{{ row.channel_name }} (CH{{ String(row.channel_id).padStart(2, '0') }})</template>
            </el-table-column>
            <el-table-column label="片段区间" min-width="220">
              <template #default="{ row }">
                <span class="mono">{{ formatDateTime(row.start) }} ~ {{ formatDateTime(row.end) }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="duration_sec" label="时长(秒)" width="90" />
            <el-table-column label="关联事件" width="120">
              <template #default="{ row }">{{ (row.event_ids || []).length }} 条</template>
            </el-table-column>
            <el-table-column label="下载" width="160">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openUrl(row.download_url)">下载片段</el-button>
                <span class="muted">至 {{ formatTimeShort(row.expires_at) }}</span>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <el-table v-if="searchResult" :data="searchResult.items" border size="small" v-loading="searching">
          <el-table-column label="类型" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.kind === 'event' ? 'warning' : 'info'">{{ row.kind === 'event' ? '事件' : '录像' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="时间" width="180">
            <template #default="{ row }">
              <span class="mono">{{ row.kind === 'event' ? formatDateTime(row.ts) : `${formatTimeShort(row.start)} ~ ${formatTimeShort(row.end)}` }}</span>
            </template>
          </el-table-column>
          <el-table-column label="通道" width="150">
            <template #default="{ row }">
              <el-button v-if="row.kind === 'event'" link type="primary" size="small" @click="goPlayback(row.channel_id)">{{ row.channel_name }}</el-button>
              <span v-else>{{ row.channel_name }}</span>
            </template>
          </el-table-column>
          <el-table-column label="内容" min-width="220">
            <template #default="{ row }">
              <template v-if="row.kind === 'event'">
                <span class="type-tag" :class="`sev-${row.severity}`">{{ row.type_label }}</span>
                <span class="ml-2">{{ row.description }}</span>
              </template>
              <span v-else>录像片段 · {{ row.duration_sec }} 秒</span>
            </template>
          </el-table-column>
          <el-table-column label="命中词" width="150">
            <template #default="{ row }">{{ (row.matched || []).join(' / ') || '—' }}</template>
          </el-table-column>
          <el-table-column prop="score" label="得分" width="70" />
        </el-table>
        <EmptyState
          v-if="searchResult && (searchResult.items || []).length === 0"
          title="没有检索到匹配的事件或录像"
          description="可尝试更短的关键词，或清空通道/范围限制"
        />
      </el-tab-pane>

      <!-- ==================== 每日摘要 ==================== -->
      <el-tab-pane label="每日摘要" name="daily">
        <div class="filter-bar card-surface">
          <el-date-picker v-model="dailyDate" type="date" value-format="YYYY-MM-DD" placeholder="日期（默认昨天）" size="small" style="width: 160px" />
          <el-button size="small" type="primary" :loading="dailyLoading" @click="loadDaily">查看当日摘要</el-button>
          <el-button v-if="auth.can('config')" size="small" :loading="dailyPolishing" @click="polishDaily">LLM 润色并归档</el-button>
          <el-button v-if="auth.isAdmin()" size="small" type="warning" :loading="dailyPushing" @click="pushDaily">推送摘要</el-button>
          <span class="muted">润色失败自动回退确定性模板；推送需配置 NVR_DIGEST_WEBHOOK_URL</span>
        </div>

        <div v-if="daily" class="card-surface block">
          <div class="row">
            <strong>{{ daily.date }} 运行摘要</strong>
            <el-tag size="small" :type="daily.summary?.mode === 'llm' ? 'success' : 'info'">
              {{ daily.summary?.mode === 'llm' ? 'AI 润色' : '确定性模板' }}
            </el-tag>
            <el-tag v-if="daily.summary?.status === 'unavailable'" size="small" type="warning">LLM 不可用，已回退</el-tag>
            <span class="muted" v-if="daily.summary?.latency_ms">耗时 {{ daily.summary.latency_ms }} ms</span>
          </div>
          <p class="insight-text">{{ daily.summary?.text }}</p>
          <div class="muted" v-if="daily.summary?.notice">{{ daily.summary.notice }}</div>
          <el-collapse class="mt-2">
            <el-collapse-item title="事实层（系统数据，供核对）" name="facts">
              <pre class="json-box">{{ JSON.stringify(daily.facts, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>
        </div>

        <div class="card-surface block">
          <div class="row"><strong>归档历史</strong><el-button size="small" link type="primary" @click="loadHistory">刷新</el-button></div>
          <el-table :data="history" border size="small">
            <el-table-column prop="date" label="日期" width="110" />
            <el-table-column prop="summary" label="摘要" min-width="260" show-overflow-tooltip />
            <el-table-column prop="mode" label="方式" width="90" />
            <el-table-column label="推送状态" width="110">
              <template #default="{ row }">
                <el-tag size="small" :type="pushTagType(row.push_status)">{{ pushLabel(row.push_status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="推送时间" width="170">
              <template #default="{ row }"><span class="mono">{{ formatDateTime(row.pushed_at) }}</span></template>
            </el-table-column>
            <el-table-column prop="push_detail" label="推送详情" width="150" show-overflow-tooltip />
          </el-table>
        </div>
      </el-tab-pane>

      <!-- ==================== 告警复核 ==================== -->
      <el-tab-pane label="告警复核" name="alerts">
        <div class="filter-bar card-surface">
          <el-radio-group v-model="alertRange" size="small" @change="loadAlertsAdvice">
            <el-radio-button value="1h">近 1h</el-radio-button>
            <el-radio-button value="24h">近 24h</el-radio-button>
            <el-radio-button value="7d">近 7 天</el-radio-button>
          </el-radio-group>
          <span class="muted">合并窗口(分钟)</span>
          <el-input-number v-model="windowMin" size="small" :min="1" :max="120" controls-position="right" style="width: 96px" />
          <el-button size="small" type="primary" :loading="alertsLoading" @click="loadAlertsAdvice">生成复核建议</el-button>
          <span class="muted">按同通道同类型时间窗合并降噪，建议仅复述系统数据</span>
        </div>

        <div v-if="alertsResult" class="card-surface block">
          <div class="row">
            <strong>{{ alertsResult.summary_text }}</strong>
            <el-tag size="small" :type="alertsResult.advice?.mode === 'llm' ? 'success' : 'info'">
              {{ alertsResult.advice?.mode === 'llm' ? 'AI 润色' : '确定性模板' }}
            </el-tag>
            <el-tag v-if="alertsResult.advice?.status === 'unavailable'" size="small" type="warning">LLM 不可用，已回退</el-tag>
          </div>
          <p class="insight-text">{{ alertsResult.advice?.text }}</p>
          <div class="muted" v-if="alertsResult.advice?.notice">{{ alertsResult.advice.notice }}</div>
        </div>

        <el-table v-if="alertsResult" :data="alertsResult.groups" border size="small" v-loading="alertsLoading">
          <el-table-column label="通道" width="150">
            <template #default="{ row }">{{ row.channel_name }} (CH{{ String(row.channel_id).padStart(2, '0') }})</template>
          </el-table-column>
          <el-table-column label="类型" width="110">
            <template #default="{ row }">
              <span class="type-tag" :class="`sev-${row.severity}`">{{ row.type_label }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="count" label="合并条数" width="90" />
          <el-table-column prop="pending_count" label="待处理" width="80" />
          <el-table-column label="时间范围" width="200">
            <template #default="{ row }"><span class="mono">{{ formatTimeShort(row.first_ts) }} ~ {{ formatTimeShort(row.last_ts) }}</span></template>
          </el-table-column>
          <el-table-column prop="advice" label="复核建议" min-width="260" show-overflow-tooltip />
        </el-table>
        <EmptyState v-if="alertsResult && (alertsResult.groups || []).length === 0" title="所选范围内没有告警事件" />
      </el-tab-pane>

      <!-- ==================== 事件卡 ==================== -->
      <el-tab-pane label="事件卡" name="incidents">
        <div class="filter-bar card-surface">
          <el-radio-group v-model="incidentRange" size="small">
            <el-radio-button value="24h">近 24h</el-radio-button>
            <el-radio-button value="7d">近 7 天</el-radio-button>
          </el-radio-group>
          <el-select v-model="incidentStatus" placeholder="状态（全部）" size="small" clearable style="width: 130px" @change="loadIncidents">
            <el-option label="待确认" value="open" />
            <el-option label="已确认" value="confirmed" />
            <el-option label="已驳回" value="rejected" />
            <el-option label="已关闭" value="closed" />
          </el-select>
          <el-button size="small" type="primary" :loading="incidentRefreshing" @click="refreshIncidents">从事件派生</el-button>
          <el-button size="small" @click="loadIncidents">刷新列表</el-button>
          <span class="muted">事件卡聚合同通道同类型事件，确认/驳回会回写关联事件状态</span>
        </div>

        <el-table :data="incidents" border size="small" v-loading="incidentLoading">
          <el-table-column prop="id" label="ID" width="70" />
          <el-table-column prop="title" label="事件卡" min-width="200" show-overflow-tooltip />
          <el-table-column label="置信度" width="90">
            <template #default="{ row }">{{ Math.round((row.confidence || 0) * 100) }}%</template>
          </el-table-column>
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="incidentTagType(row.status)">{{ incidentLabel(row.status) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="首末时间" width="200">
            <template #default="{ row }"><span class="mono">{{ formatTimeShort(row.first_ts) }} ~ {{ formatTimeShort(row.last_ts) }}</span></template>
          </el-table-column>
          <el-table-column prop="event_count" label="事件数" width="80" />
          <el-table-column prop="pending_count" label="待处理" width="80" />
          <el-table-column label="操作" width="180" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openIncident(row.id)">详情</el-button>
              <el-button v-if="row.status === 'open'" link type="success" size="small" @click="feedbackIncident(row, 'confirm')">确认</el-button>
              <el-button v-if="row.status === 'open'" link type="warning" size="small" @click="feedbackIncident(row, 'reject')">驳回</el-button>
            </template>
          </el-table-column>
        </el-table>
        <EmptyState v-if="!incidentLoading && incidents.length === 0" title="暂无事件卡，可点击「从事件派生」生成" />
      </el-tab-pane>

      <!-- ==================== 只读调查 Agent ==================== -->
      <el-tab-pane label="调查 Agent" name="investigate">
        <div class="filter-bar card-surface">
          <el-input
            v-model="investigateQuestion"
            size="small"
            placeholder="例如：昨天西门为什么频繁告警？最近 24 小时有没有翻越？"
            style="width: 460px"
            @keyup.enter="doInvestigate"
          />
          <el-select v-model="investigateChannels" multiple collapse-tags placeholder="通道（全部）" size="small" style="width: 180px">
            <el-option v-for="ch in preview.channels" :key="ch.id" :label="ch.name" :value="ch.id" />
          </el-select>
          <el-button size="small" type="primary" :loading="investigating" @click="doInvestigate">开始调查</el-button>
          <span class="muted">仅调用只读工具（设备/存储/事件/录像），Case 落库并留审计</span>
        </div>

        <div v-if="investigateResult" class="card-surface block">
          <div class="row">
            <strong>Case {{ investigateResult.case_no }}</strong>
            <el-tag size="small" type="success">只读</el-tag>
            <el-tag size="small" :type="incidentTagType(investigateResult.status)">{{ incidentLabel(investigateResult.status) }}</el-tag>
            <span class="muted">
              时间：{{ investigateResult.time_range?.label || `${formatDateTime(investigateResult.time_range?.start)} ~ ${formatDateTime(investigateResult.time_range?.end)}` }}
            </span>
            <el-button v-if="investigateResult.status === 'open'" size="small" link type="success" @click="setCaseStatus(investigateResult.case_no, 'confirm')">确认结论</el-button>
            <el-button v-if="investigateResult.status !== 'closed'" size="small" link @click="setCaseStatus(investigateResult.case_no, 'close')">关闭 Case</el-button>
          </div>
          <p class="insight-text">{{ investigateResult.conclusion }}</p>
          <div class="section-title">执行步骤</div>
          <el-table :data="investigateResult.steps" border size="small">
            <el-table-column prop="step" label="#" width="50" />
            <el-table-column prop="title" label="步骤" width="150" />
            <el-table-column prop="tool" label="工具" width="130" />
            <el-table-column label="结果" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.ok ? 'success' : 'danger'">{{ row.ok ? '成功' : '失败' }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="row_count" label="条数" width="70" />
            <el-table-column label="参数" min-width="160" show-overflow-tooltip>
              <template #default="{ row }"><span class="mono">{{ JSON.stringify(row.params) }}</span></template>
            </el-table-column>
            <el-table-column prop="message" label="说明" width="140" show-overflow-tooltip />
          </el-table>
          <el-collapse class="mt-2">
            <el-collapse-item title="发现与证据明细" name="evidence">
              <div class="section-title">findings</div>
              <pre class="json-box">{{ JSON.stringify(investigateResult.findings, null, 2) }}</pre>
              <div class="section-title">evidence</div>
              <pre class="json-box">{{ JSON.stringify(investigateResult.evidence, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>
        </div>

        <div class="card-surface block">
          <div class="row"><strong>我的调查 Case</strong><el-button size="small" link type="primary" @click="loadCases">刷新</el-button></div>
          <el-table :data="cases" border size="small">
            <el-table-column prop="case_no" label="Case 编号" width="190">
              <template #default="{ row }"><span class="mono copyable" @click="copyText(row.case_no)">{{ row.case_no }}</span></template>
            </el-table-column>
            <el-table-column prop="question" label="问题" min-width="200" show-overflow-tooltip />
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag size="small" :type="incidentTagType(row.status)">{{ incidentLabel(row.status) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="创建时间" width="170">
              <template #default="{ row }"><span class="mono">{{ formatDateTime(row.created_at) }}</span></template>
            </el-table-column>
            <el-table-column label="操作" width="100">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openCase(row.case_no)">查看</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>

      <!-- ==================== 技能包与场景记忆 ==================== -->
      <el-tab-pane label="技能包与记忆" name="skills">
        <div class="card-surface block">
          <div class="row"><strong>场景技能包</strong><span class="muted">只读巡检清单，按步骤输出检查结果</span></div>
          <el-table :data="skillPacks" border size="small">
            <el-table-column prop="name" label="名称" width="150" />
            <el-table-column prop="scene" label="场景" width="120" />
            <el-table-column prop="description" label="说明" min-width="240" show-overflow-tooltip />
            <el-table-column prop="step_count" label="步骤数" width="80" />
            <el-table-column label="操作" width="110">
              <template #default="{ row }">
                <el-button link type="primary" size="small" :loading="skillRunningId === row.id" @click="runSkill(row.id)">执行巡检</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <div v-if="skillResult" class="card-surface block">
          <div class="row">
            <strong>{{ skillResult.skill?.name }} · {{ skillResult.summary_text }}</strong>
            <el-tag size="small" :type="skillResult.status === 'ok' ? 'success' : skillResult.status === 'warn' ? 'warning' : 'danger'">
              {{ skillResult.status === 'ok' ? '全部通过' : skillResult.status === 'warn' ? '需关注' : '检查失败' }}
            </el-tag>
            <span class="muted">时间范围：{{ skillResult.time_range?.label }}</span>
          </div>
          <el-table :data="skillResult.checks" border size="small">
            <el-table-column prop="title" label="检查项" width="180" />
            <el-table-column prop="tool" label="工具" width="130" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.status === 'ok' ? 'success' : row.status === 'warn' ? 'warning' : 'danger'">{{ row.status }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="detail" label="结果说明" min-width="260" show-overflow-tooltip />
          </el-table>
        </div>

        <div class="card-surface block">
          <div class="row">
            <strong>场景记忆</strong>
            <el-input v-model="memoryScene" size="small" placeholder="场景（如 perimeter / fire_lane / duty_absence）" style="width: 300px" />
            <el-select v-model="memoryChannel" placeholder="通道（可选）" size="small" clearable style="width: 150px">
              <el-option v-for="ch in preview.channels" :key="ch.id" :label="ch.name" :value="ch.id" />
            </el-select>
            <el-input v-model="memoryNote" size="small" placeholder="现场备注（1~200 字）" style="width: 260px" />
            <el-button size="small" type="primary" :loading="memorySaving" @click="addMemoryNote">添加备注</el-button>
            <el-button size="small" @click="loadMemory">刷新</el-button>
          </div>
          <div class="section-title">人工备注</div>
          <el-table :data="memory?.notes || []" border size="small">
            <el-table-column prop="scene" label="场景" width="120" />
            <el-table-column label="通道" width="130">
              <template #default="{ row }">{{ row.channel_id ? channelName(row.channel_id) : '全局' }}</template>
            </el-table-column>
            <el-table-column prop="note" label="备注" min-width="280" show-overflow-tooltip />
            <el-table-column label="时间" width="170">
              <template #default="{ row }"><span class="mono">{{ formatDateTime(row.updated_at) }}</span></template>
            </el-table-column>
          </el-table>
          <div class="section-title">事件卡反馈统计</div>
          <el-table :data="memory?.incident_stats || []" border size="small">
            <el-table-column label="通道" width="150">
              <template #default="{ row }">{{ row.channel_name }} (CH{{ String(row.channel_id).padStart(2, '0') }})</template>
            </el-table-column>
            <el-table-column prop="type_label" label="类型" width="120" />
            <el-table-column prop="confirmed" label="确认" width="70" />
            <el-table-column prop="rejected" label="驳回" width="70" />
            <el-table-column prop="open" label="待确认" width="80" />
            <el-table-column label="驳回率" width="100">
              <template #default="{ row }">
                {{ row.false_positive_rate == null ? '—' : `${Math.round(row.false_positive_rate * 100)}%` }}
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>

      <!-- ==================== 规则回放 ==================== -->
      <el-tab-pane label="规则回放" name="rules">
        <div class="filter-bar card-surface">
          <el-select v-model="ruleKind" size="small" style="width: 130px" @change="loadVersions">
            <el-option label="布防规则" value="event_rule" />
            <el-option label="录像策略" value="record_plan" />
          </el-select>
          <el-select v-model="ruleChannel" placeholder="选择通道" size="small" style="width: 160px" @change="loadVersions">
            <el-option v-for="ch in preview.channels" :key="ch.id" :label="ch.name" :value="ch.id" />
          </el-select>
          <el-button size="small" type="primary" :loading="versionsLoading" @click="loadVersions">加载版本</el-button>
          <span class="muted" v-if="versions">当前版本 v{{ versions.current_version }}（{{ versions.kind_label }}）</span>
        </div>

        <div v-if="versions" class="card-surface block">
          <div class="row"><strong>版本历史</strong><span class="muted">每次规则写入/撤销/回滚都会生成新版本</span></div>
          <el-table :data="versions.items" border size="small">
            <el-table-column label="版本" width="80">
              <template #default="{ row }">
                v{{ row.version }} <el-tag v-if="row.is_current" size="small" type="success">当前</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="source" label="来源" width="90" />
            <el-table-column prop="note" label="备注" min-width="160" show-overflow-tooltip />
            <el-table-column label="时间" width="170">
              <template #default="{ row }"><span class="mono">{{ formatDateTime(row.created_at) }}</span></template>
            </el-table-column>
            <el-table-column label="快照" min-width="240">
              <template #default="{ row }">
                <span class="mono small">{{ JSON.stringify(row.snapshot) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="150" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="fillCandidate(row)">作为候选</el-button>
                <el-button v-if="!row.is_current" link type="warning" size="small" @click="rollbackTo(row)">回滚</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <div v-if="versions" class="card-surface block">
          <div class="row">
            <strong>影子回放</strong>
            <el-radio-group v-model="shadowRange" size="small">
              <el-radio-button value="24h">近 24h</el-radio-button>
              <el-radio-button value="7d">近 7 天</el-radio-button>
              <el-radio-button value="30d">近 30 天</el-radio-button>
            </el-radio-group>
            <el-button size="small" type="primary" :loading="shadowLoading" @click="runShadow">回放对比</el-button>
            <span class="muted">只读：候选规则 vs 当前规则在历史事件上的命中差异</span>
          </div>
          <el-input
            v-model="candidateJson"
            type="textarea"
            :rows="5"
            class="mono"
            placeholder="候选规则 JSON（可点击上方版本「作为候选」自动填入）"
          />
        </div>

        <div v-if="shadowResult" class="card-surface block">
          <div class="row">
            <strong>{{ shadowResult.summary_text }}</strong>
            <span class="muted">历史事件 {{ shadowResult.total_events }} 条</span>
          </div>
          <div class="stat-row">
            <div class="stat"><span class="muted">当前命中</span><strong>{{ shadowResult.current_triggered }}</strong></div>
            <div class="stat"><span class="muted">候选命中</span><strong>{{ shadowResult.would_trigger }}</strong></div>
            <div class="stat"><span class="muted">新增命中</span><strong>{{ shadowResult.delta_triggered }}</strong></div>
            <div class="stat"><span class="muted">减少命中</span><strong>{{ shadowResult.delta_suppressed }}</strong></div>
          </div>
          <el-table :data="shadowResult.details" border size="small" max-height="320">
            <el-table-column label="时间" width="170">
              <template #default="{ row }"><span class="mono">{{ formatDateTime(row.ts) }}</span></template>
            </el-table-column>
            <el-table-column prop="type" label="类型" width="130" />
            <el-table-column prop="severity" label="级别" width="90" />
            <el-table-column label="当前" width="70">
              <template #default="{ row }">{{ row.current_triggered ? '命中' : '—' }}</template>
            </el-table-column>
            <el-table-column label="候选" width="70">
              <template #default="{ row }">{{ row.candidate_triggered ? '命中' : '—' }}</template>
            </el-table-column>
            <el-table-column prop="reason" label="原因" min-width="160" />
          </el-table>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 事件卡详情抽屉 -->
    <el-drawer v-model="incidentDrawer" title="事件卡详情（证据卡）" size="520px">
      <template v-if="incidentDetail">
        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="标题">{{ incidentDetail.title }}</el-descriptions-item>
          <el-descriptions-item label="摘要">{{ incidentDetail.summary }}</el-descriptions-item>
          <el-descriptions-item label="状态">{{ incidentLabel(incidentDetail.status) }}</el-descriptions-item>
          <el-descriptions-item label="置信度">
            {{ Math.round((incidentDetail.confidence || 0) * 100) }}%
            <span class="muted" v-if="incidentDetail.evidence_detail?.confidence_reason">
              （{{ incidentDetail.evidence_detail.confidence_reason }}）
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="建议">{{ incidentDetail.advice }}</el-descriptions-item>
          <el-descriptions-item label="人工备注">{{ incidentDetail.feedback_note || '—' }}</el-descriptions-item>
          <el-descriptions-item label="关联事件">{{ incidentDetail.event_count }} 条（待处理 {{ incidentDetail.pending_count }}）</el-descriptions-item>
        </el-descriptions>
        <div class="section-title">证据：事件</div>
        <el-table :data="incidentDetail.evidence_detail?.events || []" border size="small" max-height="220">
          <el-table-column prop="ts" label="时间" width="160">
            <template #default="{ row }"><span class="mono">{{ formatDateTime(row.ts) }}</span></template>
          </el-table-column>
          <el-table-column prop="type" label="类型" width="110" />
          <el-table-column prop="ack_status" label="状态" width="100" />
          <el-table-column prop="description" label="详情" min-width="150" show-overflow-tooltip />
        </el-table>
        <div class="section-title">证据：录像片段（{{ (incidentDetail.evidence_detail?.recordings || []).length }} 段）</div>
        <el-table :data="incidentDetail.evidence_detail?.recordings || []" border size="small" max-height="180">
          <el-table-column label="区间" min-width="220">
            <template #default="{ row }"><span class="mono">{{ formatDateTime(row.start) }} ~ {{ formatDateTime(row.end) }}</span></template>
          </el-table-column>
          <el-table-column prop="duration_sec" label="时长(秒)" width="90" />
        </el-table>
        <div v-if="incidentDetail.status === 'open'" class="drawer-actions">
          <el-button type="success" size="small" @click="feedbackIncident(incidentDetail, 'confirm')">确认事件</el-button>
          <el-button type="warning" size="small" @click="feedbackIncident(incidentDetail, 'reject')">驳回报警</el-button>
        </div>
      </template>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'
import { usePreviewStore } from '@/stores/preview'
import { formatDateTime, formatTimeShort, recentRange } from '@/utils/time'
import {
  insightsApi,
  rulesApi,
  searchApi,
  skillsApi,
  type AlertsAdviceResult,
  type CaseBrief,
  type DailyInsight,
  type DigestRecord,
  type IncidentBrief,
  type InvestigateResult,
  type ScenarioMemory,
  type ShadowRunResult,
  type SkillPack,
  type SkillRunResult,
} from '@/api/insights'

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
function typeLabel(t: string): string {
  return TYPE_LABEL[t] || t
}

const tab = ref('search')

/* ---------------- 语义检索 ---------------- */
const q = ref('')
const searchChannels = ref<number[]>([])
const searchKinds = ref<string[]>([])
const preSec = ref(5)
const postSec = ref(10)
const gapSec = ref(5)
const searching = ref(false)
const exporting = ref(false)
const searchResult = ref<any>(null)
const exportResult = ref<any>(null)

async function doSearch(): Promise<void> {
  const text = q.value.trim()
  if (!text) {
    ElMessage.warning('请输入检索内容')
    return
  }
  searching.value = true
  try {
    searchResult.value = await searchApi.search({
      q: text,
      channel_ids: searchChannels.value.length ? searchChannels.value.join(',') : undefined,
      kinds: searchKinds.value.length ? searchKinds.value.join(',') : undefined,
    })
    exportResult.value = null
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '检索失败')
  } finally {
    searching.value = false
  }
}

async function doSmartExport(): Promise<void> {
  if (!searchResult.value) return
  const tr = searchResult.value.parsed?.time_range
  const defaultRange = recentRange(24)
  exporting.value = true
  try {
    exportResult.value = await searchApi.smartExport({
      q: q.value.trim() || undefined,
      start: tr?.start ?? defaultRange.start,
      end: tr?.end ?? defaultRange.end,
      channel_ids: searchChannels.value.length ? searchChannels.value : undefined,
      pre_sec: preSec.value,
      post_sec: postSec.value,
      merge_gap_sec: gapSec.value,
    })
    ElMessage.success('片段导出计划已生成')
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '导出计划生成失败')
  } finally {
    exporting.value = false
  }
}

function openUrl(url: string): void {
  window.open(url, '_blank')
}

/* ---------------- 每日摘要 ---------------- */
const dailyDate = ref('')
const dailyLoading = ref(false)
const dailyPolishing = ref(false)
const dailyPushing = ref(false)
const daily = ref<DailyInsight | null>(null)
const history = ref<DigestRecord[]>([])

async function loadDaily(): Promise<void> {
  dailyLoading.value = true
  try {
    daily.value = await insightsApi.daily(dailyDate.value || undefined)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '每日摘要加载失败')
  } finally {
    dailyLoading.value = false
  }
}

async function polishDaily(): Promise<void> {
  dailyPolishing.value = true
  try {
    daily.value = await insightsApi.dailyPolish(dailyDate.value || undefined)
    ElMessage.success(daily.value?.summary?.mode === 'llm' ? '已由 AI 润色并归档' : 'LLM 不可用，已回退模板并归档')
    await loadHistory()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '润色失败')
  } finally {
    dailyPolishing.value = false
  }
}

async function pushDaily(): Promise<void> {
  dailyPushing.value = true
  try {
    const res = await insightsApi.dailyPush(dailyDate.value || undefined, true)
    const status = String(res.push_status || '')
    if (status === 'skipped') {
      ElMessage.info('未配置推送地址（NVR_DIGEST_WEBHOOK_URL），已跳过推送')
    } else if (status === 'failed') {
      ElMessage.error(`推送失败：${res.push_detail || '未知原因'}`)
    } else {
      ElMessage.success('每日摘要已推送')
    }
    await loadHistory()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '推送失败')
  } finally {
    dailyPushing.value = false
  }
}

async function loadHistory(): Promise<void> {
  try {
    const res = await insightsApi.dailyHistory(14)
    history.value = res.items || []
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '历史加载失败')
  }
}

function pushLabel(status?: string): string {
  if (!status) return '未推送'
  if (status === 'success') return '已推送'
  if (status === 'failed') return '推送失败'
  if (status === 'skipped') return '未配置'
  return status
}
function pushTagType(status?: string): 'success' | 'danger' | 'warning' | 'info' {
  if (status === 'success') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'skipped') return 'warning'
  return 'info'
}

/* ---------------- 告警复核 ---------------- */
const alertRange = ref<'1h' | '24h' | '7d'>('24h')
const windowMin = ref(5)
const alertsLoading = ref(false)
const alertsResult = ref<AlertsAdviceResult | null>(null)

function rangeHours(v: string): number {
  return v === '1h' ? 1 : v === '7d' ? 168 : 24
}

async function loadAlertsAdvice(): Promise<void> {
  const r = recentRange(rangeHours(alertRange.value))
  alertsLoading.value = true
  try {
    alertsResult.value = await insightsApi.alertsAdvice({ start: r.start, end: r.end, window_min: windowMin.value })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '复核建议生成失败')
  } finally {
    alertsLoading.value = false
  }
}

/* ---------------- 事件卡 ---------------- */
const incidentRange = ref<'24h' | '7d'>('24h')
const incidentStatus = ref('')
const incidentLoading = ref(false)
const incidentRefreshing = ref(false)
const incidents = ref<IncidentBrief[]>([])
const incidentDrawer = ref(false)
const incidentDetail = ref<IncidentBrief | null>(null)

async function loadIncidents(): Promise<void> {
  incidentLoading.value = true
  try {
    const res = await insightsApi.incidentsList({
      status: incidentStatus.value || undefined,
      limit: 50,
    })
    incidents.value = res.items || []
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '事件卡加载失败')
  } finally {
    incidentLoading.value = false
  }
}

async function refreshIncidents(): Promise<void> {
  const r = recentRange(rangeHours(incidentRange.value))
  incidentRefreshing.value = true
  try {
    const res = await insightsApi.incidentsRefresh({ start: r.start, end: r.end, window_min: 5 })
    ElMessage.success(`已派生事件卡：新建 ${res.created}，更新 ${res.updated}（共扫描 ${res.events_scanned} 条事件）`)
    await loadIncidents()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '事件卡派生失败')
  } finally {
    incidentRefreshing.value = false
  }
}

async function openIncident(id: number): Promise<void> {
  try {
    incidentDetail.value = await insightsApi.incidentDetail(id)
    incidentDrawer.value = true
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '事件卡详情加载失败')
  }
}

async function promptText(title: string, message: string): Promise<string | null> {
  try {
    const res = await ElMessageBox.prompt(message, title, {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputPlaceholder: '处理备注（可选）',
    })
    return res.value ?? ''
  } catch {
    return null
  }
}

async function feedbackIncident(row: IncidentBrief, action: 'confirm' | 'reject'): Promise<void> {
  if (action === 'reject') {
    const note = await promptText('驳回事件卡', '请填写驳回原因（可选，将记录在事件卡上）')
    if (note === null) return
    await doFeedback(row, action, note)
  } else {
    await doFeedback(row, action, '')
  }
}

async function doFeedback(row: IncidentBrief, action: 'confirm' | 'reject', note: string): Promise<void> {
  try {
    const res = await insightsApi.incidentFeedback(row.id, action, note)
    ElMessage.success(
      action === 'confirm'
        ? `已确认，回写 ${res.feedback_result?.events_updated ?? 0} 条事件`
        : `已驳回，回写 ${res.feedback_result?.events_updated ?? 0} 条事件`,
    )
    incidentDrawer.value = false
    await loadIncidents()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '反馈失败')
  }
}

function incidentLabel(status: string): string {
  const map: Record<string, string> = {
    open: '待确认',
    confirmed: '已确认',
    rejected: '已驳回',
    closed: '已关闭',
  }
  return map[status] || status
}
function incidentTagType(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'confirmed') return 'success'
  if (status === 'rejected') return 'danger'
  if (status === 'open') return 'warning'
  return 'info'
}

/* ---------------- 只读调查 Agent ---------------- */
const investigateQuestion = ref('')
const investigateChannels = ref<number[]>([])
const investigating = ref(false)
const investigateResult = ref<InvestigateResult | null>(null)
const cases = ref<CaseBrief[]>([])

async function doInvestigate(): Promise<void> {
  const text = investigateQuestion.value.trim()
  if (!text) {
    ElMessage.warning('请输入调查问题')
    return
  }
  investigating.value = true
  try {
    investigateResult.value = await insightsApi.investigate({
      question: text,
      channel_ids: investigateChannels.value.length ? investigateChannels.value : undefined,
    })
    await loadCases()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '调查失败')
  } finally {
    investigating.value = false
  }
}

async function loadCases(): Promise<void> {
  try {
    const res = await insightsApi.cases(10)
    cases.value = res.items || []
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'Case 列表加载失败')
  }
}

async function openCase(caseNo: string): Promise<void> {
  try {
    const res = await insightsApi.caseDetail(caseNo)
    investigateResult.value = {
      case_no: res.case_no,
      question: res.question,
      status: res.status,
      read_only: true,
      time_range: res.time_range || { start: 0, end: 0 },
      steps: res.steps || [],
      findings: res.findings || {},
      evidence: res.evidence || {},
      conclusion: res.conclusion || '',
      created_at: res.created_at || 0,
    }
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'Case 详情加载失败')
  }
}

async function setCaseStatus(caseNo: string, action: 'confirm' | 'close'): Promise<void> {
  try {
    const res = await insightsApi.caseStatus(caseNo, action)
    if (investigateResult.value && investigateResult.value.case_no === caseNo) {
      investigateResult.value.status = res.status
    }
    ElMessage.success(action === 'confirm' ? 'Case 已确认' : 'Case 已关闭')
    await loadCases()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : 'Case 状态更新失败')
  }
}

/* ---------------- 技能包与记忆 ---------------- */
const skillPacks = ref<SkillPack[]>([])
const skillRunningId = ref('')
const skillResult = ref<SkillRunResult | null>(null)
const memory = ref<ScenarioMemory | null>(null)
const memoryScene = ref('')
const memoryNote = ref('')
const memoryChannel = ref<number | ''>('')
const memorySaving = ref(false)

async function loadSkills(): Promise<void> {
  try {
    const res = await skillsApi.list()
    skillPacks.value = res.items || []
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '技能包加载失败')
  }
}

async function runSkill(id: string): Promise<void> {
  skillRunningId.value = id
  try {
    skillResult.value = await skillsApi.run(id)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '技能包执行失败')
  } finally {
    skillRunningId.value = ''
  }
}

async function loadMemory(): Promise<void> {
  try {
    memory.value = await skillsApi.memory(memoryScene.value.trim() || undefined)
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '场景记忆加载失败')
  }
}

async function addMemoryNote(): Promise<void> {
  const scene = memoryScene.value.trim()
  const note = memoryNote.value.trim()
  if (!scene || !note) {
    ElMessage.warning('场景与备注均不能为空')
    return
  }
  memorySaving.value = true
  try {
    await skillsApi.addMemory({
      scene,
      note,
      channel_id: memoryChannel.value === '' ? undefined : memoryChannel.value,
    })
    memoryNote.value = ''
    ElMessage.success('备注已添加')
    await loadMemory()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '备注添加失败')
  } finally {
    memorySaving.value = false
  }
}

/* ---------------- 规则回放 ---------------- */
const ruleKind = ref<'event_rule' | 'record_plan'>('event_rule')
const ruleChannel = ref<number | ''>('')
const versionsLoading = ref(false)
const versions = ref<any>(null)
const candidateJson = ref('')
const shadowRange = ref<'24h' | '7d' | '30d'>('7d')
const shadowLoading = ref(false)
const shadowResult = ref<ShadowRunResult | null>(null)

async function loadVersions(): Promise<void> {
  if (ruleChannel.value === '') return
  versionsLoading.value = true
  try {
    versions.value = await rulesApi.versions(ruleKind.value, ruleChannel.value)
    shadowResult.value = null
    candidateJson.value = JSON.stringify(
      versions.value.items?.find((x: any) => x.is_current)?.snapshot || {},
      null,
      2,
    )
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '规则版本加载失败')
  } finally {
    versionsLoading.value = false
  }
}

function fillCandidate(row: { snapshot: Record<string, any> }): void {
  candidateJson.value = JSON.stringify(row.snapshot, null, 2)
  ElMessage.success('已填入候选规则')
}

async function runShadow(): Promise<void> {
  if (ruleChannel.value === '') {
    ElMessage.warning('请先选择通道')
    return
  }
  let candidate: Record<string, any>
  try {
    candidate = JSON.parse(candidateJson.value)
  } catch {
    ElMessage.error('候选规则不是合法 JSON')
    return
  }
  const hours = shadowRange.value === '30d' ? 720 : shadowRange.value === '7d' ? 168 : 24
  const r = recentRange(hours)
  shadowLoading.value = true
  try {
    shadowResult.value = await rulesApi.shadow(ruleKind.value, ruleChannel.value, {
      candidate,
      start: r.start,
      end: r.end,
    })
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '影子回放失败')
  } finally {
    shadowLoading.value = false
  }
}

async function rollbackTo(row: { id: number; version: number }): Promise<void> {
  if (ruleChannel.value === '') return
  try {
    await ElMessageBox.confirm(
      `确认把${ruleKind.value === 'event_rule' ? '布防规则' : '录像策略'}回滚到 v${row.version}？回滚会生成新版本并下发到媒体服务。`,
      '回滚确认',
      { confirmButtonText: '继续', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  const confirmText = await promptText('输入确认文字', '请输入「回滚」以确认本次操作')
  if (confirmText === null) return
  try {
    const res = await rulesApi.rollback(ruleKind.value, ruleChannel.value, {
      version_id: row.id,
      confirm_text: confirmText.trim(),
    })
    ElMessage.success(
      `已回滚到 v${res.rolled_back_to}，生成新版本 v${res.new_version}` +
        (res.effective_sync === 'deferred' ? '（媒体同步延迟，下次生效同步时覆盖）' : ''),
    )
    await loadVersions()
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '回滚失败')
  }
}

/* ---------------- 通用 ---------------- */
function channelName(id: number): string {
  return preview.channels.find((c) => c.id === id)?.name || `${id} 号通道`
}
function goPlayback(channelId: number): void {
  router.push({ path: '/playback', query: { channel_id: String(channelId) } })
}
function copyText(text: string): void {
  void navigator.clipboard?.writeText(text)
  ElMessage.success('已复制')
}

watch(tab, (val) => {
  if (val === 'daily' && !daily.value) {
    void loadDaily()
    void loadHistory()
  } else if (val === 'alerts' && !alertsResult.value) {
    void loadAlertsAdvice()
  } else if (val === 'incidents' && incidents.value.length === 0) {
    void loadIncidents()
  } else if (val === 'investigate' && cases.value.length === 0) {
    void loadCases()
  } else if (val === 'skills') {
    if (skillPacks.value.length === 0) void loadSkills()
    if (!memory.value) void loadMemory()
  } else if (val === 'rules' && ruleChannel.value === '' && preview.channels.length > 0) {
    ruleChannel.value = preview.channels[0].id
    void loadVersions()
  }
})

watch(
  () => preview.channels.length,
  (n) => {
    if (tab.value === 'rules' && n > 0 && ruleChannel.value === '') {
      ruleChannel.value = preview.channels[0].id
      void loadVersions()
    }
  },
)

onMounted(() => {
  preview.loadChannels()
  void loadHistory()
})
</script>

<style scoped>
.insights-page { padding-bottom: var(--space-6); }
.insights-tabs { margin-top: var(--space-2); }
.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-3);
}
.block { padding: var(--space-4); margin-bottom: var(--space-3); }
.row { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); margin-bottom: var(--space-2); }
.tag-row { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); margin-bottom: var(--space-2); }
.insight-text { margin: var(--space-2) 0; line-height: 1.7; font-size: var(--fs-body); }
.section-title { font-weight: 600; margin: var(--space-3) 0 var(--space-2); color: var(--text-secondary); }
.stat-row { display: flex; gap: var(--space-4); margin-bottom: var(--space-2); }
.stat { display: flex; flex-direction: column; gap: 2px; min-width: 90px; }
.stat strong { font-size: 18px; }
.json-box {
  background: var(--bg-muted, var(--bg-hover));
  border-radius: var(--radius-md, 6px);
  padding: var(--space-2) var(--space-3);
  font-size: 12px;
  line-height: 1.5;
  max-height: 280px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}
.mono { font-family: var(--font-mono, monospace); }
.small { font-size: 12px; }
.copyable { cursor: pointer; color: var(--text-secondary); }
.copyable:hover { color: var(--primary); }
.muted { color: var(--text-secondary); font-size: var(--fs-aux); }
.warn-line { color: var(--warning); }
.ml-2 { margin-left: var(--space-2); }
.mb-2 { margin-bottom: var(--space-2); }
.mt-2 { margin-top: var(--space-2); }
.drawer-actions { margin-top: var(--space-4); display: flex; gap: var(--space-2); }
.type-tag { display: inline-block; padding: 2px 8px; border-radius: var(--radius-pill); font-size: var(--fs-aux); }
.sev-info { background: var(--info-soft); color: var(--info); }
.sev-warning { background: var(--warning-soft); color: var(--warning); }
.sev-critical { background: var(--danger-soft); color: var(--danger); }
.divider { width: 1px; height: 20px; background: var(--border-subtle); margin: 0 var(--space-1); }
</style>
