<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { accountToken, ApiError, request, setAccountToken, setDemoMode, type Actor } from './api'
import EvaluationTable from './EvaluationTable.vue'
import DeliveryImpact from './DeliveryImpact.vue'
import QuoteEditor from './QuoteEditor.vue'
import ReceivingPanel from './ReceivingPanel.vue'
import SupplierExceptions from './SupplierExceptions.vue'
import WarehousePanel from './WarehousePanel.vue'
import {
  budgetBalance, confirmedEvaluation, money, reasons, roleNames, selectableVersion, statuses, time,
  type Decision, type Draft, type DraftSummary, type PrefillChange, type Quote, type Requisition, type Role, type Submission,
} from './domain'

type Activity = { id: string; title: string }
const demoMode = ref<boolean>()
const actor = ref<Actor>()
const activities = ref<Activity[]>([])
const selectedActivity = ref('')
const activity = computed(() => activities.value.find(item => item.id === selectedActivity.value))
const requisitionPath = computed(() => '/requisitions/' + encodeURIComponent(selectedActivity.value))
const username = ref('')
const password = ref('')
const authBusy = ref(false)
const authError = ref('')
let contextGeneration = 0
const savedRole = new URLSearchParams(location.search).get('role') ?? sessionStorage.getItem('procurement-role')
const role = ref<Role>(savedRole === 'approver' || savedRole === 'warehouse' ? savedRole : 'buyer')
const receiptRevision = ref(0)
const requisition = ref<Requisition>()
const quotes = ref<Quote[]>([])
const drafts = ref<DraftSummary[]>([])
const draft = ref<Draft>()
const busy = ref(false)
const ready = ref(false)
const error = ref('')
const notice = ref('')
const newVendor = ref('')
const newMessage = ref('')
const addingQuote = ref(false)
const editingQuoteId = ref<number>()
type PrefillResult = {
  suggestion: Pick<Quote, 'lines' | 'freight' | 'freight_source'>
  evidence: Record<string, string>
  baseline_version_id: number | null
  changes: PrefillChange[]
}
type PrefillStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'stale'
type PrefillJob = {
  id: number
  status: PrefillStatus
  error: string | null
  result?: PrefillResult
}
type PrefillJobResponse = { job: PrefillJob | null }
const jobLabels: Record<PrefillStatus, string> = {
  queued: '模型预填排队中', running: '模型正在提取', succeeded: '模型建议已就绪',
  failed: '模型预填失败', stale: '报价已更新，原模型建议已失效',
}
const prefillJobs = ref<Record<number, PrefillJob | null>>({})
const jobReadErrors = ref<Record<number, boolean>>({})
let pollTimer: ReturnType<typeof setTimeout> | undefined
let pollGeneration = 0
const prefilled = ref<{ quote: Quote; evidence: Record<string, string>; method: 'rule' | 'model';
  baseline_version_id: number | null; changes: PrefillChange[]; jobId?: number }>()
const editorRevision = ref(0)
const addingMessageId = ref<number>()
const supplement = ref('')
const rejectionReason = ref('')
const rejecting = ref(false)

const canBuy = computed(() => ready.value && role.value === 'buyer' && requisition.value?.status === 'open')
const canApprove = computed(() => ready.value && role.value === 'approver' &&
  requisition.value?.status === 'open' && draft.value?.status === 'pending' && Boolean(currentSubmission.value))
const pendingDraft = computed(() => drafts.value.find(row => row.status === 'pending'))
const draftQuote = computed(() => quotes.value.find(quote => quote.id === draft.value?.quote_id))
const draftVendor = computed(() => drafts.value.find(row => row.id === draft.value?.id)?.vendor)
const draftVersion = computed(() => selectableVersion(draftQuote.value))
const draftEvaluation = computed(() => draftQuote.value ? confirmedEvaluation(draftQuote.value) : null)
const currentSubmission = computed(() => draft.value?.submissions.find(item => item.id === draft.value?.submission_id))
const history = computed(() => draft.value?.submissions.filter(item => item.id !== draft.value?.submission_id).reverse() ?? [])
const selectableCount = computed(() => quotes.value.filter(quote => selectableVersion(quote) !== null).length)

function clearDraft() {
  draft.value = undefined
  rejectionReason.value = ''
  rejecting.value = false
}

