<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { request } from './api'
import { localInputTime, time, type Requisition, type Role } from './domain'

interface Batch {
  line_id: string
  batch_id: string
  quantity: number
  arrival_at: string | null
  evidence: string
  matches_spec: boolean
}

type EditableBatch = Omit<Batch, 'quantity'> & { quantity: number | null }

interface Source extends Omit<Batch, 'line_id'> {
  kind: string
  reserved: number
  included: number
  pending: number
  reason: string
}

interface ImpactLine {
  line_id: string
  name: string
  unit: string
  deadline: string
  required: number
  available: number
  shortage: number
  pending: number
  shortage_if_pending_arrives: number
  sources: Source[]
}

interface ExtractedLine {
  line_id: string
  status: 'proposed' | 'unchanged' | 'needs_confirmation'
  evidence: string | null
  batches: Pick<Batch, 'quantity' | 'arrival_at' | 'evidence'>[]
}

const props = defineProps<{ role: Role; requisition: Requisition }>()
const scenarios = ref<Record<string, string>>({})
const scenario = ref('baseline')
const commitments = ref<EditableBatch[]>([])
const result = ref<ImpactLine[]>()
const busy = ref(false)
const error = ref('')
const text = ref('')
const preview = ref<ExtractedLine[]>()
const processedText = ref('')
const reviewLines = ref<string[]>([])
const confirmations = ref<Record<string, string>>({})
const notice = ref('')
const extracting = ref(false)
const extractionLabels = {
  proposed: '建议替换整行计划', unchanged: '沿用当前计划', needs_confirmation: '需人工核对整行',
}
const reasons: Record<string, string> = {
  stock_after_reservation: '扣除其他活动预留', included: '按期计入',
  late_arrival: '晚于需用时间', arrival_unknown: '到货时间待确认',
  duplicate_batch: '重复批次，已计一次', no_supply: '无供给', spec_mismatch: '规格不符',
}
const sourceNames: Record<string, string> = { stock: '库房现货', supplier: '商家承诺', inbound: '模拟在途' }
const path = () => `/requisitions/${props.requisition.id}/delivery-impact`

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  result.value = undefined
  try {
    await action()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '无法完成试算。'
  } finally {
    busy.value = false
  }
}

function load() {
  if (commitments.value.length && !window.confirm('载入示例将替换当前交付计划。确认继续？')) return
  return run(async () => {
    const sample = await request<{ scenarios: Record<string, string>; commitments: Batch[] }>(
      props.role, `${path()}/scenarios`,
    )
    scenarios.value = sample.scenarios
    commitments.value = sample.commitments.map(batch => ({
      ...batch, arrival_at: localInputTime(batch.arrival_at),
    }))
    reviewLines.value = []
    confirmations.value = {}
    processedText.value = ''
    preview.value = undefined
    notice.value = ''
  })
}

const pendingText = computed(() => text.value.trim() !== processedText.value)
const rowsFor = (id: string) => commitments.value.filter(batch => batch.line_id === id)
const signature = (id: string) => JSON.stringify(rowsFor(id))
const lineName = (id: string) => props.requisition.lines.find(line => line.id === id)?.name ?? id
const lineConfirmed = (id: string) => confirmations.value[id] === signature(id)
const pendingLines = computed(() => reviewLines.value.filter(id => !lineConfirmed(id)))
const canCalculate = computed(() => !busy.value && !pendingText.value && !preview.value && !pendingLines.value.length)

watch([scenario, commitments], () => {
  result.value = undefined
  for (const id of reviewLines.value) {
    if (confirmations.value[id] && !lineConfirmed(id)) delete confirmations.value[id]
  }
}, { deep: true })

function clearText() {
  text.value = ''
  processedText.value = ''
  preview.value = undefined
  notice.value = ''
  error.value = ''
}

watch(text, () => {
  preview.value = undefined
  result.value = undefined
  notice.value = ''
})

async function extract() {
  if (!text.value.trim()) return
  preview.value = undefined
  notice.value = ''
  extracting.value = true
  await run(async () => {
    const { lines } = await request<{ lines: ExtractedLine[] }>(props.role, `${path()}/extract`, {
      text: text.value.trim(), method: 'rule',
    })
    preview.value = props.requisition.lines.map(line => lines.find(row => row.line_id === line.id)
      ?? { line_id: line.id, status: 'needs_confirmation', evidence: null, batches: [] })
  })
  extracting.value = false
}

