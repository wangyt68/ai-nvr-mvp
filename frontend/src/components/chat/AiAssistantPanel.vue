<template>
  <aside class="ai-panel" :class="{ collapsed: chat.collapsed }">
    <!-- 折叠态：保留 48px 图标条，一键展开（MVP-01B §5.6） -->
    <div v-if="chat.collapsed" class="collapsed-bar">
      <el-tooltip content="展开 AI 助手" placement="left">
        <el-button link @click="chat.toggleCollapsed()">
          <el-icon :size="20"><ChatDotRound /></el-icon>
        </el-button>
      </el-tooltip>
      <span class="status-dot" :class="chat.isAiUnavailable ? 'offline' : 'online'" />
    </div>

    <template v-else>
      <div class="panel-header">
        <div class="title-wrap">
          <el-icon :size="18" color="var(--primary)"><ChatDotRound /></el-icon>
          <strong>AI 助手</strong>
          <span class="status-dot" :class="chat.isAiUnavailable ? 'offline' : 'online'" />
          <span class="status-text">
            {{ chat.isAiUnavailable ? '恢复中' : chat.aiStatus.degraded ? '规则降级' : '在线' }}
          </span>
        </div>
        <div class="header-actions">
          <el-tooltip content="清空会话" placement="top">
            <el-button link size="small" @click="chat.clear()">
              <el-icon><Delete /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="折叠面板" placement="top">
            <el-button link size="small" @click="chat.toggleCollapsed()">
              <el-icon><ArrowRight /></el-icon>
            </el-button>
          </el-tooltip>
        </div>
      </div>

      <!-- E-09 顶栏黄条：AI 不可用时仅禁用对话发送，传统界面 100% 可用 -->
      <div v-if="chat.isAiUnavailable" class="e09-banner" role="alert">
        <span aria-hidden="true">⚠</span>
        <span>{{ E09_TEXT }}</span>
      </div>
      <div v-else-if="chat.aiStatus.degraded" class="degraded-banner">
        AI 已降级到规则解析，受控操作仍可用
      </div>

      <div ref="streamRef" class="message-stream">
        <CapabilityGuideCard
          v-if="chat.messages.length === 0"
          :guide="chat.guide"
          @pick="pickCommand"
        />

        <template v-for="msg in chat.messages" :key="msg.id">
          <div v-if="msg.role === 'user'" class="user-bubble">{{ msg.text }}</div>

          <div v-else-if="msg.card" class="assistant-msg">
            <ParseResultCard
              v-if="msg.card.kind === 'parsed_intent' && isParsed(msg.card)"
              :intent="msg.card.payload as ParsedIntent"
              :confirm-token="msg.card.confirmToken"
              :busy="chat.isBusy"
              @confirm="onMediumConfirm($event, msg.card.confirmToken)"
            />

            <DisambiguationCard
              v-else-if="msg.card.kind === 'clarification' && isClarification(msg.card)"
              :card-id="msg.card.id"
              :clarification="msg.card.payload as Clarification"
              :busy="chat.isBusy"
              @select="onClarificationSelect"
              @cancel="chat.send('取消')"
            />

            <MediumRiskConfirmCard
              v-else-if="msg.card.kind === 'confirm_medium' && isConfirmCard(msg.card)"
              :card="msg.card.payload as ConfirmCard"
              :busy="chat.isBusy"
              @confirm="onMediumConfirm($event, msg.card.confirmToken)"
            />

            <HighRiskConfirmCard
              v-else-if="msg.card.kind === 'confirm_high' && isConfirmCard(msg.card)"
              :card="msg.card.payload as ConfirmCard"
              :confirm-token="msg.card.confirmToken"
              :busy="chat.isBusy"
              @confirm="onHighConfirm"
              @cancel="onHighCancel"
            />

            <ExecutionReceiptCard
              v-else-if="msg.card.kind === 'receipts' && isReceipts(msg.card)"
              :receipts="msg.card.payload as Receipt[]"
              :message="msg.card.message"
              :status="msg.card.status"
              :audited="msg.card.audited"
              :undo-available="chat.lastUndoAvailable"
              :undo-unavailable-reason="chat.lastUndoUnavailableReason"
              :busy="chat.isBusy"
              :result-summary="msg.card.resultSummary"
              :undo-candidates="chat.undoCandidates"
              @retry="chat.retry()"
              @undo="chat.undo()"
              @load-undo-candidates="chat.loadUndoCandidates()"
              @undo-one="chat.undo($event)"
            />

            <QueryResultCard
              v-else-if="msg.card.kind === 'query_result' && isQueryResult(msg.card)"
              :result="msg.card.payload as QueryResult"
              :query-summary="msg.card.querySummary"
            />

            <AnswerCard
              v-else-if="msg.card.kind === 'answer' && isAnswer(msg.card)"
              :answer="msg.card.payload as AiAnswer"
              :audited="msg.card.audited"
            />

            <AlertNoticeCard
              v-else
              :code="msg.card.code || 'INTERNAL_ERROR'"
              :message="msg.card.message"
              :audited="msg.card.audited"
              @action="onAlertAction"
            />
          </div>
        </template>

        <!-- 12 态矩阵：解析中 / 执行中骨架，输入区禁止重复发送 -->
        <div v-if="chat.loading !== 'idle'" class="skeleton-bubble">
          <span class="dot" /><span class="dot" /><span class="dot" />
          <span class="muted">{{ chat.loading === 'parsing' ? '解析中…' : '执行中…' }}</span>
        </div>
      </div>

      <div class="panel-footer">
        <div class="quick-chips">
          <span class="muted">快捷示例：</span>
          <el-button
            v-for="cmd in quickCommands"
            :key="cmd"
            size="small"
            link
            type="primary"
            :disabled="!chat.canSend"
            @click="pickCommand(cmd)"
          >
            {{ shortChip(cmd) }}
          </el-button>
        </div>
        <div class="input-row">
          <el-input
            :model-value="chat.draft"
            type="textarea"
            :rows="2"
            resize="none"
            placeholder="输入指令或提问，可 @通道 引用…"
            :disabled="!chat.canSend"
            @update:model-value="chat.setDraft($event)"
            @keydown.enter.exact.prevent="submit"
          />
          <el-button
            type="primary"
            size="default"
            :loading="chat.isBusy"
            :disabled="!chat.canSend || !chat.draft.trim()"
            @click="submit"
          >
            发送
          </el-button>
        </div>
        <div class="footnote muted">AI 仅执行受控白名单操作，高风险需管理员二次确认并记入审计；纯提问仅作解答、不执行任何操作；操作结果摘要仅复述回执、查询结论仅复述查询结果，均以明细为准</div>
      </div>
    </template>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, ChatDotRound, Delete } from '@element-plus/icons-vue'