function clearWorkspace() {
  contextGeneration++
  stopJobPolling()
  ready.value = false
  requisition.value = undefined
  quotes.value = []
  drafts.value = []
  prefillJobs.value = {}
  jobReadErrors.value = {}
  prefilled.value = undefined
  editingQuoteId.value = undefined
  addingMessageId.value = undefined
  addingQuote.value = false
  newVendor.value = ''
  newMessage.value = ''
  supplement.value = ''
  receiptRevision.value = 0
  error.value = ''
  notice.value = ''
  clearDraft()
}

watch(accountToken, (token, previous) => {
  if (token || demoMode.value) return
  clearWorkspace()
  actor.value = undefined
  activities.value = []
  selectedActivity.value = ''
  if (previous) authError.value = '登录已失效，请重新登录。'
}, { flush: 'sync' })

async function openAccount(currentActor: Actor) {
  const token = accountToken.value
  const response = await request<{ activities: Activity[] }>(null, '/activities')
  if (token !== accountToken.value) return
  role.value = currentActor.role
  actor.value = currentActor
  activities.value = response.activities
  selectedActivity.value = response.activities[0]?.id ?? ''
  if (selectedActivity.value) await perform(() => refreshData())
}

async function initialize() {
  authBusy.value = true
  authError.value = ''
  try {
    const config = await request<{ demo_mode: boolean }>(null, '/auth/config')
    demoMode.value = config.demo_mode
    setDemoMode(config.demo_mode)
    if (config.demo_mode) {
      selectedActivity.value = 'REQ-001'
      await perform(() => refreshData())
    } else if (accountToken.value) {
      const me = await request<{ actor: Actor }>(null, '/auth/me')
      await openAccount(me.actor)
    }
  } catch (cause) {
    if (!(cause instanceof ApiError && cause.status === 401)) {
      authError.value = cause instanceof Error ? cause.message : '无法读取登录状态。'
    }
  } finally {
    authBusy.value = false
  }
}

async function login() {
  if (authBusy.value || busy.value) return
  authBusy.value = true
  authError.value = ''
  try {
    const result = await request<{ token: string; actor: Actor }>(null, '/auth/login', {
      username: username.value.trim(), password: password.value,
    })
    setAccountToken(result.token)
    await openAccount(result.actor)
  } catch (cause) {
    authError.value = cause instanceof Error ? cause.message : '登录失败。'
  } finally {
    password.value = ''
    authBusy.value = false
  }
}

async function logout() {
  if (busy.value || authBusy.value) return
  authBusy.value = true
  authError.value = ''
  try {
    await request(null, '/auth/logout', {})
    setAccountToken(null)
    authError.value = ''
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 401) authError.value = ''
    else error.value = cause instanceof Error ? cause.message : '退出失败。'
  } finally {
    authBusy.value = false
  }
}

function switchActivity(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  if (busy.value || selectedActivity.value === id || !activities.value.some(item => item.id === id)) return
  clearWorkspace()
  selectedActivity.value = id
  return perform(() => refreshData())
}

const jobsPath = (quoteId: number) => '/quotes/' + quoteId + '/prefill-jobs'

function isJobPending(job: PrefillJob | null | undefined) {
  return job?.status === 'queued' || job?.status === 'running'
}

function stopJobPolling() {
  clearTimeout(pollTimer)
  pollGeneration += 1
}

function pollJobs(quoteIds: number[]) {
  stopJobPolling()
  if (!canBuy.value || !quoteIds.length) return
  const generation = pollGeneration
  async function read(ids: number[]) {
    await Promise.all(ids.map(async id => {
      try {
        const { job } = await request<PrefillJobResponse>('buyer', jobsPath(id))
        if (generation !== pollGeneration) return
        prefillJobs.value[id] = job
        delete jobReadErrors.value[id]
        const openedJob = prefilled.value?.quote.id === id ? prefilled.value.jobId : undefined
        if (editingQuoteId.value === id && openedJob !== undefined &&
            (!job || (job.id === openedJob && job.status === 'stale'))) {
          editingQuoteId.value = undefined
          prefilled.value = undefined
          error.value = '报价已更新，原模型建议已失效。请核对最新报价。'
        }
      } catch {
        if (generation === pollGeneration) jobReadErrors.value[id] = true
      }
    }))
    if (generation !== pollGeneration) return
    const pending = ids.filter(id => isJobPending(prefillJobs.value[id]))
    if (pending.length) pollTimer = setTimeout(() => void read(pending), 1000)
  }
  void read(quoteIds)
}

