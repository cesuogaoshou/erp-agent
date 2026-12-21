<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { fields, localInputTime, money, time, type Field, type PrefillChange, type Quote, type RequirementLine } from './domain'

const props = defineProps<{ quote: Quote; lines: RequirementLine[]; busy: boolean;
  prefill?: { evidence: Record<string, string>; method: 'rule' | 'model';
    baseline_version_id: number | null; changes: PrefillChange[] } }>()
const emit = defineEmits<{ save: [payload: unknown]; cancel: [] }>()

const confirmed = ref(false)
const acceptExtra = ref(false)
const validationError = ref('')
const freight = ref(props.quote.freight === null ? '' : String(props.quote.freight / 100))
const freightSource = ref(props.quote.freight_source)
const reviewLabels = { added: '新增', changed: '修订', unchanged: '一致', needs_confirmation: '待确认' }

function reviewField(path: string) {
  if (path === 'freight') return '运费'
  const [id, key] = path.split('.')
  return [props.lines.find(line => line.id === id)?.name, fields.find(field => field.key === key)?.label]
    .filter(Boolean).join(' · ')
}

function reviewValue(path: string, value: PrefillChange['previous']) {
  if (value === null) return '未知'
  if ((path === 'freight' || path.endsWith('.unit_price')) && typeof value === 'number') return money(value)
  if (path.endsWith('.arrival_at') && typeof value === 'string') return time(value)
  return String(value)
}

const inputs = reactive(Object.fromEntries(props.lines.map(line => {
  const current = props.quote.lines[line.id]
  const values: Record<Field, string> = {
    unit_price: current.unit_price === null ? '' : String(current.unit_price / 100),
    available_quantity: current.available_quantity === null ? '' : String(current.available_quantity),
    package_multiple: current.package_multiple === null ? '' : String(current.package_multiple),
    arrival_at: localInputTime(current.arrival_at),
  }
  return [line.id, { values, sources: { ...current.sources } }]
})))

const extraItems = computed(() => props.lines.flatMap(line => {
  const multiple = Number(inputs[line.id].values.package_multiple)
  const extra = multiple > 0 ? Math.ceil(line.quantity / multiple) * multiple - line.quantity : 0
  return extra > 0 ? [`${line.name}加购 ${extra} ${line.unit}`] : []
}))

function numberValue(value: string, isMoney = false) {
  if (value === '') return null
  return isMoney ? Math.round(Number(value) * 100) : Number(value)
}

function arrivalValue(value: string) {
  if (!value) return null
  return `${value.length === 16 ? `${value}:00` : value}+08:00`
}

function updateField(id: string, key: Field, event: Event) {
  const value = (event.target as HTMLInputElement).value
  inputs[id].values[key] = value
  delete inputs[id].sources[key]
}

function updateFreight(event: Event) {
  freight.value = (event.target as HTMLInputElement).value
  freightSource.value = null
}

function save() {
  validationError.value = ''
  const lines = Object.fromEntries(props.lines.map(line => {
    const { values, sources } = inputs[line.id]
    const originalArrival = props.quote.lines[line.id].arrival_at
    const sourced = Object.fromEntries(fields.flatMap(({ key }) =>
      values[key] !== '' && sources[key] ? [[key, sources[key]]] : [],
    ))
    if (confirmed.value && fields.some(({ key }) => values[key] !== '' && !sourced[key])) {
      validationError.value = `请为「${line.name}」已填写的字段选择原文依据。`
    }
    return [line.id, {
      unit_price: numberValue(values.unit_price, true),
      available_quantity: numberValue(values.available_quantity),
      package_multiple: numberValue(values.package_multiple),
      arrival_at: values.arrival_at === localInputTime(originalArrival)
        ? originalArrival
        : arrivalValue(values.arrival_at),
      sources: sourced,
    }]
  }))
  if (confirmed.value && freight.value !== '' && !freightSource.value) {
    validationError.value = '请为运费选择原文依据。'
  }
  if (validationError.value) return
  emit('save', {
    lines, freight: numberValue(freight.value, true),
    freight_source: freight.value === '' ? null : freightSource.value,
    confirmed: confirmed.value, accept_extra: extraItems.value.length > 0 && acceptExtra.value,
  })
}
</script>

