<script setup lang="ts">
import { budgetBalance, fields, money, reasons, time, type Evaluation, type RequirementLine } from './domain'

const props = defineProps<{ evaluation: Evaluation; lines: RequirementLine[] }>()

function fieldValue(line: RequirementLine, key: (typeof fields)[number]['key']) {
  const values = props.evaluation.lines[line.id]
  if (key === 'unit_price') return money(values.unit_price)
  if (key === 'arrival_at') return time(values.arrival_at)
  return values[key] ?? '待确认'
}

function evidence(id: number) {
  return props.evaluation.messages.find(message => message.id === id)?.text
}
</script>

<template>
  <div class="table-scroll" tabindex="0" aria-label="核验明细">
    <table>
      <thead><tr>
        <th scope="col">物料</th><th scope="col">原始需求</th><th scope="col">采购量</th>
        <th v-for="field in fields" :key="field.key" scope="col">{{ field.label }}</th>
        <th scope="col">小计</th><th scope="col">逐项核验</th>
      </tr></thead>
      <tbody>
        <tr v-for="line in lines" :key="line.id">
          <th scope="row">{{ line.name }}</th>
          <td>{{ line.quantity }} {{ line.unit }}</td>
          <td v-if="evaluation.lines[line.id].purchase_quantity !== null">
            {{ evaluation.lines[line.id].purchase_quantity }} {{ line.unit }}
            <small v-if="evaluation.lines[line.id].purchase_quantity! > line.quantity" class="additional">
              加购 {{ evaluation.lines[line.id].purchase_quantity! - line.quantity }} {{ line.unit }}
            </small>
          </td>
          <td v-else>待确认</td>
          <td v-for="field in fields" :key="field.key">
            {{ fieldValue(line, field.key) }}
            <small v-if="field.key === 'arrival_at'" class="deadline">限 {{ time(line.deadline) }}</small>
            <details v-if="evaluation.lines[line.id].sources[field.key]" class="evidence">
              <summary>原文 #{{ evaluation.lines[line.id].sources[field.key] }}</summary>
              <p>{{ evidence(evaluation.lines[line.id].sources[field.key]!) }}</p>
            </details>
          </td>
          <td>{{ money(evaluation.lines[line.id].amount) }}</td>
          <td>
            <span v-if="!evaluation.lines[line.id].reasons.length">通过</span>
            <small v-for="reason in evaluation.lines[line.id].reasons" :key="reason" class="line-reason">
              {{ reasons[reason] || reason }}
            </small>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <dl class="cost-strip">
    <div><dt>货款</dt><dd>{{ money(evaluation.subtotal) }}</dd></div>
    <div><dt>运费</dt><dd>{{ money(evaluation.freight) }}</dd>
      <details v-if="evaluation.freight_source" class="evidence">
        <summary>原文 #{{ evaluation.freight_source }}</summary>
        <p>{{ evidence(evaluation.freight_source) }}</p>
      </details>
    </div>
    <div><dt>整单金额</dt><dd>{{ money(evaluation.total) }}</dd></div>
    <div><dt>预算差额</dt><dd>{{ budgetBalance(evaluation.budget_difference) }}</dd></div>
  </dl>
</template>