async function refreshData(draftId?: number) {
  if (!selectedActivity.value) return
  const generation = contextGeneration
  const path = requisitionPath.value
  ready.value = false
  const [nextRequisition, nextQuotes, nextDrafts, detail] = await Promise.all([
    request<Requisition>(role.value, path),
    request<Quote[]>(role.value, `${path}/evaluations`),
    request<DraftSummary[]>(role.value, `${path}/drafts`),
    draftId === undefined ? undefined : request<Draft>(role.value, `/drafts/${draftId}`),
  ])
  if (generation !== contextGeneration) return
  requisition.value = nextRequisition
  quotes.value = nextQuotes
  drafts.value = nextDrafts
  draft.value = detail
  ready.value = true
  pollJobs(nextQuotes.map(quote => quote.id))
}

async function perform(work: () => Promise<void>) {
  if (busy.value) return
  const generation = contextGeneration
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await work()
  } catch (cause) {
    if (generation !== contextGeneration) return
    const message = cause instanceof Error ? cause.message : '操作未完成，请刷新后重试。'
    error.value = notice.value ? `${notice.value} 刷新失败，请检查服务后刷新页面。` : message
    if (cause instanceof ApiError && cause.status === 409) {
      const approvalChanged = cause.code === 'approval_conflict'
      clearDraft()
      if (approvalChanged) {
        error.value = '审批状态或版本已变化。请重新打开草稿，核对当前提交后再操作。'
      }
      try {
        await refreshData()
      } catch {
        error.value += ' 刷新失败，请检查服务后手动刷新。'
      }
    }
  } finally {
    busy.value = false
  }
}

function refresh() {
  clearDraft()
  return perform(async () => {
    await refreshData()
    notice.value = '已刷新请购、报价和草稿。'
  })
}

function switchRole(nextRole: Role) {
  if (busy.value || role.value === nextRole) return
  clearWorkspace()
  role.value = nextRole
  sessionStorage.setItem('procurement-role', nextRole)
  const url = new URL(location.href)
  url.searchParams.set('role', nextRole)
  window.history.replaceState(null, '', url)
  return perform(() => refreshData())
}

function createQuote() {
  if (!newVendor.value.trim() || !newMessage.value.trim()) return
  return perform(async () => {
    const result = await request<{ id: number }>(role.value, `${requisitionPath.value}/quotes`, {
      vendor: newVendor.value, message: newMessage.value,
    })
    addingQuote.value = false
    newVendor.value = ''
    newMessage.value = ''
    notice.value = '已保存原始报价，可录入并关联字段依据。'
    await refreshData(draft.value?.id)
    editQuote(result.id)
  })
}

function editQuote(quoteId: number) {
  prefilled.value = undefined
  addingMessageId.value = undefined
  editingQuoteId.value = quoteId
}

function showPrefill(quote: Quote, result: PrefillResult, method: 'rule' | 'model', jobId?: number) {
  editQuote(quote.id)
  const { suggestion, ...review } = result
  prefilled.value = { quote: { ...quote, ...suggestion }, ...review, method, jobId }
  editorRevision.value += 1
  notice.value = '已生成预填建议，请逐项核对原文。'
}

function rulePrefill(quote: Quote) {
  return perform(async () => {
    const result = await request<PrefillResult>(role.value, `/quotes/${quote.id}/prefill`, { method: 'rule' })
    showPrefill(quote, result, 'rule')
  })
}

function queueModelPrefill(quoteId: number) {
  return perform(async () => {
    const { job } = await request<PrefillJobResponse>(role.value, jobsPath(quoteId), {})
    prefillJobs.value[quoteId] = job
    pollJobs(quotes.value.map(quote => quote.id))
  })
}

function openModelResult(quoteId: number, jobId: number) {
  return perform(async () => {
    await refreshData(draft.value?.id)
    const quote = quotes.value.find(item => item.id === quoteId)
    if (!quote || !canBuy.value) return
    const { job } = await request<PrefillJobResponse>(role.value, `${jobsPath(quoteId)}/${jobId}`)
    if (job?.status !== 'succeeded' || !job.result) {
      prefillJobs.value[quoteId] = job
      error.value = '模型建议当前不可用，请核对最新报价或重新提交预填。'
      return
    }
    showPrefill(quote, job.result, 'model', job.id)
  })
}

