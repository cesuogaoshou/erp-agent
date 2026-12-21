<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError, request } from './api'
import type { Requisition, Role } from './domain'

type Kind = 'shortage' | 'damage'
interface Receipt { receipt_ref: string; line_id: string; quantity: number }
interface ExceptionRecord {
  exception_ref: string; line_id: string; kind: Kind; quantity: number; note: string
  remaining_quantity: number; replacements: { receipt_ref: string; quantity: number }[]; eligible_receipt_refs: string[]
}
interface ExceptionState {
  submission_id: number | null
  lines: { line_id: string; name: string; unit: string; remaining_quantity: number }[]
  exceptions: ExceptionRecord[]
  available_receipts: Receipt[]
}

const props = defineProps<{ role: Role; requisition: Requisition; receiptRevision: number }>()
const state = ref<ExceptionState>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const exceptionRef = ref('')
const exceptionLine = ref('')
const kind = ref<Kind>('shortage')
const quantity = ref<number | ''>('')
const note = ref('')
const replacementException = ref('')
const replacementReceipt = ref('')
const kindLabels: Record<Kind, string> = { shortage: '少发', damage: '破损' }
const path = () => `/requisitions/${props.requisition.id}/supplier-exceptions`
const lines = computed(() => new Map(state.value?.lines.map(line => [line.line_id, line])))
const receivedWithOpenExceptions = computed(() => state.value?.lines.filter(line =>
  line.remaining_quantity === 0 && state.value?.exceptions.some(item =>
    item.line_id === line.line_id && item.remaining_quantity > 0
  )
) ?? [])
const selectedCase = computed(() => state.value?.exceptions.find(item => item.exception_ref === replacementException.value))
const matchingReceipts = computed(() => {
  const record = selectedCase.value
  if (!record) return []
  const eligible = new Set(record.eligible_receipt_refs)
  return state.value?.available_receipts.filter(receipt => eligible.has(receipt.receipt_ref)) ?? []
})
const canLink = computed(() => matchingReceipts.value.some(receipt => receipt.receipt_ref === replacementReceipt.value))
const canOpen = computed(() => Boolean(exceptionRef.value && exceptionLine.value && note.value &&
  typeof quantity.value === 'number' && Number.isInteger(quantity.value) && quantity.value > 0))
let revision = 0

function applyState(value: ExceptionState) {
  state.value = value
  if (!lines.value.has(exceptionLine.value)) {
    exceptionLine.value = value.lines.find(line => line.remaining_quantity > 0)?.line_id ?? value.lines[0]?.line_id ?? ''
  }
}

async function load() {
  const attempt = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await request<ExceptionState>(props.role, path())
    if (attempt === revision) applyState(result)
  } catch (cause) {
    if (attempt !== revision) return
    state.value = undefined
    error.value = cause instanceof Error ? cause.message : '无法读取供应商异常。'
  } finally {
    if (attempt === revision) loading.value = false
  }
}

watch(() => [props.role, props.requisition, props.receiptRevision] as const, ([role, req], previous) => {
  notice.value = ''
  if (!previous || role !== previous[0] || req.id !== previous[1].id) {
    state.value = undefined
    exceptionRef.value = ''
    exceptionLine.value = ''
    kind.value = 'shortage'
    quantity.value = ''
    note.value = ''
    replacementException.value = ''
    replacementReceipt.value = ''
  }
  void load()
}, { immediate: true })

async function write(suffix: '' | '/replacements', payload: object) {
  const submissionId = state.value?.submission_id
  if (submissionId == null || props.role !== 'buyer' || loading.value || saving.value) return
  const attempt = revision
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await request<ExceptionState>(props.role, path() + suffix, { ...payload, submission_id: submissionId })
    if (attempt !== revision) {
      await load()
      return
    }
    applyState(result)
    if (suffix) {
      replacementReceipt.value = ''
      notice.value = '已关联补发收货。'
    } else {
      exceptionRef.value = ''
      quantity.value = ''
      note.value = ''
      notice.value = '已登记供应商异常。'
    }
  } catch (cause) {
    if (attempt !== revision) return
    if (cause instanceof ApiError && cause.status === 409) {
      const refresh = load()
      const refreshRevision = revision
      await refresh
      if (refreshRevision !== revision) return
    }
    error.value = cause instanceof Error ? cause.message : '操作未完成，请核对凭据后重试。'
  } finally {
    saving.value = false
  }
}

function openException() {
  if (!canOpen.value) return
  void write('', {
    exception_ref: exceptionRef.value, line_id: exceptionLine.value,
    kind: kind.value, quantity: quantity.value, note: note.value,
  })
}

function linkReceipt() {
  if (!canLink.value) return
  void write('/replacements', {
    exception_ref: replacementException.value, receipt_ref: replacementReceipt.value,
  })
}
</script>