function emptyBatch(line_id: string): EditableBatch {
  return { line_id, batch_id: '', quantity: null, arrival_at: null, evidence: '', matches_spec: false }
}

function applyPreview() {
  if (!preview.value || !commitments.value.length || busy.value) return
  const replacement: EditableBatch[] = []
  const requiresReview = new Set(reviewLines.value)
  for (const line of preview.value) {
    if (line.status === 'unchanged' && rowsFor(line.line_id).length) {
      replacement.push(...rowsFor(line.line_id))
      continue
    }
    requiresReview.add(line.line_id)
    if (line.status === 'proposed' && line.batches.length) {
      replacement.push(...line.batches.map(batch => ({
        ...emptyBatch(line.line_id), ...batch, arrival_at: localInputTime(batch.arrival_at),
      })))
    } else {
      replacement.push(emptyBatch(line.line_id))
    }
  }
  if (replacement.length > 30) {
    error.value = '建议超过 30 个批次，请先手工核对。'
    return
  }
  for (const line of preview.value) {
    if (line.status !== 'unchanged') delete confirmations.value[line.line_id]
  }
  commitments.value = replacement
  reviewLines.value = [...requiresReview]
  processedText.value = text.value.trim()
  preview.value = undefined
  error.value = ''
  notice.value = '已更新试算表。请核对各行计划并填写物理批次编号。'
}

function confirmLine(id: string) {
  const rows = rowsFor(id)
  if (!rows.length || rows.some(batch => !batch.batch_id.trim() || !batch.evidence.trim()
    || typeof batch.quantity !== 'number' || !Number.isInteger(batch.quantity)
    || batch.quantity < 0 || batch.quantity > 1_000_000)) {
    error.value = `请补齐${lineName(id)}的批次编号、数量和原文依据。无供给时请明确填写数量 0。`
    return
  }
  error.value = ''
  confirmations.value[id] = signature(id)
}

function calculate() {
  if (!canCalculate.value) return
  return run(async () => {
    const response = await request<{ lines: ImpactLine[] }>(props.role, path(), {
      scenario: scenario.value,
      commitments: commitments.value.map(batch => ({
        ...batch, arrival_at: batch.arrival_at ? `${batch.arrival_at}+08:00` : null,
      })),
    })
    result.value = response.lines
  })
}
</script>