function openMessage(quoteId: number) {
  editingQuoteId.value = undefined
  supplement.value = ''
  addingMessageId.value = quoteId
}

function saveMessage(quoteId: number) {
  if (!supplement.value.trim()) return
  return perform(async () => {
    await request(role.value, `/quotes/${quoteId}/messages`, { message: supplement.value })
    addingMessageId.value = undefined
    supplement.value = ''
    notice.value = '已保存补充原文，请核对报价条件。'
    await refreshData(draft.value?.id)
    editQuote(quoteId)
  })
}

function saveQuote(quoteId: number, payload: unknown) {
  return perform(async () => {
    const jobId = prefilled.value?.quote.id === quoteId ? prefilled.value.jobId : undefined
    try {
      await request(role.value, `/quotes/${quoteId}/versions`,
        jobId === undefined ? payload : { ...(payload as object), prefill_job_id: jobId })
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409 && jobId !== undefined) {
        editingQuoteId.value = undefined
        prefilled.value = undefined
      }
      throw cause
    }
    editingQuoteId.value = undefined
    notice.value = '已保存报价和核验结果。'
    await refreshData(draft.value?.id)
  })
}

function createDraft(quote: Quote) {
  const version = selectableVersion(quote)
  if (version === null) return
  return perform(async () => {
    const result = await request<{ id: number }>(role.value, `${requisitionPath.value}/drafts`, {
      quote_id: quote.id, quote_version_id: version,
    })
    clearDraft()
    notice.value = '草稿已创建，请核对后提交。'
    await refreshData(result.id)
    document.querySelector('#drafts')?.scrollIntoView()
  })
}

function openDraft(draftId: number) {
  return perform(async () => {
    clearDraft()
    draft.value = await request<Draft>(role.value, `/drafts/${draftId}`)
  })
}

function submitDraft(id: number, version: number) {
  return perform(async () => {
    const { submission_id } = await request<{ submission_id: number }>(role.value, `/drafts/${id}/submit`, {
      quote_version_id: version,
    })
    notice.value = `已提交审核（提交 #${submission_id}）。`
    await refreshData(id)
  })
}

function abandonDraft(id: number) {
  return perform(async () => {
    await request(role.value, `/drafts/${id}/abandon`, {})
    notice.value = '已放弃草稿，历史提交仍可查阅。'
    await refreshData(id)
  })
}

function decide(id: number, shown: Submission, decision: Decision) {
  const reason = rejectionReason.value.trim()
  if (decision === 'rejected' && !reason) return
  return perform(async () => {
    // The server compares this displayed snapshot to the currently pending submission.
    await request(role.value, `/drafts/${id}/decision`, {
      submission_id: shown.id, decision, ...(decision === 'rejected' ? { reason } : {}),
    })
    rejecting.value = false
    rejectionReason.value = ''
    notice.value = decision === 'approved' ? '方案已批准，请购单已结束。' : '方案已驳回，原因已记录。'
    await refreshData(id)
  })
}

onMounted(initialize)
onBeforeUnmount(stopJobPolling)
</script>

