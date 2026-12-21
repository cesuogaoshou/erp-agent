<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError, request } from './api'
import { time, type Requisition, type Role } from './domain'

type AdjustmentKind = 'return' | 'void'

interface WarehouseState {
  lines: {
    line_id: string; name: string; unit: string; received_quantity: number;
    stocked_quantity: number; issued_quantity: number; available_quantity: number;
  }[]
  pending: { receipt_ref: string; line_id: string; quantity: number }[]
  movements: {
    kind: 'in' | 'out'; reference: string; line_id: string; quantity: number;
    recorded_at: string; recipient: string | null;
  }[]
  adjustments: {
    adjustment_ref: string; issue_ref: string; kind: AdjustmentKind; line_id: string;
    quantity: number; reason: string; recorded_at: string;
  }[]
}

const props = defineProps<{ role: Role; requisition: Requisition; receiptRevision: number }>()
const state = ref<WarehouseState>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const issueLine = ref('')
const issueRef = ref('')
const issueQuantity = ref<number | ''>('')
const recipient = ref('')
const adjustmentIssue = ref('')
const adjustmentKind = ref<AdjustmentKind>('return')
const adjustmentRef = ref('')
const adjustmentQuantity = ref<number | ''>('')
const adjustmentReason = ref('')
const path = () => `/requisitions/${props.requisition.id}/warehouse`
const lines = computed(() => new Map(state.value?.lines.map(line => [line.line_id, line])))
const canIssue = computed(() => Boolean(
  issueLine.value && issueRef.value && recipient.value &&
  typeof issueQuantity.value === 'number' && Number.isInteger(issueQuantity.value) && issueQuantity.value > 0,
))
const outbound = computed(() => state.value?.movements.filter(row => row.kind === 'out') ?? [])
const originalIssue = computed(() => outbound.value.find(row => row.reference === adjustmentIssue.value))
const adjustmentHistory = computed(() => state.value?.adjustments ?? [])
const remainingForAdjustment = computed(() => {
  const adjusted = adjustmentHistory.value
    .filter(row => row.issue_ref === adjustmentIssue.value)
    .reduce((sum, row) => sum + row.quantity, 0)
  return (originalIssue.value?.quantity ?? 0) - adjusted
})
const quantityToAdjust = computed(() => adjustmentKind.value === 'void'
  ? originalIssue.value?.quantity : adjustmentQuantity.value)
const adjustmentMessage = computed(() => {
  const original = originalIssue.value
  const quantity = quantityToAdjust.value
  if (!original || !adjustmentRef.value || !adjustmentReason.value ||
      typeof quantity !== 'number' || !Number.isInteger(quantity) || quantity < 1) return ''
  const existing = adjustmentHistory.value.find(row => row.adjustment_ref === adjustmentRef.value)
  if (existing?.issue_ref === original.reference && existing.kind === adjustmentKind.value &&
      existing.quantity === quantity && existing.reason === adjustmentReason.value) return ''
  if (adjustmentKind.value === 'void' && remainingForAdjustment.value !== original.quantity) {
    return '已有退回或冲销记录，仅可整笔冲销未调整过的领用。'
  }
  if (quantity > remainingForAdjustment.value) return '退回数量超过该笔领用的可退数量。'
  return ''
})
const canAdjust = computed(() => Boolean(
  originalIssue.value && adjustmentRef.value && adjustmentReason.value && !adjustmentMessage.value &&
  typeof quantityToAdjust.value === 'number' && Number.isInteger(quantityToAdjust.value) && quantityToAdjust.value > 0,
))
const adjustmentLabels = { return: '退回入库', void: '领用冲销' }
let revision = 0

function setState(value: WarehouseState) {
  state.value = value
  if (!lines.value.has(issueLine.value)) {
    issueLine.value = value.lines.find(line => line.available_quantity > 0)?.line_id ?? value.lines[0]?.line_id ?? ''
  }
  if (!originalIssue.value) adjustmentIssue.value = outbound.value[0]?.reference ?? ''
}

async function load() {
  const attempt = ++revision
  loading.value = true
  error.value = ''
  try {
    const value = await request<WarehouseState>(props.role, path())
    if (attempt === revision) setState(value)
  } catch (cause) {
    if (attempt !== revision) return
    state.value = undefined
    error.value = cause instanceof Error ? cause.message : '无法读取库房台账。'
  } finally {
    if (attempt === revision) loading.value = false
  }
}

function refresh() {
  notice.value = ''
  void load()
}

watch(() => [props.role, props.requisition, props.receiptRevision] as const, ([role, requisition], previous) => {
  if (!previous || role !== previous[0] || requisition.id !== previous[1].id) {
    state.value = undefined
    issueLine.value = ''
    issueRef.value = ''
    issueQuantity.value = ''
    recipient.value = ''
    adjustmentIssue.value = ''
    adjustmentKind.value = 'return'
    adjustmentRef.value = ''
    adjustmentQuantity.value = ''
    adjustmentReason.value = ''
  }
  refresh()
}, { immediate: true })