<template>
  <section id="delivery-impact" aria-labelledby="impact-title">
    <div class="section-heading">
      <h2 id="impact-title">交期变更影响</h2>
      <button type="button" :disabled="busy" @click="load">载入模拟交付计划</button>
    </div>
    <p class="helper">用已核对的分批到货计划与模拟库存、在途快照试算。仅有发货承诺时，到货时间可留空。</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="helper" role="status">{{ notice }}</p>
    <div v-if="commitments.length" class="panel editor proposal-editor">
      <label for="delivery-change-source">供应商变更原文</label>
      <textarea id="delivery-change-source" v-model="text" rows="4" maxlength="8000" :disabled="busy"
        placeholder="粘贴含物料名称、分批数量和交期的消息"></textarea>
      <div class="actions">
        <button type="button" :disabled="busy || !text.trim()" @click="extract">
          {{ extracting ? '规则提取中…' : '规则提取' }}
        </button>
        <button v-if="text || preview" type="button" :disabled="busy" @click="clearText">清除本次原文与预览</button>
      </div>
      <p v-if="pendingText" class="helper">应用建议并确认各行计划。也可清除本次原文，继续使用当前试算表。</p>
      <div v-if="preview" class="table-scroll" tabindex="0" aria-label="分批承诺提取建议">
        <table>
          <caption>分批承诺提取建议</caption>
          <thead><tr><th scope="col">物料</th><th scope="col">核对状态</th><th scope="col">建议批次</th><th scope="col">原文依据</th></tr></thead>
          <tbody>
            <tr v-for="line in preview" :key="line.line_id">
              <th scope="row">{{ lineName(line.line_id) }}</th>
              <td>{{ extractionLabels[line.status] }}</td>
              <td>
                <ul v-if="line.batches.length">
                  <li v-for="(batch, index) in line.batches" :key="index">
                    {{ batch.quantity }} {{ requisition.lines.find(row => row.id === line.line_id)?.unit }} ·
                    {{ batch.arrival_at ? time(batch.arrival_at) : '到货时间待确认' }}
                    <p class="helper">{{ batch.evidence }}</p>
                  </li>
                </ul>
                <span v-else>—</span>
              </td>
              <td>{{ line.evidence ?? '暂无可核对原文' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="preview" class="actions">
        <button type="button" class="primary" :disabled="busy" @click="applyPreview">应用建议到试算表</button>
      </div>
    </div>
    <form v-if="commitments.length" class="panel editor" @submit.prevent="calculate">
      <fieldset :disabled="busy" class="line-fields">
        <legend>模拟供给快照</legend>
        <select v-model="scenario" aria-label="模拟供给快照">
          <option v-for="(label, key) in scenarios" :key="key" :value="key">{{ label }}</option>
        </select>
      </fieldset>
      <fieldset v-for="(batch, index) in commitments" :key="index" class="line-fields" :disabled="busy">
        <legend>交付批次 {{ index + 1 }}</legend>
        <div class="field-pairs">
          <label>物料
            <select v-model="batch.line_id">
              <option v-for="line in requisition.lines" :key="line.id" :value="line.id">{{ line.name }}</option>
            </select>
          </label>
          <label>批次编号 <input v-model.trim="batch.batch_id" required maxlength="1000"></label>
          <label>数量 <input v-model.number="batch.quantity" type="number" min="0" max="1000000" required></label>
          <label>承诺到货（北京时间） <input v-model="batch.arrival_at" type="datetime-local" step="1"></label>
          <label>原文依据 <input v-model.trim="batch.evidence" required maxlength="1000"></label>
          <label class="check-row"><input v-model="batch.matches_spec" type="checkbox">规格匹配</label>
        </div>
        <button v-if="commitments.length > 1" type="button" :disabled="busy" @click="commitments.splice(index, 1)">移除批次</button>
      </fieldset>
      <div class="actions">
        <button type="button" :disabled="busy || commitments.length >= 30"
          @click="commitments.push(emptyBatch(requisition.lines[0].id))">添加批次</button>
        <button type="submit" class="primary" :disabled="!canCalculate">{{ busy && !extracting ? '正在试算…' : '计算交期影响' }}</button>
      </div>
      <p v-if="pendingLines.length" class="helper">
        请先核对 {{ pendingLines.map(lineName).join('、') }} 的整行交付计划。规格未勾选的批次将按规格不符处理。
      </p>
      <div v-if="reviewLines.length" class="actions">
        <button v-for="id in reviewLines" :key="id" type="button" :disabled="busy || lineConfirmed(id)"
          @click="confirmLine(id)">{{ lineConfirmed(id) ? `已确认${lineName(id)}整行计划` : `确认${lineName(id)}整行计划` }}</button>
      </div>
    </form>
    <article v-for="line in result" :key="line.line_id" class="panel editor">
      <h3>{{ line.name }}</h3>
      <p>需用 {{ line.required }} {{ line.unit }}，截止 {{ time(line.deadline) }}。</p>
      <p><strong>截止前预计可用 {{ line.available }} {{ line.unit }}，缺口 {{ line.shortage }} {{ line.unit }}。</strong></p>
      <p v-if="line.pending">另有 {{ line.pending }} {{ line.unit }}待确认，若全部按期到达，缺口为 {{ line.shortage_if_pending_arrives }} {{ line.unit }}。</p>
      <div class="table-scroll" tabindex="0" :aria-label="`${line.name}供给明细`">
        <table>
          <thead><tr><th scope="col">来源</th><th scope="col">数量</th><th scope="col">到货</th><th scope="col">判断</th><th scope="col">依据</th></tr></thead>
          <tbody><tr v-for="(source, index) in line.sources" :key="index">
            <td>{{ sourceNames[source.kind] }} · {{ source.batch_id }}</td>
            <td>{{ source.quantity }}；计入 {{ source.included }}<template v-if="source.reserved">；预留 {{ source.reserved }}</template></td>
            <td>{{ source.kind === 'stock' ? '在库' : source.arrival_at ? time(source.arrival_at) : '未知' }}</td>
            <td>{{ reasons[source.reason] }}</td><td>{{ source.evidence }}</td>
          </tr></tbody>
        </table>
      </div>
    </article>
  </section>
</template>

<style scoped>
.proposal-editor textarea { width: 100%; }
.proposal-editor td { overflow-wrap: anywhere; }
.proposal-editor td ul { margin: 0; padding-left: 1.15rem; }
.proposal-editor td li + li { margin-top: .45rem; }
.proposal-editor td p { margin: .2rem 0; }
</style>