<template>
  <section id="supplier-exceptions" aria-labelledby="supplier-exceptions-title">
    <div class="section-heading">
      <h2 id="supplier-exceptions-title">供应商异常与补发</h2>
      <button type="button" :disabled="loading || saving" @click="load">刷新异常台账</button>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="loading && !state" class="helper" role="status">正在读取供应商异常…</p>
    <p v-else-if="state && state.submission_id === null" class="panel inset-text">方案获批后可登记供应商异常。</p>
    <template v-if="state && state.submission_id !== null">
      <form v-if="role === 'buyer'" class="panel editor" @submit.prevent="openException">
        <p class="helper">核实少发或破损后，再登记本次异常数量。尚在正常交付中的数量无需登记。</p>
        <fieldset class="line-fields" :disabled="loading || saving">
          <legend>异常凭据</legend>
          <label for="supplier-exception-ref">异常凭据编号</label>
          <input id="supplier-exception-ref" v-model.trim="exceptionRef" maxlength="120" required>
          <label for="supplier-exception-line">异常物料</label>
          <select id="supplier-exception-line" v-model="exceptionLine" required>
            <option v-for="line in state.lines" :key="line.line_id" :value="line.line_id">
              {{ line.name }}（未收 {{ line.remaining_quantity }} {{ line.unit }}）
            </option>
          </select>
          <label for="supplier-exception-kind">异常类型</label>
          <select id="supplier-exception-kind" v-model="kind">
            <option value="shortage">少发</option><option value="damage">破损</option>
          </select>
          <label for="supplier-exception-quantity">异常数量</label>
          <input id="supplier-exception-quantity" v-model.number="quantity" type="number" min="1" max="1000000" step="1" required>
          <label for="supplier-exception-note">核实依据</label>
          <textarea id="supplier-exception-note" v-model.trim="note" rows="2" maxlength="120" required></textarea>
        </fieldset>
        <div class="actions">
          <button type="submit" class="primary" :disabled="loading || saving || !canOpen">登记异常</button>
        </div>
      </form>

      <p v-if="!state.exceptions.length" class="panel inset-text">暂无供应商异常。</p>
      <p v-for="line in receivedWithOpenExceptions" :key="line.line_id" class="helper">
        {{ line.name }}已收齐，仍有异常待补发核对。请按实际补发凭据确认归属。
      </p>
      <div v-if="state.exceptions.length" class="panel table-scroll" tabindex="0" aria-label="供应商异常记录">
        <table>
          <thead><tr>
            <th scope="col">异常凭据</th><th scope="col">物料</th><th scope="col">类型</th>
            <th scope="col">异常数量</th><th scope="col">未补齐</th><th scope="col">核实依据</th><th scope="col">补发收货</th>
          </tr></thead>
          <tbody>
            <tr v-for="item in state.exceptions" :key="item.exception_ref">
              <th scope="row">{{ item.exception_ref }}</th><td>{{ lines.get(item.line_id)?.name ?? item.line_id }}</td>
              <td>{{ kindLabels[item.kind] }}</td><td>{{ item.quantity }} {{ lines.get(item.line_id)?.unit }}</td>
              <td>{{ item.remaining_quantity }} {{ lines.get(item.line_id)?.unit }}</td><td>{{ item.note }}</td>
              <td>
                <ul v-if="item.replacements.length">
                  <li v-for="receipt in item.replacements" :key="receipt.receipt_ref">
                    {{ receipt.receipt_ref }}（{{ receipt.quantity }} {{ lines.get(item.line_id)?.unit }}）
                  </li>
                </ul>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <form v-if="role === 'buyer' && state.exceptions.length" class="panel editor" @submit.prevent="linkReceipt">
        <p class="helper">补发到货后，先在采购收货记录合格数量，再把该收货凭据关联到对应异常。</p>
        <label for="supplier-replacement-exception">补发对应异常</label>
        <select id="supplier-replacement-exception" v-model="replacementException" required
          :disabled="loading || saving" @change="replacementReceipt = ''">
          <option value="">选择异常</option>
          <option v-for="item in state.exceptions" :key="item.exception_ref" :value="item.exception_ref">
            {{ item.exception_ref }} · {{ lines.get(item.line_id)?.name }} · 未补齐 {{ item.remaining_quantity }} {{ lines.get(item.line_id)?.unit }}
          </option>
        </select>
        <label for="supplier-replacement-receipt">补发收货凭据</label>
        <select id="supplier-replacement-receipt" v-model="replacementReceipt" required :disabled="loading || saving">
          <option value="">选择收货凭据</option>
          <option v-for="receipt in matchingReceipts" :key="receipt.receipt_ref" :value="receipt.receipt_ref">
            {{ receipt.receipt_ref }}（{{ receipt.quantity }} {{ lines.get(receipt.line_id)?.unit }}）
          </option>
        </select>
        <p v-if="replacementException && !matchingReceipts.length" class="helper">当前没有可关联的同物料收货凭据。</p>
        <div class="actions">
          <button type="submit" :disabled="loading || saving || !canLink">关联补发收货</button>
        </div>
      </form>
    </template>
  </section>
</template>