<template>
  <div class="workspace">
    <aside class="sidebar">
      <a href="#requisition" class="brand">
        <span class="brand-mark" aria-hidden="true">采</span><span>校园采购</span>
      </a>
      <nav v-if="demoMode || actor" aria-label="工作台导航">
        <a href="#requisition">请购单</a>
        <a href="#quotes">报价与核验</a>
        <a href="#drafts">草稿与审批</a>
        <a href="#fulfillment">采购收货</a>
        <a href="#supplier-exceptions">供应商异常</a>
        <a href="#warehouse">库房与领用</a>
        <a v-if="selectedActivity === 'REQ-001'" href="#delivery-impact">交期变更影响</a>
      </nav>
      <span class="sidebar-footer">校园比赛物料采购</span>
    </aside>

    <main>
      <header class="topbar">
        <span class="route-label">采购工作台</span>
        <div class="actions">
          <fieldset v-if="demoMode" class="role-picker" :disabled="busy">
            <legend class="sr-only">演示身份</legend>
            <label><input type="radio" name="role" :checked="role === 'buyer'" @change="switchRole('buyer')">采购员</label>
            <label><input type="radio" name="role" :checked="role === 'approver'" @change="switchRole('approver')">负责人</label>
            <label><input type="radio" name="role" :checked="role === 'warehouse'" @change="switchRole('warehouse')">库房人员</label>
          </fieldset>
          <template v-else-if="actor">
            <span>{{ actor.id }} · {{ roleNames['campus-' + actor.role] }}</span>
            <label v-if="activities.length" for="activity-picker">活动</label>
            <select v-if="activities.length" id="activity-picker" :value="selectedActivity" :disabled="busy || authBusy" @change="switchActivity">
              <option v-for="item in activities" :key="item.id" :value="item.id">{{ item.title }}</option>
            </select>
            <button type="button" :disabled="busy || authBusy" @click="logout">退出登录</button>
          </template>
          <button v-if="demoMode || actor" type="button" :disabled="busy || authBusy || !selectedActivity" @click="refresh">刷新</button>
        </div>
      </header>
      <div class="content">
        <template v-if="demoMode === undefined">
          <p v-if="authBusy" role="status">正在读取登录配置…</p>
          <p v-if="authError" class="error" role="alert">{{ authError }}</p>
          <button v-if="!authBusy" type="button" @click="initialize">重新连接</button>
        </template>
        <form v-else-if="!demoMode && !actor" class="panel editor login-form" @submit.prevent="login">
          <h1>登录采购工作台</h1>
          <p v-if="authError" class="error" role="alert">{{ authError }}</p>
          <p v-else-if="authBusy" role="status">正在读取账号信息…</p>
          <label for="account-username">账号</label>
          <input id="account-username" v-model="username" autocomplete="username" :disabled="authBusy" required>
          <label for="account-password">密码</label>
          <input id="account-password" v-model="password" type="password" autocomplete="current-password" :disabled="authBusy" required>
          <div class="actions"><button type="submit" class="primary" :disabled="authBusy || busy">登录</button></div>
        </form>
        <p v-else-if="!demoMode && !selectedActivity" class="helper">当前账号没有可访问的活动。</p>
        <div class="feedback" aria-live="polite">
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <p v-else-if="notice" class="notice" role="status">{{ notice }}</p>
          <p v-else-if="busy && !requisition" class="helper" role="status">正在读取请购单…</p>
        </div>
        <template v-if="requisition">
          <section id="requisition" aria-labelledby="requisition-title">
            <div class="page-title">
              <div>
                <span class="reference">{{ requisition.id }}</span>
                <h1 id="requisition-title">{{ activity?.title ?? '校园比赛物料采购' }}</h1>
              </div>
              <span class="status" :class="requisition.status === 'open' ? 'pending' : 'approved'">
                {{ requisition.status === 'open' ? '采购中' : '已结束' }}
              </span>
            </div>
            <dl class="metrics">
              <div><dt>含运费预算</dt><dd>{{ money(requisition.budget) }}</dd></div>
              <div><dt>已录入报价</dt><dd>{{ quotes.length }} <small>家商家</small></dd></div>
              <div><dt>已核实可行</dt><dd>{{ selectableCount }} <small>份方案</small></dd></div>
            </dl>
            <div class="panel table-scroll" tabindex="0" aria-label="原始需求清单">
              <table>
                <thead><tr><th scope="col">原始需求</th><th scope="col">数量</th><th scope="col">最晚到货（北京时间）</th></tr></thead>
                <tbody><tr v-for="line in requisition.lines" :key="line.id">
                  <th scope="row">{{ line.name }}</th><td>{{ line.quantity }} {{ line.unit }}</td><td>{{ time(line.deadline) }}</td>
                </tr></tbody>
              </table>
            </div>
          </section>

          <section id="quotes" aria-labelledby="quotes-title">
            <div class="section-heading">
              <h2 id="quotes-title">报价与核验</h2>
              <button v-if="canBuy && !addingQuote" class="primary" :disabled="busy" @click="addingQuote = true">录入报价</button>
            </div>
            <form v-if="canBuy && addingQuote" class="panel entry" @submit.prevent="createQuote">
              <h3>录入原始报价</h3>
              <label for="new-vendor">商家名称</label>
              <input id="new-vendor" v-model="newVendor" required maxlength="120" :disabled="busy">
              <label for="new-message">原始报价消息</label>
              <textarea id="new-message" v-model="newMessage" rows="3" required maxlength="16000" :disabled="busy"></textarea>
              <div class="actions">
                <button type="submit" class="primary" :disabled="busy || !newVendor.trim() || !newMessage.trim()">保存原始报价</button>
                <button type="button" :disabled="busy" @click="addingQuote = false">取消</button>
              </div>
            </form>
            <div v-if="!quotes.length && !addingQuote" class="panel empty">暂无商家报价。</div>
            <div v-if="quotes.length" class="panel table-scroll" tabindex="0" aria-label="商家报价对照">
              <table>
                <thead><tr><th scope="col">商家</th><th scope="col">核验结果</th><th scope="col">货款</th><th scope="col">运费</th>
                  <th scope="col">整单金额</th><th scope="col">预算差额</th></tr></thead>
                <tbody><tr v-for="quote in quotes" :key="quote.id">
                  <th scope="row"><a :href="`#quote-${quote.id}`">{{ quote.vendor }}</a></th>
                  <td>
                    <span class="status" :class="quote.status">{{ statuses[quote.status] }}</span>
                    <small v-if="quote.confirmed_evaluation && quote.latest_confirmed_version_id !== quote.version_id" class="deadline">
                      已核对版本{{ statuses[quote.confirmed_evaluation.status] }}
                    </small>
                  </td>
                  <td>{{ money(quote.subtotal) }}</td><td>{{ money(quote.freight) }}</td>
                  <td>{{ money(quote.total) }}</td><td>{{ budgetBalance(quote.budget_difference) }}</td>
                </tr></tbody>
              </table>
            </div>
            <article v-for="quote in quotes" :id="`quote-${quote.id}`" :key="quote.id" class="panel quote">
              <div class="quote-heading">
                <div class="actions">
                  <h3>{{ quote.vendor }}</h3>
                  <span class="status" :class="quote.status">{{ statuses[quote.status] }}</span>
                </div>
                <div v-if="canBuy" class="actions">
                  <button v-if="addingMessageId !== quote.id" :disabled="busy" @click="openMessage(quote.id)">追加消息</button>
                  <button v-if="editingQuoteId !== quote.id" :disabled="busy" @click="editQuote(quote.id)">录入与核对</button>
                  <button v-if="editingQuoteId !== quote.id" :disabled="busy" title="适用于格式清楚的报价" @click="rulePrefill(quote)">规则预填</button>
                  <template v-if="editingQuoteId !== quote.id">
                    <button v-if="prefillJobs[quote.id]?.status === 'succeeded'" :disabled="busy"
                      @click="openModelResult(quote.id, prefillJobs[quote.id]!.id)">查看模型建议</button>
                    <button v-else :disabled="busy || isJobPending(prefillJobs[quote.id])"
                      title="适用于口语报价和多条更正，建议需逐项核对" @click="queueModelPrefill(quote.id)">
                      {{ prefillJobs[quote.id]?.status === 'failed' ? '重试模型预填' : '模型预填' }}
                    </button>
                  </template>
                  <button v-if="selectableVersion(quote) !== null && quote.latest_confirmed_version_id === quote.version_id"
                    class="primary" :disabled="busy" @click="createDraft(quote)">生成草稿</button>
                </div>
              </div>
              <p v-if="canBuy && prefillJobs[quote.id]" class="helper" role="status">
                {{ jobLabels[prefillJobs[quote.id]!.status] }}
                <template v-if="prefillJobs[quote.id]?.error">。{{ prefillJobs[quote.id]!.error }}</template>
              </p>
              <p v-if="canBuy && jobReadErrors[quote.id]" class="helper" role="status">暂时无法读取模型任务，请刷新重试。</p>
              <h4 v-if="quote.confirmed_evaluation && quote.latest_confirmed_version_id !== quote.version_id">
                最新录入 · 报价版本 #{{ quote.version_id }}
              </h4>
              <p v-if="quote.reasons.length" class="quote-reasons">{{ quote.reasons.map(code => reasons[code] || code).join(' · ') }}</p>
              <p v-if="quote.freight === null && quote.subtotal !== null && quote.subtotal <= requisition.budget" class="quote-reasons">
                要符合预算，运费最多可为 {{ money(requisition.budget - quote.subtotal) }}。
              </p>
              <EvaluationTable :evaluation="quote" :lines="requisition.lines" />
              <div v-if="quote.confirmed_evaluation && quote.latest_confirmed_version_id !== quote.version_id" class="candidate">
                <div class="quote-heading">
                  <div class="actions">
                    <h3>已核对报价 · 版本 #{{ quote.latest_confirmed_version_id }}</h3>
                    <span class="status" :class="quote.confirmed_evaluation.status">{{ statuses[quote.confirmed_evaluation.status] }}</span>
                  </div>
                  <button v-if="canBuy && selectableVersion(quote) !== null" class="primary" :disabled="busy"
                    @click="createDraft(quote)">生成草稿</button>
                </div>
                <p v-if="quote.confirmed_evaluation.reasons.length" class="quote-reasons">
                  {{ quote.confirmed_evaluation.reasons.map(code => reasons[code] || code).join(' · ') }}
                </p>
                <EvaluationTable :evaluation="confirmedEvaluation(quote)!" :lines="requisition.lines" />
              </div>
              <details :open="editingQuoteId === quote.id || addingMessageId === quote.id" class="messages">
                <summary>原始报价消息（{{ quote.messages.length }}）</summary>
                <ul class="message-list"><li v-for="message in quote.messages" :key="message.id">
                  <strong>原文 #{{ message.id }}</strong><p>{{ message.text }}</p>
                </li></ul>
              </details>
              <form v-if="canBuy && addingMessageId === quote.id" class="entry inset" @submit.prevent="saveMessage(quote.id)">
                <label :for="`supplement-${quote.id}`">补充报价消息</label>
                <textarea :id="`supplement-${quote.id}`" v-model="supplement" required rows="3" maxlength="16000" :disabled="busy"></textarea>
                <div class="actions">
                  <button type="submit" class="primary" :disabled="busy || !supplement.trim()">保存补充消息</button>
                  <button type="button" :disabled="busy" @click="addingMessageId = undefined">取消</button>
                </div>
              </form>
              <QuoteEditor v-if="canBuy && editingQuoteId === quote.id" :key="`${quote.id}-${quote.version_id}-${editorRevision}`"
                :quote="prefilled?.quote.id === quote.id ? prefilled.quote : quote"
                :prefill="prefilled?.quote.id === quote.id ? prefilled : undefined"
                :lines="requisition.lines" :busy="busy"
                @save="saveQuote(quote.id, $event)" @cancel="editingQuoteId = undefined" />
            </article>
          </section>

          <section id="drafts" aria-labelledby="drafts-title">
            <div class="section-heading"><h2 id="drafts-title">草稿与审批</h2></div>
            <div v-if="drafts.length" class="panel table-scroll" tabindex="0" aria-label="采购草稿清单">
              <table>
                <thead><tr><th scope="col">草稿</th><th scope="col">商家</th><th scope="col">状态</th><th scope="col">提交编号</th><th scope="col">操作</th></tr></thead>
                <tbody><tr v-for="row in drafts" :key="row.id">
                  <th scope="row">#{{ row.id }}</th>
                  <td>{{ row.vendor }}</td><td><span class="status" :class="row.status">{{ statuses[row.status] }}</span></td>
                  <td>{{ row.submission_id === null ? '—' : `#${row.submission_id}` }}</td>
                  <td><button :disabled="busy" @click="openDraft(row.id)" :aria-label="`查看草稿 #${row.id}`">查看草稿</button></td>
                </tr></tbody>
              </table>
            </div>
            <div v-else class="panel empty">暂无草稿。采购员可从已核实的可行报价生成草稿。</div>

            <article v-if="draft" class="panel quote" aria-label="草稿详情">
              <div class="quote-heading">
                <div class="actions">
                  <h3>草稿 #{{ draft.id }} · {{ draftVendor || currentSubmission?.snapshot.vendor }}</h3>
                  <span class="status" :class="draft.status">{{ statuses[draft.status] }}</span>
                </div>
                <button :disabled="busy" @click="clearDraft">关闭详情</button>
              </div>
              <template v-if="currentSubmission">
                <h4>{{ draft.status === 'needs_recheck' ? '上次提交' : '当前提交' }} #{{ currentSubmission.id }}</h4>
                <p class="helper inset-text">报价版本 #{{ currentSubmission.quote_version_id }} ·
                  {{ roleNames[currentSubmission.buyer] || currentSubmission.buyer }}提交于 {{ time(currentSubmission.submitted_at) }}</p>
                <EvaluationTable :evaluation="currentSubmission.snapshot" :lines="currentSubmission.snapshot.requisition_lines" />
                <p v-if="currentSubmission.snapshot.extra_quantity_accepted" class="inset-text">采购员已确认加购数量。</p>
                <div v-if="currentSubmission.decision" class="inset-text">
                  {{ roleNames[currentSubmission.decision.actor] || currentSubmission.decision.actor }}
                  于 {{ time(currentSubmission.decision.decided_at) }}作出决定 · {{ statuses[currentSubmission.decision.decision] }}
                  <p v-if="currentSubmission.decision.reason">驳回原因：{{ currentSubmission.decision.reason }}</p>
                </div>
              </template>
              <div v-if="canApprove && currentSubmission" class="inset">
                <div v-if="!rejecting" class="actions">
                  <button class="primary" :disabled="busy" @click="decide(draft.id, currentSubmission, 'approved')">批准</button>
                  <button class="danger" :disabled="busy" @click="rejecting = true">驳回</button>
                </div>
                <form v-else class="entry" @submit.prevent="decide(draft.id, currentSubmission, 'rejected')">
                  <label for="rejection-reason">驳回原因</label>
                  <textarea id="rejection-reason" v-model="rejectionReason" rows="3" required maxlength="2000" :disabled="busy"></textarea>
                  <div class="actions">
                    <button type="submit" class="danger" :disabled="busy || !rejectionReason.trim()">确认驳回</button>
                    <button type="button" :disabled="busy" @click="rejecting = false">取消</button>
                  </div>
                </form>
              </div>
              <div v-if="canBuy && (draft.status === 'draft' || draft.status === 'needs_recheck')" class="candidate">
                <h4>已核对报价方案</h4>
                <template v-if="draftEvaluation && draftVersion !== null">
                  <p class="helper inset-text">报价版本 #{{ draftVersion }}</p>
                  <EvaluationTable :evaluation="draftEvaluation" :lines="requisition.lines" />
                </template>
                <p v-else class="helper inset-text">当前报价尚不可提交。请在报价与核验中核对最新条件。</p>
                <p v-if="pendingDraft" class="helper inset-text">草稿 #{{ pendingDraft.id }} 正在等待审批。</p>
                <div class="actions inset">
                  <button class="primary" :disabled="busy || draftVersion === null || Boolean(pendingDraft)"
                    @click="draftVersion !== null && submitDraft(draft.id, draftVersion)">
                    {{ draft.status === 'needs_recheck' ? '重新提交审批' : '提交审批' }}
                  </button>
                  <button v-if="draft.status === 'needs_recheck'" class="danger" :disabled="busy" @click="abandonDraft(draft.id)">放弃草稿</button>
                </div>
              </div>
              <div v-if="history.length" class="history">
                <h4>历史提交</h4>
                <details v-for="entry in history" :key="entry.id">
                  <summary>提交 #{{ entry.id }} · {{ money(entry.snapshot.total) }} · {{ time(entry.submitted_at) }}</summary>
                  <p class="helper inset-text">报价版本 #{{ entry.quote_version_id }} · {{ roleNames[entry.buyer] || entry.buyer }}提交</p>
                  <EvaluationTable :evaluation="entry.snapshot" :lines="entry.snapshot.requisition_lines" />
                  <p v-if="entry.snapshot.extra_quantity_accepted" class="inset-text">采购员已确认加购数量。</p>
                  <div v-if="entry.decision" class="inset-text">
                    {{ statuses[entry.decision.decision] }} · {{ roleNames[entry.decision.actor] || entry.decision.actor }} · {{ time(entry.decision.decided_at) }}
                    <p v-if="entry.decision.reason">驳回原因：{{ entry.decision.reason }}</p>
                  </div>
                </details>
              </div>
            </article>
          </section>
          <ReceivingPanel :role="role" :requisition="requisition" @recorded="receiptRevision++" />
          <SupplierExceptions :role="role" :requisition="requisition" :receipt-revision="receiptRevision" />
          <WarehousePanel :role="role" :requisition="requisition" :receipt-revision="receiptRevision" />
          <DeliveryImpact v-if="selectedActivity === 'REQ-001'" :role="role" :requisition="requisition" />
        </template>
      </div>
    </main>
  </div>
</template>