import { useChatStore } from '@/stores/chat'
import { useAuthStore } from '@/stores/auth'
import { ERROR_PRESENTATION } from '@/utils/error-map'
import { formatDateTime } from '@/utils/time'
import CapabilityGuideCard from './CapabilityGuideCard.vue'
import ParseResultCard from './ParseResultCard.vue'
import DisambiguationCard from './DisambiguationCard.vue'
import MediumRiskConfirmCard from './MediumRiskConfirmCard.vue'
import HighRiskConfirmCard from './HighRiskConfirmCard.vue'
import ExecutionReceiptCard from './ExecutionReceiptCard.vue'
import QueryResultCard from './QueryResultCard.vue'
import AnswerCard from './AnswerCard.vue'
import AlertNoticeCard from './AlertNoticeCard.vue'
import type {
  AiAnswer,
  ChatCard,
  Clarification,
  ConfirmCard,
  ParsedIntent,
  QueryResult,
  Receipt,
} from '@/types/api'

const chat = useChatStore()
const auth = useAuthStore()
const router = useRouter()
const streamRef = ref<HTMLElement | null>(null)

const E09_TEXT = ERROR_PRESENTATION.AI_UNAVAILABLE.title
let statusTimer: number | undefined

onMounted(() => {
  chat.init()
  // AI 自恢复（≤30s，M4）后自动解禁发送（E-09）
  statusTimer = window.setInterval(() => {
    if (chat.isAiUnavailable && auth.isLoggedIn) chat.refreshAiStatus()
  }, 10000)
})
onUnmounted(() => {
  if (statusTimer) window.clearInterval(statusTimer)
})

const quickCommands = computed(() => {
  const cmds = chat.guide.example_commands || []
  return auth.can('config') ? cmds.slice(0, 3) : cmds.filter((c) => !/改名|录像策略|布防/.test(c)).slice(0, 2)
})

function shortChip(cmd: string): string {
  return cmd.length > 14 ? `${cmd.slice(0, 14)}…` : cmd
}

function pickCommand(cmd: string): void {
  chat.setDraft(cmd)
}

function submit(): void {
  const text = chat.draft.trim()
  if (!text || !chat.canSend) return
  chat.send(text)
}

const isParsed = (c: ChatCard): c is ChatCard & { payload: ParsedIntent } => c.kind === 'parsed_intent'
const isClarification = (c: ChatCard): c is ChatCard & { payload: Clarification } => c.kind === 'clarification'
const isConfirmCard = (c: ChatCard): c is ChatCard & { payload: ConfirmCard } =>
  c.kind === 'confirm_medium' || c.kind === 'confirm_high'