async function record(endpoint: '/stock-in' | '/issues' | '/adjustments', payload: object) {
  if (props.role !== 'warehouse' || saving.value || loading.value) return
  const attempt = revision
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const value = await request<WarehouseState>(props.role, path() + endpoint, payload)
    if (attempt !== revision) {
      await load()
      return
    }
    setState(value)
    if (endpoint === '/issues') {
      issueRef.value = ''
      issueQuantity.value = ''
      recipient.value = ''
    }
    if (endpoint === '/adjustments') {
      adjustmentRef.value = ''
      adjustmentQuantity.value = ''
      adjustmentReason.value = ''
    }
    const notices = { '/stock-in': '已入库。', '/issues': '已登记领用。', '/adjustments': '已登记调整。' }
    notice.value = notices[endpoint]
  } catch (cause) {
    if (attempt !== revision) return
    if (cause instanceof ApiError && cause.status === 409) {
      const retry = load()
      const refreshRevision = revision
      await retry
      if (refreshRevision !== revision) return
    }
    error.value = cause instanceof Error ? cause.message : '操作未完成，请用原凭据核对记录后重试。'
  } finally {
    saving.value = false
  }
}

function issue() {
  if (!canIssue.value) return
  void record('/issues', {
    issue_ref: issueRef.value, line_id: issueLine.value, quantity: issueQuantity.value, recipient: recipient.value,
  })
}

function adjustIssue() {
  if (!canAdjust.value) return
  void record('/adjustments', {
    adjustment_ref: adjustmentRef.value, issue_ref: adjustmentIssue.value, kind: adjustmentKind.value,
    quantity: quantityToAdjust.value, reason: adjustmentReason.value,
  })
}
</script>