<template>
  <form class="editor" @submit.prevent="save">
    <p v-if="prefill" class="helper">{{ prefill.method === 'model' ? '模型' : '规则' }}预填建议，请核对字段和对应原文后再保存。</p>
    <div v-if="prefill" class="table-scroll" tabindex="0" aria-label="预填字段变更">
      <table>
        <caption>{{ prefill.baseline_version_id === null ? '首次报价核对' : `与已核对报价 #${prefill.baseline_version_id} 比较` }}</caption>
        <thead><tr><th scope="col">字段</th><th scope="col">原值</th><th scope="col">建议值</th><th scope="col">核对状态</th><th scope="col">待核对原文</th></tr></thead>
        <tbody>
          <tr v-for="change in prefill.changes" :key="change.field">
            <th scope="row">{{ reviewField(change.field) }}</th>
            <td>{{ reviewValue(change.field, change.previous) }}</td>
            <td>{{ reviewValue(change.field, change.suggested) }}</td>
            <td>{{ reviewLabels[change.status] }}</td>
            <td><small v-if="change.rule_fallback">规则补齐 · </small><small v-if="change.message_id !== null">#{{ change.message_id }} · </small>{{ change.excerpt ?? '暂无原文依据' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="prefill?.evidence.freight && freightSource === quote.freight_source && freightSource" class="helper">
      运费依据：{{ prefill.evidence.freight }}
    </p>
    <p class="helper">未知条件可留空。按件出售时填包装倍数 1，包邮填运费 0。到货时间使用北京时间。修改字段后请重新选择原文依据。</p>
    <fieldset v-for="line in lines" :key="line.id" :disabled="busy" class="line-fields">
      <legend>{{ line.name }} <small>需求 {{ line.quantity }} {{ line.unit }}</small></legend>
      <div class="field-pairs">
        <div v-for="field in fields" :key="field.key" class="field-pair">
          <label :for="`input-${line.id}-${field.key}`">
            {{ field.label }}{{ field.key === 'unit_price' ? '（元）' : '' }}
          </label>
          <input
            :id="`input-${line.id}-${field.key}`"
            :value="inputs[line.id].values[field.key]"
            :type="field.key === 'arrival_at' ? 'datetime-local' : 'number'"
            :min="field.key === 'arrival_at' ? undefined : field.key === 'package_multiple' ? 1 : 0"
            :max="field.key === 'arrival_at' ? undefined : field.key === 'unit_price' ? 10000000000 : 1000000"
            :step="field.key === 'unit_price' ? '0.01' : '1'"
            :aria-label="`${line.name}${field.label}`"
            @input="updateField(line.id, field.key, $event)"
          >
          <select v-model="inputs[line.id].sources[field.key]" :aria-label="`${line.name}${field.label}原文依据`">
            <option :value="undefined">选择原文依据</option>
            <option v-for="message in quote.messages" :key="message.id" :value="message.id">
              #{{ message.id }} · {{ message.text.slice(0, 32) }}
            </option>
          </select>
          <small v-if="prefill?.evidence[`${line.id}.${field.key}`] &&
            inputs[line.id].sources[field.key] === quote.lines[line.id].sources[field.key] &&
            inputs[line.id].sources[field.key]">
            {{ prefill.evidence[`${line.id}.${field.key}`] }}
          </small>
        </div>
      </div>
    </fieldset>
    <div class="field-pairs">
      <div class="field-pair">
        <label for="input-freight">运费（元）</label>
        <input id="input-freight" :value="freight" type="number" min="0" max="10000000000" step="0.01" :disabled="busy"
          @input="updateFreight">
        <select v-model="freightSource" aria-label="运费原文依据" :disabled="busy">
          <option :value="null">选择原文依据</option>
          <option v-for="message in quote.messages" :key="message.id" :value="message.id">
            #{{ message.id }} · {{ message.text.slice(0, 32) }}
          </option>
        </select>
      </div>
    </div>
    <label v-if="extraItems.length" class="check-row">
      <input v-model="acceptExtra" type="checkbox" :disabled="busy">
      接受加购（{{ extraItems.join('、') }}）
    </label>
    <label class="check-row">
      <input v-model="confirmed" type="checkbox" :disabled="busy">
      已根据原文人工核对整份报价
    </label>
    <p v-if="validationError" class="error" role="alert">{{ validationError }}</p>
    <div class="actions">
      <button type="submit" class="primary" :disabled="busy">{{ confirmed ? '确认并核验' : '保存待确认版本' }}</button>
      <button type="button" :disabled="busy" @click="emit('cancel')">取消</button>
    </div>
  </form>
</template>