const isReceipts = (c: ChatCard): c is ChatCard & { payload: Receipt[] } => c.kind === 'receipts'
const isQueryResult = (c: ChatCard): c is ChatCard & { payload: QueryResult } => c.kind === 'query_result'
const isAnswer = (c: ChatCard): c is ChatCard & { payload: AiAnswer } => c.kind === 'answer'

async function onMediumConfirm(action: 'confirm' | 'cancel', token?: string): Promise<void> {
  await chat.confirm(action, undefined, token)
}

async function onHighConfirm(confirmText: string, token?: string): Promise<void> {
  await chat.confirm('confirm', confirmText, token)
}

/** 高危取消为纯前端零副作用关闭（不调用 confirm/execute，不产生服务端副作用） */
function onHighCancel(): void {
  chat.dismissHighRisk()
}

/** 消歧回填：槽位回填后重新展示解析结果+动作清单（B1） */
async function onClarificationSelect(value: { channelId?: number; timeRange?: { start: number; end: number } }): Promise<void> {
  if (value.channelId !== undefined) {
    await chat.send(`选择 ${value.channelId} 号通道`)
  } else if (value.timeRange) {
    await chat.send(`回放时间 ${formatDateTime(value.timeRange.start)} 到 ${formatDateTime(value.timeRange.end)}`)
  }
}

function onAlertAction(action: string): void {
  if (action === 'example') {
    chat.setDraft(chat.guide.example_commands?.[0] || '')
    return
  }
  if (action === 'channels') {
    router.push('/config')
    return
  }
  if (action === 'storage') {
    router.push('/system')
    return
  }
  if (action === 'login') {
    router.push('/login')
  }
}

watch(
  () => chat.messages.length,
  async () => {
    await nextTick()
    if (streamRef.value) streamRef.value.scrollTop = streamRef.value.scrollHeight
  },
)
</script>

<style scoped>
.ai-panel {
  width: var(--layout-assistant);
  height: 100%;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
  border-left: 1px solid var(--border-subtle);
  transition: width 0.18s ease;
}
.ai-panel.collapsed { width: var(--layout-assistant-collapsed); }
.collapsed-bar {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-3);
  padding-top: var(--space-4);
}
.panel-header {
  height: 56px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 var(--space-4);
  border-bottom: 1px solid var(--border-subtle);
}
.title-wrap { display: flex; align-items: center; gap: var(--space-2); }
.status-dot { width: 7px; height: 7px; border-radius: 50%; }
.status-dot.online { background: var(--success); box-shadow: 0 0 6px var(--success); }
.status-dot.offline { background: var(--warning); }
.status-text { font-size: var(--fs-aux); color: var(--text-secondary); }
.header-actions { display: flex; gap: var(--space-1); }
.e09-banner {
  background: var(--warning-soft);
  color: var(--warning);
  border-bottom: 1px solid var(--warning);
  padding: var(--space-2) var(--space-4);
  font-size: var(--fs-aux);
  display: flex;
  gap: var(--space-2);
}
.degraded-banner {
  background: var(--info-soft);
  color: var(--info);
  border-bottom: 1px solid var(--info);
  padding: var(--space-2) var(--space-4);
  font-size: var(--fs-aux);
}
.message-stream {
  flex: 1;
  overflow-y: auto;
  padding: var(--space-4);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
.user-bubble {
  align-self: flex-end;
  max-width: 88%;
  background: var(--primary-soft);
  border: 1px solid var(--primary);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  word-break: break-word;
}
.assistant-msg { display: flex; flex-direction: column; }
.skeleton-bubble {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-3);
  background: var(--bg-elevated);
  border-radius: var(--radius-md);
  align-self: flex-start;
}
.skeleton-bubble .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-secondary);
  animation: pulse 1s infinite ease-in-out;
}
.skeleton-bubble .dot:nth-child(2) { animation-delay: 0.15s; }
.skeleton-bubble .dot:nth-child(3) { animation-delay: 0.3s; }
@keyframes pulse {
  0%, 100% { opacity: 0.3; }
  50% { opacity: 1; }
}
.panel-footer {
  flex-shrink: 0;
  border-top: 1px solid var(--border-subtle);
  padding: var(--space-3) var(--space-4);
}
.quick-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px var(--space-1);
  margin-bottom: var(--space-2);
}
.input-row { display: flex; align-items: stretch; gap: var(--space-2); }
.input-row :deep(.el-textarea__inner) { font-size: var(--fs-body); }
.input-row .el-button { flex-shrink: 0; }
.footnote { margin-top: var(--space-2); line-height: 1.4; }

/* 窄屏 < 1280px：助手面板以抽屉覆盖内容区，不挤压视频预览（MVP-01B §5.6） */
@media (max-width: 1279px) {
  .ai-panel {
    position: fixed;
    right: 0;
    top: var(--layout-topbar);
    bottom: 0;
    z-index: 1000;
    box-shadow: var(--shadow-lg);
  }
}
</style>
