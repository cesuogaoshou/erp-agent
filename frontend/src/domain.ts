export type Role = 'buyer' | 'approver' | 'warehouse'
export type EvaluationStatus = 'feasible' | 'infeasible' | 'needs_confirmation'
export type DraftStatus = 'draft' | 'pending' | 'needs_recheck' | 'abandoned' | 'approved' | 'rejected'
export type Decision = 'approved' | 'rejected'
export type Field = 'unit_price' | 'available_quantity' | 'package_multiple' | 'arrival_at'

export interface PrefillChange {
  field: string
  previous: number | string | null
  suggested: number | string | null
  status: 'added' | 'changed' | 'unchanged' | 'needs_confirmation'
  excerpt: string | null
  message_id: number | null
  rule_fallback: boolean
}

export interface RequirementLine {
  id: string
  name: string
  quantity: number
  unit: string
  deadline: string
}

export interface Requisition {
  id: string
  budget: number
  status: 'open' | 'closed'
  lines: RequirementLine[]
}

export interface Message {
  id: number
  text: string
}

export interface QuoteLine {
  unit_price: number | null
  available_quantity: number | null
  package_multiple: number | null
  arrival_at: string | null
  sources: Partial<Record<Field, number>>
  requested_quantity: number
  purchase_quantity: number | null
  amount: number | null
  reasons: string[]
}

export interface Evaluation {
  status: EvaluationStatus
  confirmed: boolean
  reasons: string[]
  lines: Record<string, QuoteLine>
  subtotal: number | null
  freight: number | null
  freight_source: number | null
  total: number | null
  budget_difference: number | null
  messages: Message[]
}

export interface Quote extends Evaluation {
  id: number
  vendor: string
  version_id: number | null
  latest_confirmed_version_id: number | null
  confirmed_evaluation: Omit<Evaluation, 'messages'> | null
}

export interface Snapshot extends Evaluation {
  vendor: string
  budget: number
  requisition_lines: RequirementLine[]
  extra_quantity_accepted: boolean
}

export interface DraftSummary {
  id: number
  quote_id: number
  vendor: string
  status: DraftStatus
  quote_version_id: number
  submission_id: number | null
}

export interface Submission {
  id: number
  quote_version_id: number
  buyer: string
  submitted_at: string
  snapshot: Snapshot
  decision: {
    actor: string
    decision: Decision
    reason: string | null
    decided_at: string
  } | null
}

export interface Draft extends Omit<DraftSummary, 'vendor'> {
  submissions: Submission[]
}

export const fields: { key: Field; label: string }[] = [
  { key: 'unit_price', label: '单价' },
  { key: 'available_quantity', label: '可供量' },
  { key: 'package_multiple', label: '包装倍数' },
  { key: 'arrival_at', label: '承诺到货时间' },
]

export const statuses = {
  feasible: '可行',
  infeasible: '不可行',
  needs_confirmation: '待确认',
  draft: '草稿',
  pending: '待审批',
  needs_recheck: '需重新核验',
  abandoned: '已放弃',
  approved: '已批准',
  rejected: '已驳回',
}

export const reasons: Record<string, string> = {
  quote_not_confirmed: '整份报价尚未人工核对',
  missing_freight: '运费待确认',
  missing_unit_price: '单价待确认',
  missing_available_quantity: '可供量待确认',
  missing_package_multiple: '包装限制待确认',
  missing_arrival_at: '到货时间待确认',
  extra_quantity_not_confirmed: '加购数量待确认',
  insufficient_quantity: '可供量不足',
  late_arrival: '超过到货期限',
  over_budget: '超出预算',
}

export const roleNames: Record<string, string> = {
  'campus-buyer': '采购员',
  'campus-approver': '负责人',
  'campus-warehouse': '库房人员',
}

const yuan = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' })
const shanghaiTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

export function money(value: number | null) {
  return value === null ? '待确认' : yuan.format(value / 100)
}

export function time(value: string | null) {
  return value === null ? '待确认' : shanghaiTime.format(new Date(value))
}

export function localInputTime(iso: string | null) {
  if (!iso) return ''
  const shanghai = new Date(Date.parse(iso) + 8 * 60 * 60 * 1000).toISOString()
  return shanghai.slice(0, 19)
}

export function budgetBalance(value: number | null) {
  if (value === null) return '待确认'
  return value < 0 ? `超出 ${money(-value)}` : `剩余 ${money(value)}`
}

export function selectableVersion(quote: Quote | undefined) {
  return quote?.confirmed_evaluation?.status === 'feasible' ? quote.latest_confirmed_version_id : null
}

export function confirmedEvaluation(quote: Quote): Evaluation | null {
  return quote.confirmed_evaluation
    ? { ...quote.confirmed_evaluation, messages: quote.messages }
    : null
}
