<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError, request } from './api'
import { time, type Requisition, type Role } from './domain'

type PlanStatus = 'awaiting_receipt' | 'partial' | 'received'
interface Fulfillment {
  plan: { submission_id: number; vendor: string; status: PlanStatus } | null
  lines: {
    line_id: string; name: string; unit: string; ordered_quantity: number
    received_quantity: number; remaining_quantity: number; promised_arrival_at: string | null
  }[]
  receipts: { receipt_ref: string; line_id: string; quantity: number; recorded_at: string }[]
}

const props = defineProps<{ role: Role; requisition: Requisition }>()
const emit = defineEmits<{ recorded: [] }>()
const state = ref<Fulfillment>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const lineId = ref('')
const receiptRef = ref('')
const quantity = ref<number | ''>('')
const statusLabels: Record<PlanStatus, string> = {
  awaiting_receipt: '待收货', partial: '部分收货', received: '已收齐',
}
const lineById = computed(() => new Map(state.value?.lines.map(line => [line.line_id, line])))
const awaitingLines = computed(() => state.value?.lines.filter(line => line.remaining_quantity > 0) ?? [])
const path = () => `/requisitions/${props.requisition.id}/fulfillment`
let revision = 0

function selectLine() {
  if (awaitingLines.value.some(line => line.line_id === lineId.value)) return
  lineId.value = awaitingLines.value[0]?.line_id ?? ''
}

async function load() {
  const attempt = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await request<Fulfillment>(props.role, path())
    if (attempt !== revision) return
    state.value = result
    selectLine()
  } catch (cause) {
    if (attempt !== revision) return
    error.value = cause instanceof Error ? cause.message : '无法读取收货台账。'
    state.value = undefined
  } finally {
    if (attempt === revision) loading.value = false
  }
}

watch(() => [props.role, props.requisition] as const, ([role, requisition], previous) => {
  notice.value = ''
  if (!previous || role !== previous[0] || requisition.id !== previous[1].id) {
    state.value = undefined
    lineId.value = ''
    receiptRef.value = ''
    quantity.value = ''
  }
  void load()
}, { immediate: true })

async function recordReceipt() {
  const plan = state.value?.plan
  if (!plan || props.role !== 'buyer' || saving.value || loading.value ||
      !lineId.value || !receiptRef.value || typeof quantity.value !== 'number' ||
      !Number.isInteger(quantity.value) || quantity.value < 1) return
  const attempt = revision
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await request<Fulfillment>(props.role, `${path()}/receipts`, {
      submission_id: plan.submission_id, line_id: lineId.value,
      receipt_ref: receiptRef.value, quantity: quantity.value,
    })
    emit('recorded')
    if (attempt !== revision) {
      await load()
      return
    }
    state.value = result
    receiptRef.value = ''
    quantity.value = ''
    selectLine()
    notice.value = '收货已登记。'
  } catch (cause) {
    if (attempt !== revision) return
    if (cause instanceof ApiError && cause.status === 409) {
      const refresh = load()
      const refreshRevision = revision
      await refresh
      if (refreshRevision !== revision) return
    }
    error.value = cause instanceof Error ? cause.message : '登记未完成，可使用同一凭据编号与数量重试。'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section id="fulfillment" aria-labelledby="fulfillment-title">
    <div class="section-heading">
      <h2 id="fulfillment-title">采购收货</h2>
      <span v-if="state?.plan" class="status" :class="state.plan.status === 'received' ? 'approved' : 'pending'">
        {{ statusLabels[state.plan.status] }}
      </span>
    </div>

    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="loading && !state" class="helper" role="status">正在读取收货台账…</p>
    <p v-else-if="state && !state.plan" class="panel inset-text">方案获批后即可登记收货。</p>
    <template v-if="state?.plan">
      <div class="panel">
        <p class="inset-text">商家 {{ state.plan.vendor }} · 获批提交 #{{ state.plan.submission_id }}</p>
        <div class="table-scroll" tabindex="0" aria-label="采购收货进度">
          <table>
            <thead><tr>
              <th scope="col">物料</th><th scope="col">承诺到货（北京时间）</th>
              <th scope="col">获批采购</th><th scope="col">累计实收</th><th scope="col">未收</th>
            </tr></thead>
            <tbody>
              <tr v-for="line in state.lines" :key="line.line_id">
                <th scope="row">{{ line.name }}</th><td>{{ time(line.promised_arrival_at) }}</td>
                <td>{{ line.ordered_quantity }} {{ line.unit }}</td>
                <td>{{ line.received_quantity }} {{ line.unit }}</td>
                <td>{{ line.remaining_quantity }} {{ line.unit }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <form v-if="role === 'buyer' && awaitingLines.length" class="editor" @submit.prevent="recordReceipt">
          <p class="helper">登记本批验收合格数量。每条物料使用独立的收货凭据编号。</p>
          <label for="receipt-line">物料</label>
          <select id="receipt-line" v-model="lineId" required :disabled="saving || loading">
            <option v-for="line in awaitingLines" :key="line.line_id" :value="line.line_id">{{ line.name }}</option>
          </select>
          <label for="receipt-ref">收货凭据编号</label>
          <input id="receipt-ref" v-model.trim="receiptRef" maxlength="120" required :disabled="saving || loading">
          <label for="receipt-quantity">合格数量</label>
          <input id="receipt-quantity" v-model.number="quantity" type="number" min="1" step="1" required
            :disabled="saving || loading">
          <div class="actions">
            <button class="primary" type="submit" :disabled="saving || loading || !receiptRef || !quantity">
              {{ saving ? '正在登记…' : '登记收货' }}
            </button>
          </div>
        </form>
      </div>

      <h3>收货记录</h3>
      <p v-if="!state.receipts.length" class="panel inset-text">暂无收货记录。</p>
      <div v-else class="panel table-scroll" tabindex="0" aria-label="收货记录">
        <table>
          <thead><tr>
            <th scope="col">收货凭据编号</th><th scope="col">物料</th>
            <th scope="col">合格数量</th><th scope="col">登记时间（北京时间）</th>
          </tr></thead>
          <tbody>
            <tr v-for="receipt in state.receipts" :key="receipt.receipt_ref">
              <th scope="row">{{ receipt.receipt_ref }}</th>
              <td>{{ lineById.get(receipt.line_id)?.name ?? receipt.line_id }}</td>
              <td>{{ receipt.quantity }} {{ lineById.get(receipt.line_id)?.unit }}</td>
              <td>{{ time(receipt.recorded_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>
