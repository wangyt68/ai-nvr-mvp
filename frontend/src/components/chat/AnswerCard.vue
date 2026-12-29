<template>
  <div class="chat-card answer-card">
    <div class="card-head">
      <span class="head-icon" aria-hidden="true">✦</span>
      <strong>AI 回答</strong>
      <span v-if="answer.model" class="model-tag" :title="`${answer.provider || ''}/${answer.model}`">
        {{ answer.model }}
      </span>
      <span class="readonly-tag">仅解答 · 未执行操作</span>
    </div>

    <div class="answer-body">
      <template v-for="(ln, i) in lines" :key="i">
        <div v-if="ln.type === 'blank'" class="gap" />
        <div v-else class="line" :class="ln.type">
          <span v-if="ln.type === 'li'" class="bullet" aria-hidden="true">•</span>
          <span class="line-text">
            <template v-for="(seg, j) in ln.segs" :key="j">
              <strong v-if="seg.bold">{{ seg.text }}</strong>
              <template v-else>{{ seg.text }}</template>
            </template>
          </span>
        </div>
      </template>
    </div>

    <div class="answer-meta">
      <span v-if="usedLabels.length" class="meta-item">
        参考实时数据：{{ usedLabels.join(' / ') }}
      </span>
      <span v-else-if="answer.grounded === false" class="meta-item">
        未取到实时数据 · 仅通用说明
      </span>
      <span v-if="answer.latency_ms" class="meta-item muted">
        用时 {{ (answer.latency_ms / 1000).toFixed(1) }}s
      </span>
      <AuditedHint :audited="audited" />
    </div>

    <div class="notice muted">
      {{ answer.notice || '以上为 AI 生成回答，仅提供信息与指引，未执行任何设备操作' }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import AuditedHint from '@/components/common/AuditedHint.vue'
import type { AiAnswer } from '@/types/api'

const props = defineProps<{ answer: AiAnswer; audited?: boolean | null }>()

const TOOL_LABELS: Record<string, string> = {
  'channel.list': '通道列表',
  'device.status': '设备状态',
  'storage.status': '存储状态',
  'event.query': '事件查询',
  'record.query': '录像查询',
}

interface Seg {
  text: string
  bold: boolean
}

interface Line {
  type: 'p' | 'li' | 'h' | 'blank'
  segs: Seg[]
}

/** 仅做极简安全排版（段落 / 列表 / 加粗），不使用 v-html，杜绝模型输出注入 HTML */
function parseSegments(text: string): Seg[] {
  const segs: Seg[] = []
  const re = /\*\*(.+?)\*\*/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) segs.push({ text: text.slice(last, m.index), bold: false })
    segs.push({ text: m[1], bold: true })
    last = m.index + m[0].length
  }
  if (last < text.length) segs.push({ text: text.slice(last), bold: false })
  return segs.length ? segs : [{ text, bold: false }]
}

const lines = computed<Line[]>(() => {
  const raw = String(props.answer.text || '')
    .replace(/\r\n/g, '\n')
    .split('\n')
  const out: Line[] = []
  for (const original of raw) {
    const line = original.trimEnd()
    if (!line.trim()) {
      if (out.length && out[out.length - 1].type !== 'blank') out.push({ type: 'blank', segs: [] })
      continue
    }
    // 忽略模型偶发输出的代码围栏标记
    if (/^\s*```/.test(line)) continue
    const stripped = line.trim()
    let type: Line['type'] = 'p'
    let content = stripped
    if (/^#{1,4}\s+/.test(stripped)) {
      type = 'h'
      content = stripped.replace(/^#{1,4}\s+/, '')
    } else if (/^[-*•]\s+/.test(stripped)) {
      type = 'li'
      content = stripped.replace(/^[-*•]\s+/, '')
    } else if (/^\d+[.)、]\s*/.test(stripped)) {
      type = 'li'
      content = stripped.replace(/^\d+[.)、]\s*/, '')
    }
    out.push({ type, segs: parseSegments(content) })
  }
  while (out.length && out[out.length - 1].type === 'blank') out.pop()
  return out
})

const usedLabels = computed(() =>
  (props.answer.data_used || []).map((t) => TOOL_LABELS[t] || t),
)
</script>

<style scoped>
.chat-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-left: 3px solid var(--primary);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.card-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
  flex-wrap: wrap;
}
.head-icon { color: var(--primary); font-weight: 700; }
.model-tag {
  font-size: var(--fs-aux);
  color: var(--primary);
  background: var(--primary-soft);
  border-radius: var(--radius-pill);
  padding: 1px 8px;
  line-height: 1.6;
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.readonly-tag {
  font-size: var(--fs-aux);
  color: var(--text-secondary);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
  padding: 1px 8px;
  line-height: 1.6;
}
.answer-body {
  font-size: var(--fs-body);
  line-height: 1.7;
  color: var(--text-primary);
  word-break: break-word;
}
.line { display: flex; gap: 6px; }
.line.h { font-weight: 600; margin-top: 2px; }
.line.li .bullet { color: var(--primary); flex: 0 0 auto; }
.gap { height: var(--space-2); }
.answer-meta {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
  margin-top: var(--space-2);
  font-size: var(--fs-aux);
}
.meta-item { color: var(--text-secondary); }
.meta-item.muted { color: var(--text-tertiary); }
.notice {
  margin-top: 4px;
  font-size: var(--fs-aux);
}
</style>