<template>
  <section id="warehouse" aria-labelledby="warehouse-title">
    <div class="section-heading">
      <h2 id="warehouse-title">库房与领用</h2>
      <button type="button" :disabled="loading || saving" @click="refresh">刷新库房</button>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="loading && !state" class="helper" role="status">正在读取库房台账…</p>
    <p v-else-if="state && !state.lines.length" class="panel inset-text">方案获批并完成收货登记后，库房可按收货凭据入库。</p>
    <template v-if="state?.lines.length">
      <div class="panel table-scroll" tabindex="0" aria-label="本请购单库房余额">
        <table>
          <thead><tr>
            <th scope="col">物料</th><th scope="col">验收实收</th><th scope="col">累计入库</th>
            <th scope="col">净领用</th><th scope="col">可领余额</th>
          </tr></thead>
          <tbody>
            <tr v-for="line in state.lines" :key="line.line_id">
              <th scope="row">{{ line.name }}</th><td>{{ line.received_quantity }} {{ line.unit }}</td>
              <td>{{ line.stocked_quantity }} {{ line.unit }}</td><td>{{ line.issued_quantity }} {{ line.unit }}</td>
              <td>{{ line.available_quantity }} {{ line.unit }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <h3>待入库凭据</h3>
      <p v-if="!state.pending.length" class="panel inset-text">暂无待入库凭据。</p>
      <div v-else class="panel table-scroll" tabindex="0" aria-label="待入库凭据">
        <table>
          <thead><tr>
            <th scope="col">收货凭据编号</th><th scope="col">物料</th><th scope="col">合格数量</th>
            <th v-if="role === 'warehouse'" scope="col">操作</th>
          </tr></thead>
          <tbody>
            <tr v-for="entry in state.pending" :key="entry.receipt_ref">
              <th scope="row">{{ entry.receipt_ref }}</th>
              <td>{{ lines.get(entry.line_id)?.name ?? entry.line_id }}</td>
              <td>{{ entry.quantity }} {{ lines.get(entry.line_id)?.unit }}</td>
              <td v-if="role === 'warehouse'">
                <button type="button" :disabled="saving || loading" @click="record('/stock-in', { receipt_ref: entry.receipt_ref })">
                  入库
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <form v-if="role === 'warehouse'" class="panel editor" @submit.prevent="issue">
        <h3>活动组领用</h3>
        <p class="helper">物料交给领用方后登记。提交结果不明时，使用原领用凭据及内容重试。</p>
        <label for="issue-line">领用物料</label>
        <select id="issue-line" v-model="issueLine" :disabled="saving || loading" required>
          <option v-for="line in state.lines" :key="line.line_id" :value="line.line_id">
            {{ line.name }}（可领 {{ line.available_quantity }} {{ line.unit }}）
          </option>
        </select>
        <label for="issue-ref">领用凭据编号</label>
        <input id="issue-ref" v-model.trim="issueRef" maxlength="120" :disabled="saving || loading" required>
        <label for="issue-quantity">领用数量</label>
        <input id="issue-quantity" v-model.number="issueQuantity" type="number" min="1" max="1000000" step="1"
          :disabled="saving || loading" required>
        <label for="issue-recipient">领用方</label>
        <input id="issue-recipient" v-model.trim="recipient" maxlength="120" :disabled="saving || loading" required>
        <div class="actions">
          <button type="submit" class="primary" :disabled="saving || loading || !canIssue">登记领用</button>
        </div>
      </form>
      <h3>出入库记录</h3>
      <p v-if="!state.movements.length" class="panel inset-text">暂无出入库记录。</p>
      <div v-else class="panel table-scroll" tabindex="0" aria-label="出入库记录">
        <table>
          <thead><tr>
            <th scope="col">类型</th><th scope="col">凭据编号</th><th scope="col">物料</th>
            <th scope="col">数量</th><th scope="col">领用方</th><th scope="col">登记时间（北京时间）</th>
          </tr></thead>
          <tbody>
            <tr v-for="entry in state.movements" :key="`${entry.kind}-${entry.reference}`">
              <td>{{ entry.kind === 'in' ? '入库' : '领用出库' }}</td><th scope="row">{{ entry.reference }}</th>
              <td>{{ lines.get(entry.line_id)?.name ?? entry.line_id }}</td>
              <td>{{ entry.quantity }} {{ lines.get(entry.line_id)?.unit }}</td><td>{{ entry.recipient ?? '—' }}</td>
              <td>{{ time(entry.recorded_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <form v-if="role === 'warehouse' && outbound.length" class="panel editor" @submit.prevent="adjustIssue">
        <h3>领用退回与冲销</h3>
        <label for="adjustment-issue">原领用凭据</label>
        <select id="adjustment-issue" v-model="adjustmentIssue" :disabled="saving || loading" required>
          <option v-for="entry in outbound" :key="entry.reference" :value="entry.reference">
            {{ entry.reference }} · {{ lines.get(entry.line_id)?.name ?? entry.line_id }} · {{ entry.recipient }}
          </option>
        </select>
        <label for="adjustment-kind">调整方式</label>
        <select id="adjustment-kind" v-model="adjustmentKind" :disabled="saving || loading" required>
          <option value="return">退回入库</option>
          <option value="void">领用错录整笔冲销</option>
        </select>
        <p v-if="adjustmentKind === 'return'" class="helper">
          实物已收回并验收合格后登记。本凭据可退 {{ remainingForAdjustment }} {{ lines.get(originalIssue?.line_id ?? '')?.unit }}。
        </p>
        <p v-else class="helper">适用于整笔领用登记错误且没有实际交付的情况。</p>
        <label for="adjustment-ref">调整凭据编号</label>
        <input id="adjustment-ref" v-model.trim="adjustmentRef" maxlength="120" :disabled="saving || loading" required>
        <label for="adjustment-quantity">调整数量</label>
        <input v-if="adjustmentKind === 'void'" id="adjustment-quantity" :value="quantityToAdjust" type="number" readonly>
        <input v-else id="adjustment-quantity" v-model.number="adjustmentQuantity" type="number"
          min="1" max="1000000" step="1" :disabled="saving || loading" required>
        <label for="adjustment-reason">调整原因</label>
        <input id="adjustment-reason" v-model.trim="adjustmentReason" maxlength="120" :disabled="saving || loading" required>
        <p v-if="adjustmentMessage" class="helper" role="status">{{ adjustmentMessage }}</p>
        <div class="actions">
          <button type="submit" class="primary" :disabled="saving || loading || !canAdjust">登记调整</button>
        </div>
      </form>
      <h3>退回与冲销记录</h3>
      <p v-if="!adjustmentHistory.length" class="panel inset-text">暂无退回或冲销记录。</p>
      <div v-else class="panel table-scroll" tabindex="0" aria-label="退回与冲销记录">
        <table>
          <thead><tr>
            <th scope="col">调整方式</th><th scope="col">调整凭据</th><th scope="col">原领用凭据</th>
            <th scope="col">物料</th><th scope="col">调整数量</th><th scope="col">调整原因</th>
            <th scope="col">登记时间（北京时间）</th>
          </tr></thead>
          <tbody>
            <tr v-for="entry in adjustmentHistory" :key="entry.adjustment_ref">
              <td>{{ adjustmentLabels[entry.kind] }}</td><th scope="row">{{ entry.adjustment_ref }}</th>
              <td>{{ entry.issue_ref }}</td><td>{{ lines.get(entry.line_id)?.name ?? entry.line_id }}</td>
              <td>{{ entry.quantity }} {{ lines.get(entry.line_id)?.unit }}</td>
              <td>{{ entry.reason }}</td><td>{{ time(entry.recorded_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>
