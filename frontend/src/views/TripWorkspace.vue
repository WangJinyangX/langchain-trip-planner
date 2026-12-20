<template>
  <main class="trip-operations">
    <header class="page-heading">
      <a-button class="back-button" @click="router.push('/history')">← 我的行程</a-button>
      <div class="heading-copy">
        <span class="eyebrow">TRIP WORKSPACE</span>
        <h1>{{ trip?.city || '行程' }} · 执行工作台</h1>
        <p>出行前核对信息，和同行人一起管理安排与花费。</p>
      </div>
      <div v-if="trip" class="heading-meta">
        <a-tag color="purple">版本 {{ trip.version }}</a-tag>
        <a-tag color="blue">{{ roleLabel }}</a-tag>
      </div>
    </header>
    <a-alert v-if="error" class="error-alert" type="error" :message="error" show-icon closable @close="error = ''" />
    <a-spin :spinning="loading && !trip" class="workspace-spin">
      <a-tabs v-if="trip" v-model:activeKey="tab" class="workspace-panel">
        <a-tab-pane v-if="trip.role === 'owner'" key="planning" tab="时间与约束">
          <div class="section-intro"><h2>时间与固定安排</h2><p>修改规划输入会使旧提案需要重新校验；保存不会自动改动当前行程。</p></div>
          <PlanningInputEditor v-if="planningInput" ref="planningEditor" v-model="planningInput" :days="trip.travel_days" :start-date="trip.plan?.start_date" :activities="planningActivities" :commitments-read-only="true" />
          <a-alert v-if="planningError" type="error" :message="planningError" show-icon />
          <a-space class="toolbar"><a-button data-testid="planning-save" type="primary" :loading="busy" :disabled="!planningInput" @click="savePlanning">保存时间与约束</a-button><a-button :disabled="busy" @click="loadPlanning(true)">重新加载</a-button><a-tag>输入修订 {{ planningRevision }}</a-tag></a-space>
        </a-tab-pane>
        <a-tab-pane key="check" tab="行前核验">
          <div class="section-intro">
            <h2>行前核验</h2>
            <p>选择出行日期，查看天气和景点营业信息的待确认事项。</p>
          </div>
          <a-alert class="context-alert" type="info" show-icon message="地图信息仅供参考。具体日期的开放、预约及天气请以官方信息为准；核验不会自动更改行程。" />
          <FactCompletionEditor v-if="trip.role === 'owner' && planningInput" v-model="planningInput" :plan="trip.plan" :quality="trip.quality" :busy="busy" :focus="factFocus"
            @save="savePlanning" @recheck="completeAndRecheck" @retry="retryPlaceVerification" @replace="openPlan" />
          <a-alert v-if="factTaskId" type="success" :message="`局部重验任务已创建：${factTaskId}，请到我的行程查看方案并确认。`" />
          <section class="check-controls" aria-label="核验操作">
            <div class="day-field">
              <label for="check-day">核验日期</label>
              <a-select id="check-day" v-model:value="checkDay" @change="loadCheck"><a-select-option v-for="d in trip.travel_days" :key="d" :value="d - 1">第{{ d }}天</a-select-option></a-select>
            </div>
            <div class="check-actions">
              <a-button v-if="trip.role === 'owner'" type="primary" :loading="busy" @click="runCheck">核验当天信息</a-button>
              <a-button @click="openPlan()">{{ trip.role === 'owner' ? '打开行程并按日改排' : '查看完整行程' }}</a-button>
              <a-button @click="loadCheck">刷新结果</a-button>
            </div>
          </section>
          <section class="results-section" aria-label="核验结果">
            <div class="results-heading">
              <div>
                <h3>第 {{ checkDay + 1 }} 天的核验结果</h3>
                <p>{{ check?.status === 'never_checked' ? '尚未核验这一天。' : check?.stale ? '行程版本已变化或核验超过 6 小时，请重新核验。' : '核验记录只提示需进一步确认的信息。' }}</p>
              </div>
              <a-tag :color="check?.stale ? 'orange' : check?.status === 'current' ? 'green' : check?.status === 'never_checked' ? 'default' : 'gold'">
                {{ check?.stale ? '结果已过期' : check?.status === 'current' ? '暂无新增风险' : check?.status === 'never_checked' ? '尚未核验' : '有待确认事项' }}
              </a-tag>
            </div>
            <div v-if="check?.risks?.length" class="risk-list">
              <article v-for="item in check.risks" :key="item.id" class="risk-item">
                <div class="risk-copy">
                  <div class="risk-title-row">
                    <a-tag color="gold">第 {{ item.day_index + 1 }} 天</a-tag>
                    <h4>{{ riskLabel(item.code) }}</h4>
                  </div>
                  <p>{{ item.message }}</p>
                </div>
                <div class="risk-action">
                  <a-tag v-if="item.acknowledged_at" color="blue">已知悉</a-tag>
                  <a-button v-else :disabled="check?.stale || trip.role === 'viewer'" @click="acknowledge(item.id)">标记已知悉</a-button>
                </div>
              </article>
            </div>
            <a-empty v-else :description="check?.status === 'never_checked' ? (trip.role === 'owner' ? '选择日期后点击“核验当天信息”' : '行程所有者尚未核验这一天') : check?.stale ? '历史结果已过期，请重新核验后查看当前状态' : '本次核验没有发现待确认事项'" class="check-empty" />
          </section>
          <p class="footnote">需要调整行程时，请到行程详情选择目标日期发起局部改排。“已知悉”仅表示你看过提醒。</p>
        </a-tab-pane>

        <a-tab-pane key="money" tab="预订与费用">
          <div class="section-intro">
            <h2>预订与费用</h2>
            <p>查看已花金额、确认待付和剩余预算。已有预订的付款可以关联对应事项。</p>
          </div>
          <a-row v-if="expenseResult?.summary" :gutter="[14, 14]" class="summary-grid">
            <a-col :xs="12" :lg="6"><div class="stat-tile"><a-statistic title="原计划估算" :value="yuan(expenseResult.summary.plan_estimate_cents)" prefix="¥" /></div></a-col>
            <a-col :xs="12" :lg="6"><div class="stat-tile"><a-statistic title="预算上限" :value="expenseResult.summary.budget_limit_cents == null ? '未设置' : yuan(expenseResult.summary.budget_limit_cents)" :prefix="expenseResult.summary.budget_limit_cents == null ? '' : '¥'" /></div></a-col>
            <a-col class="budget-spending" :xs="12" :lg="6"><div class="stat-tile"><a-statistic title="已确认待付" :value="yuan(expenseResult.summary.pending_cents)" prefix="¥" /></div></a-col>
            <a-col class="budget-spending" :xs="12" :lg="6"><div class="stat-tile"><a-statistic title="已花" :value="yuan(expenseResult.summary.actual_cents)" prefix="¥" /></div></a-col>
            <a-col v-if="expenseResult.summary.remaining_budget_cents != null" class="budget-remaining" :xs="24" :sm="12" :lg="8">
              <div class="stat-tile" data-testid="remaining-budget"><a-statistic
                :title="expenseResult.summary.confirmed_unknown_count ? '扣除已知支出后的余额' : '剩余预算'"
                :value="yuan(expenseResult.summary.remaining_budget_cents)" prefix="¥" /></div></a-col>
          </a-row>
          <a-alert v-if="expenseResult?.summary?.remaining_budget_cents < 0" type="warning" message="已花和已确认待付金额超过预算上限" />
          <a-alert v-if="expenseResult?.summary?.confirmed_unknown_count" type="warning" :message="`${expenseResult.summary.confirmed_unknown_count} 项已确认预订未填写金额`" />
          <a-card title="预订事项" class="section">
            <a-space v-if="canEdit" wrap class="toolbar">
              <a-select v-model:value="commitmentForm.day_index" :disabled="!!pendingCommitment" style="width: 110px"><a-select-option v-for="d in trip.travel_days" :key="d" :value="d - 1">第{{ d }}天</a-select-option></a-select>
              <a-select v-model:value="commitmentForm.category" :disabled="!!pendingCommitment" style="width: 110px"><a-select-option v-for="c in categories" :key="c.value" :value="c.value">{{ c.label }}</a-select-option></a-select>
              <a-input v-model:value="commitmentForm.title" :disabled="!!pendingCommitment" placeholder="门票或住宿事项" style="width: 190px" />
              <a-input-number v-model:value="commitmentForm.amount" :disabled="!!pendingCommitment" :min="0" :max="10000000" :precision="2" placeholder="金额（可留空）" />
              <a-button :loading="busy" @click="addCommitment">{{ pendingCommitment ? '重试保存原事项' : '添加待确认事项' }}</a-button>
            </a-space>
            <a-collapse v-if="trip.role === 'owner' && !pendingCommitment" ghost><a-collapse-panel key="details" header="设置本事项的固定时间与地点（可选）"><CommitmentDetailsEditor :model-value="commitmentForm" :activities="planningActivities" @update:model-value="Object.assign(commitmentForm, $event)" /></a-collapse-panel></a-collapse>
            <a-list :data-source="commitments" :locale="{ emptyText: '还没有预订事项' }" bordered>
              <template #renderItem="{ item }">
                <a-list-item>
                  <a-list-item-meta :title="`第 ${item.day_index + 1} 天 · ${item.title}`" :description="`${label(item.category)} · ${item.amount_cents == null ? '金额未知' : '¥' + yuan(item.amount_cents)} · ${commitmentStatusLabel(item.status)}`" />
                  <template #actions>
                    <a-button v-if="trip.role === 'owner' && item.status !== 'cancelled'" @click="openCommitmentEditor(item)">编辑时间与位置</a-button>
                    <a-button v-if="canEdit && item.status === 'planned'" @click="setCommitment(item, 'confirmed')">确认</a-button>
                    <a-button v-if="canEdit && item.status !== 'cancelled'" danger @click="setCommitment(item, 'cancelled')">取消</a-button>
                  </template>
                </a-list-item>
              </template>
            </a-list>
          </a-card>
          <a-card title="实际支出" class="section">
            <a-space v-if="canEdit" wrap class="toolbar">
              <a-select v-model:value="expenseForm.day_index" :disabled="!!pendingExpense" style="width: 110px"><a-select-option v-for="d in trip.travel_days" :key="d" :value="d - 1">第{{ d }}天</a-select-option></a-select>
              <a-select v-model:value="expenseForm.category" :disabled="!!pendingExpense" style="width: 110px"><a-select-option v-for="c in categories" :key="c.value" :value="c.value">{{ c.label }}</a-select-option></a-select>
              <a-input-number v-model:value="expenseForm.amount" :disabled="!!pendingExpense" :min="0.01" :max="10000000" :precision="2" placeholder="实际金额" />
              <select v-model="expenseForm.commitment_id" :disabled="!!pendingExpense" class="expense-commitment" aria-label="关联预订">
                <option :value="null">关联预订（可选）</option>
                <option v-for="item in commitments.filter((c: any) => c.status === 'confirmed')" :key="item.id" :value="item.id">{{ item.title }}</option>
              </select>
              <a-input v-model:value="expenseForm.note" :disabled="!!pendingExpense" placeholder="支出说明" style="width: 180px" />
              <a-button :loading="busy" @click="addExpense">{{ pendingExpense ? '重试保存原支出' : '记一笔' }}</a-button>
            </a-space>
            <a-list :data-source="expenseResult?.data || []" :locale="{ emptyText: '还没有实际支出记录' }" bordered>
              <template #renderItem="{ item }">
                <a-list-item>
                  <a-list-item-meta :title="`第 ${item.day_index + 1} 天 · ${label(item.category)} · ¥${yuan(item.amount_cents)}`" :description="item.voided_at ? `已撤销：${item.void_reason}` : item.note" />
                  <template #actions><a-button v-if="canEdit && !item.voided_at && (trip.role === 'owner' || item.created_by === trip.viewer_id)" danger @click="voidExpense(item.id)">撤销</a-button></template>
                </a-list-item>
              </template>
            </a-list>
          </a-card>
        </a-tab-pane>

        <a-tab-pane key="members" tab="同行协作">
          <div class="section-intro">
            <h2>同行协作</h2>
            <p>邀请同行人查看或编辑这趟行程，每次角色变更都需要对方重新接受。</p>
          </div>
          <a-alert class="context-alert" type="info" show-icon message="受邀人接受后才能查看行程；编辑者仅可调整当天已有景点的顺序，保存时校验行程版本。" />
          <a-space v-if="trip.role === 'owner'" wrap class="toolbar">
            <a-input v-model:value="inviteName" placeholder="已注册用户名" style="width: 180px" />
            <a-select v-model:value="inviteRole" style="width: 110px"><a-select-option value="viewer">查看者</a-select-option><a-select-option value="editor">编辑者</a-select-option></a-select>
            <a-button :loading="busy" @click="invite">邀请</a-button>
          </a-space>
          <a-list v-if="trip.role === 'owner'" :data-source="members" :locale="{ emptyText: '还没有邀请同行人' }" bordered>
            <template #renderItem="{ item }">
              <a-list-item><a-list-item-meta :title="item.username" :description="`${memberRoleLabel(item.role)} · ${memberStatusLabel(item.status)}`" />
                <template #actions><a-button danger @click="removeMember(item.user_id)">移除</a-button></template>
              </a-list-item>
            </template>
          </a-list>
          <a-card v-if="canEdit" title="调整当天景点顺序" class="section">
            <a-select v-model:value="orderDay" style="width: 130px" @change="resetOrder"><a-select-option v-for="d in trip.travel_days" :key="d" :value="d - 1">第{{ d }}天</a-select-option></a-select>
            <a-textarea v-model:value="orderDescription" :maxlength="500" :rows="2" placeholder="当天主题或安排说明" class="section" />
            <a-list :data-source="orderItems" :locale="{ emptyText: '当天暂无可调整顺序的景点' }" bordered class="section">
              <template #renderItem="{ item, index }">
                <a-list-item><a-list-item-meta :title="item.name" :description="item.poi_id" />
                  <template #actions><a-button :disabled="index === 0" @click="move(index, -1)">上移</a-button><a-button :disabled="index === orderItems.length - 1" @click="move(index, 1)">下移</a-button></template>
                </a-list-item>
              </template>
            </a-list>
            <a-button type="primary" :disabled="!orderItems.length" :loading="busy" @click="saveOrder">保存顺序</a-button>
            <a-button v-if="orderDirty" :disabled="busy" @click="resetOrder">放弃排序修改</a-button>
          </a-card>
        </a-tab-pane>
      </a-tabs>
    </a-spin>
    <a-modal v-model:open="commitmentEditOpen" title="编辑固定事项" :confirm-loading="busy" @ok="saveCommitmentDetails">
      <CommitmentDetailsEditor v-if="commitmentEdit" v-model="commitmentEdit" :activities="planningActivities" />
      <p>保存会推进规划输入修订；旧提案需要重新校验。当前行程不会自动改排。</p>
    </a-modal>
  </main>
</template>

<script setup lang="ts">
import { Alert as AAlert, Button as AButton, Card as ACard, Col as ACol, Collapse as ACollapse, CollapsePanel as ACollapsePanel, Empty as AEmpty, Input as AInput, InputNumber as AInputNumber, List as AList, ListItem as AListItem, ListItemMeta as AListItemMeta, Modal as AModal, Row as ARow, Select as ASelect, SelectOption as ASelectOption, Space as ASpace, Spin as ASpin, Statistic as AStatistic, TabPane as ATabPane, Tabs as ATabs, Tag as ATag, Textarea as ATextarea, message, Modal } from 'ant-design-vue'

import { computed, onMounted, onBeforeUnmount, reactive, ref, type Ref } from 'vue'
import { isAxiosError } from 'axios'
import { useRoute, useRouter } from 'vue-router'
import { tripOperations, tripPlanning, clearTripCache } from '@/services/api'
import PlanningInputEditor from '@/components/trip/PlanningInputEditor.vue'
import FactCompletionEditor from '@/components/trip/FactCompletionEditor.vue'
import { createAssistantConversation, sendAssistantMessage, reverifyTrip } from '@/services/api'
import CommitmentDetailsEditor from '@/components/trip/CommitmentDetailsEditor.vue'
import { defaultPlanningInput } from '@/utils/planningInput'
import type { PlanningInput } from '@/types'
import type { FactGap } from '@/utils/factChecklist'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)
const loading = ref(false)
const busy = ref(false)
const factTaskId = ref('')
const error = ref('')
const tab = ref('check')
const trip = ref<any>(null)
const planningInput = ref<PlanningInput>()
const planningRevision = ref(0)
const savedPlanning = ref('')
const planningDirty = computed(() => !!planningInput.value && JSON.stringify(planningInput.value) !== savedPlanning.value)
const planningVersion = ref(0)
const planningError = ref('')
const planningEditor = ref<InstanceType<typeof PlanningInputEditor>>()
const planningActivities = computed(() => (trip.value?.plan?.days || []).flatMap((d: any) => (d.attractions || []).filter((a: any) => a.activity_id).map((a: any) => ({ id: a.activity_id, name: `第 ${d.day_index + 1} 天 · ${a.name}` }))))
const check = ref<any>(null)
const requestedDay = typeof route.query.day === 'string' && /^\d{1,2}$/.test(route.query.day) ? Number(route.query.day) : 0
const checkDay = ref(requestedDay)
const factFocus = computed(() => {
  const kind = route.query.fact
  if (kind !== 'opening' && kind !== 'reservation' && kind !== 'boarding') return undefined
  return { day: requestedDay, kind: kind as FactGap['kind'], poiId: typeof route.query.poi === 'string' ? route.query.poi : undefined,
    commitmentId: typeof route.query.commitment === 'string' ? route.query.commitment : undefined }
})
const commitments = ref<any[]>([])
const expenseResult = ref<any>(null)
const members = ref<any[]>([])
const inviteName = ref('')
const inviteRole = ref<'viewer' | 'editor'>('viewer')
const orderDay = ref(0)
const orderItems = ref<any[]>([])
const orderDescription = ref('')
const orderVersion = ref(0)
const orderSnapshot = computed(() => JSON.stringify([orderDescription.value, orderItems.value.map(a => a.poi_id)]))
const savedOrder = ref(orderSnapshot.value)
const orderDirty = computed(() => orderSnapshot.value !== savedOrder.value)
const commitmentForm = reactive<any>({ day_index: 0, category: 'ticket', title: '', status: 'planned', amount: null, note: '' })
const commitmentEditOpen = ref(false)
const commitmentEdit = ref<any>(null)
const expenseForm = reactive<any>({ day_index: 0, category: 'ticket', amount: null, note: '', commitment_id: null })
type PendingEntry = { key: string; body: Record<string, unknown> }
const pendingCommitment = ref<PendingEntry>()
const pendingExpense = ref<PendingEntry>()
const categories = [
  { value: 'ticket', label: '门票' }, { value: 'lodging', label: '住宿' },
  { value: 'transport', label: '交通' }, { value: 'meal', label: '餐饮' }, { value: 'other', label: '其他' }
]
const canEdit = computed(() => trip.value?.role === 'owner' || trip.value?.role === 'editor')
const roleLabel = computed(() => ({ owner: '行程所有者', editor: '可编辑同行人', viewer: '查看者' } as any)[trip.value?.role] || '')
const label = (value: string) => categories.find(c => c.value === value)?.label || value
const riskLabels: Record<string, string> = {
  forecast_unavailable: '暂无该日期天气预报', weather_attention: '天气需要留意',
  weather_changed: '天气预报已变化', weather_unavailable: '天气暂时无法核验',
  check_time_budget: '景点尚未完成核验', poi_unknown: '景点缺少地图编号',
  poi_mismatch: '景点编号不一致', hours_unknown: '营业时间待确认',
  hours_changed: '营业时间有变化', poi_unavailable: '景点暂时无法核验'
}
const riskLabel = (code: string) => riskLabels[code] || '需要人工确认'
const commitmentStatusLabel = (status: string) => ({ planned: '待确认', confirmed: '已确认', cancelled: '已取消' } as Record<string, string>)[status] || status
const memberRoleLabel = (role: string) => ({ viewer: '查看者', editor: '编辑者' } as Record<string, string>)[role] || role
const memberStatusLabel = (status: string) => ({ pending: '待接受', accepted: '已接受', declined: '已拒绝' } as Record<string, string>)[status] || status
const yuan = (value: number | null | undefined) => ((value || 0) / 100).toFixed(2)
const explain = (e: any) => { if ([401, 403, 404].includes(e?.response?.status)) { trip.value = null; check.value = null; commitments.value = []; expenseResult.value = null; members.value = []; planningInput.value = undefined; clearTripCache(id) }; error.value = e?.response?.data?.detail || e?.response?.data?.message || e?.message || '操作失败'; message.error(error.value) }

async function load() {
  loading.value = true
  try {
    const workspace = await tripOperations.workspace(id)
    const roleChanged = workspace.role !== trip.value?.role
    trip.value = workspace
    if (roleChanged || !orderDirty.value) resetOrder()
    if (checkDay.value >= trip.value.travel_days) checkDay.value = 0
    await Promise.all([loadCheck(), loadMoney(), loadMembers(), loadPlanning()])
  } catch (e) { explain(e) } finally { loading.value = false }
}
async function loadCheck() { try { check.value = await tripOperations.latestCheck(id, checkDay.value) } catch (e) { explain(e) } }
async function loadMoney() { try { [commitments.value, expenseResult.value] = await Promise.all([tripOperations.commitments(id), tripOperations.expenses(id)]) } catch (e) { explain(e) } }
async function loadMembers() { if (trip.value?.role === 'owner') try { members.value = await tripOperations.members(id) } catch (e) { explain(e) } }
function acceptPlanning(data: Awaited<ReturnType<typeof tripPlanning.get>>) {
  planningInput.value = { ...defaultPlanningInput(), ...data.planning_input }
  savedPlanning.value = JSON.stringify(planningInput.value)
  planningRevision.value = data.planning_revision
  planningVersion.value = data.trip_version
  if (data.plan) {
    trip.value.plan = data.plan
    trip.value.version = data.trip_version
  }
  planningError.value = ''
}

async function loadPlanning(discardDraft = false) {
  if (trip.value?.role !== 'owner') { planningInput.value = undefined; return }
  if (!discardDraft && planningDirty.value) return
  try {
    const data = await tripPlanning.get(id)
    if (trip.value?.role !== 'owner' || (!discardDraft && planningDirty.value)) return
    acceptPlanning(data)
  } catch (e: any) {
    planningError.value = e?.response?.data?.message || '规划输入加载失败，请重试'
    if ([401, 403, 404].includes(e?.response?.status)) explain(e)
  }
}
async function savePlanning() {
  const validation = planningEditor.value?.validate()
  if (validation) { message.warning(validation); return false }
  if (!planningInput.value || !trip.value || busy.value) return false
  busy.value = true
  try {
    const data = await tripPlanning.save(id, planningInput.value, planningRevision.value, planningVersion.value)
    acceptPlanning(data)
    clearTripCache(id)
    message.success('规划输入已保存；当前行程未自动改排')
    return true
  }
  catch (e: any) { planningError.value = e?.response?.status === 409 ? '行程或输入已变化，请重新加载后检查并保存。' : e?.response?.data?.message || '保存失败'; if ([401, 403, 404].includes(e?.response?.status)) explain(e); return false }
  finally { busy.value = false }
}
async function completeAndRecheck(dayIndex: number) {
  if (!await savePlanning()) return
  busy.value = true
  try {
    const conversation = await createAssistantConversation({ active_trip_id: id, title: `${trip.value.city}事实重验` })
    const result = await sendAssistantMessage(conversation.id, { mode: 'revise', content: `根据已保存的营业、预约、住宿、提前到站、餐饮和景点关系事实，重新核验并求解第${dayIndex + 1}天；保留锁定和已完成安排，其他日期保持不变。`, city: trip.value.city, record_id: id, version: trip.value.version, day_index: dayIndex, planning_revision: planningRevision.value, revision_scope: { day_indices: [dayIndex], activity_ids: [] } })
    if (!result.task_id) throw new Error(result.message || '未取得局部重验任务')
    factTaskId.value = result.task_id
    message.success('已创建局部重验任务，方案生成后须预览确认')
  } catch (e) { explain(e) } finally { busy.value = false }
}
async function retryPlaceVerification() {
  if (busy.value) return
  busy.value = true
  try { await reverifyTrip(id, trip.value.version); await load(); message.success('本次核验状态已更新，原景点仍保留') }
  catch (e) { explain(e) } finally { busy.value = false }
}
async function runCheck() { busy.value = true; try { await tripOperations.check(id, trip.value.version, checkDay.value); await loadCheck(); message.success('核验结果已保存') } catch (e) { explain(e) } finally { busy.value = false } }
async function acknowledge(riskId: number) { try { await tripOperations.acknowledge(id, riskId, trip.value.version); await loadCheck() } catch (e) { explain(e) } }
async function addCommitment() {
  await submitEntry(pendingCommitment, commitmentForm, tripOperations.addCommitment, async () => {
    for (const key of Object.keys(commitmentForm)) delete commitmentForm[key]
    Object.assign(commitmentForm, { day_index: 0, category: 'ticket', title: '', status: 'planned', amount: null, note: '' })
    await loadMoney()
    await loadPlanning()
    message.success('事项已记录')
  })
}
async function setCommitment(item: any, status: string) {
    try { await tripOperations.updateCommitment(id, item.id, item.version, { status, amount: item.amount_cents == null ? null : yuan(item.amount_cents), note: item.note }); await loadMoney(); await loadPlanning() }
  catch (e) { explain(e) }
}
function openCommitmentEditor(item: any) {
  let details = item.details_json || {}
  if (typeof details === 'string') { try { details = JSON.parse(details) } catch { details = {} } }
  commitmentEdit.value = { ...details, ...item, amount: item.amount_cents == null ? null : yuan(item.amount_cents) }
  commitmentEditOpen.value = true
}
async function saveCommitmentDetails() {
  if (!commitmentEdit.value || busy.value) return
  busy.value = true
  try { const item = commitmentEdit.value; await tripOperations.updateCommitment(id, item.id, item.version, item); commitmentEditOpen.value = false; await loadMoney(); await loadPlanning(); clearTripCache(id); message.success('固定事项已更新') }
  catch (e) { explain(e) } finally { busy.value = false }
}
async function addExpense() {
  await submitEntry(pendingExpense, expenseForm, tripOperations.addExpense, async () => {
    expenseForm.amount = null
    expenseForm.note = ''
    expenseForm.commitment_id = null
    await loadMoney()
    message.success('支出已记录')
  })
}
async function submitEntry(
  pending: Ref<PendingEntry | undefined>,
  form: Record<string, unknown>,
  send: (id: number, body: Record<string, unknown>, key: string) => Promise<unknown>,
  confirmed: () => Promise<void>
) {
  if (busy.value) return
  const retry = !!pending.value
  const entry = pending.value ?? { key: crypto.randomUUID(), body: JSON.parse(JSON.stringify(form)) }
  pending.value = entry
  busy.value = true
  error.value = ''
  try {
    try {
      await send(id, entry.body, entry.key)
    } catch (e) {
      const status = isAxiosError(e) ? e.response?.status : undefined
      if (status && status >= 400 && status < 500 && status !== 408) {
        if (!retry) pending.value = undefined
        explain(e)
      } else {
        error.value = '暂时无法确认是否保存。请重试原记录，系统会避免重复保存。'
      }
      return
    }
    pending.value = undefined
    await confirmed()
  } finally {
    busy.value = false
  }
}
function voidExpense(expenseId: number) {
  Modal.confirm({ title: '撤销这笔支出？', content: '记录会保留审计痕迹，撤销后不计入实际支出。',
    onOk: async () => { try { await tripOperations.voidExpense(id, expenseId, '用户从工作台撤销'); await loadMoney() } catch (e) { explain(e) } } })
}
async function invite() {
  busy.value = true
  try { await tripOperations.invite(id, inviteName.value.trim(), inviteRole.value); inviteName.value = ''; await loadMembers(); message.success('邀请已发送到站内通知') }
  catch (e) { explain(e) } finally { busy.value = false }
}
function removeMember(userId: number) {
  Modal.confirm({ title: '移除这位同行人？', onOk: async () => {
    try { await tripOperations.removeMember(id, userId); await loadMembers() } catch (e) { explain(e) }
  } })
}
function resetOrder() {
  const day = trip.value?.plan?.days?.[orderDay.value]
  orderItems.value = [...(day?.attractions || [])]
  orderDescription.value = day?.description || ''
  savedOrder.value = orderSnapshot.value
  orderVersion.value = trip.value?.version || 0
}
function openPlan(replacePoi?: string) {
  if (trip.value.role !== 'owner') {
    router.push(`/trips/${id}/plan`)
    return
  }
  sessionStorage.setItem('tripPlan', JSON.stringify(trip.value.plan))
  sessionStorage.setItem('tripPlanId', String(id))
  sessionStorage.setItem('tripPlanVersion', String(trip.value.version))
  sessionStorage.setItem('tripQuality', JSON.stringify(trip.value.quality || {}))
  sessionStorage.removeItem('tripUnsaved')
  router.push({ path: '/result', query: { from: 'history', day: checkDay.value, replace_poi: replacePoi } })
}
function move(index: number, direction: number) { const next = [...orderItems.value]; [next[index], next[index + direction]] = [next[index + direction], next[index]]; orderItems.value = next }
async function saveOrder() {
  busy.value = true
  const submitted = orderSnapshot.value
  try {
    await tripOperations.reorder(id, orderVersion.value, orderDay.value, orderItems.value.map(a => a.poi_id), orderDescription.value)
    savedOrder.value = submitted
    await load()
    message.success('已保存；路线仍需重新核验')
  }
  catch (e) { explain(e) } finally { busy.value = false }
}
function refreshAccess() { if (document.visibilityState === 'visible' && !loading.value && !busy.value) void load() }
onMounted(() => { void load(); window.addEventListener('focus', refreshAccess); document.addEventListener('visibilitychange', refreshAccess) })
onBeforeUnmount(() => { window.removeEventListener('focus', refreshAccess); document.removeEventListener('visibilitychange', refreshAccess) })
</script>

<style scoped>
.trip-operations { box-sizing: border-box; max-width: 1200px; margin: 0 auto; padding: 30px 20px 64px; color: #1f2937; }
.page-heading { display: flex; align-items: center; gap: 22px; margin-bottom: 18px; padding: 25px 30px; border: 1px solid #e5e7eb; border-radius: 20px; background: #fff; box-shadow: 0 16px 40px rgba(10, 17, 48, .18); }
.back-button { flex: none; }
.heading-copy { min-width: 0; flex: 1; }
.eyebrow { color: #6d5bd0; font-size: 11px; font-weight: 800; letter-spacing: .15em; }
.heading-copy h1 { margin: 5px 0 4px; color: #18243a; font-size: clamp(24px, 3vw, 32px); line-height: 1.3; }
.heading-copy p { margin: 0; color: #58677d; font-size: 14px; }
.heading-meta { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 6px; }
.heading-meta :deep(.ant-tag) { margin-inline-end: 0; }
.error-alert { margin-bottom: 18px; }
.workspace-spin { display: block; }
.workspace-panel { padding: 8px 28px 30px; border: 1px solid #e5e7eb; border-radius: 20px; background: #fff; box-shadow: 0 16px 40px rgba(10, 17, 48, .18); }
.workspace-panel :deep(.ant-tabs-nav) { margin-bottom: 25px; }
.workspace-panel :deep(.ant-tabs-tab) { padding: 15px 5px; font-size: 15px; font-weight: 600; }
.workspace-panel :deep(.ant-tabs-tab-btn) { color: #4b5870; }
.workspace-panel :deep(.ant-tabs-tab-active .ant-tabs-tab-btn) { color: #5146c4; }
.section-intro { margin: 0 0 18px; }
.section-intro h2 { margin: 0 0 5px; color: #18243a; font-size: 21px; line-height: 1.35; }
.section-intro p { margin: 0; color: #58677d; line-height: 1.65; }
.context-alert { margin-bottom: 22px; border-radius: 10px; }
.check-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 14px 20px; margin-bottom: 26px; padding: 20px; border: 1px solid #dfe4f3; border-radius: 14px; background: #f7f8ff; }
.day-field { display: flex; flex-direction: column; gap: 7px; min-width: 150px; }
.day-field label { color: #344054; font-size: 13px; font-weight: 700; }
.day-field :deep(.ant-select) { width: 150px; }
.check-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.results-section { overflow: hidden; border: 1px solid #e0e5ee; border-radius: 14px; background: #f9fafc; }
.results-heading { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 18px 22px; border-bottom: 1px solid #e0e5ee; }
.results-heading h3 { margin: 0 0 4px; color: #1f2937; font-size: 17px; }
.results-heading p { margin: 0; color: #667085; font-size: 13px; line-height: 1.5; }
.results-heading :deep(.ant-tag) { flex: none; margin-inline-end: 0; }
.risk-list { display: grid; gap: 12px; padding: 16px; }
.risk-item { display: flex; align-items: center; justify-content: space-between; gap: 20px; padding: 18px 20px; border: 1px solid #e5e8ef; border-left: 4px solid #e9a23b; border-radius: 10px; background: #fff; }
.risk-copy { min-width: 0; }
.risk-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.risk-title-row h4 { margin: 0; color: #243047; font-size: 16px; line-height: 1.45; }
.risk-title-row :deep(.ant-tag) { margin-inline-end: 0; }
.risk-copy p { margin: 8px 0 0; color: #475467; line-height: 1.6; }
.risk-action { flex: none; }
.risk-action :deep(.ant-tag) { margin-inline-end: 0; }
.check-empty { padding: 25px 0; }
.footnote { margin: 15px 2px 0; color: #5f6b7e; font-size: 13px; line-height: 1.65; }
.summary-grid { margin-bottom: 22px; }
.expense-commitment { width: 190px; height: 32px; padding: 0 8px; border: 1px solid #d9d9d9; border-radius: 6px; background: #fff; color: #243047; }
.stat-tile { min-height: 102px; padding: 18px; border: 1px solid #e1e7f0; border-radius: 12px; background: #f7f9ff; }
.stat-tile :deep(.ant-statistic-title) { color: #596579; }
.stat-tile :deep(.ant-statistic-content) { color: #243047; font-size: 23px; }
/* Ant Space wrap writes margin-bottom: -8px inline; keep forms clear of the following list. */
.toolbar { display: flex; width: 100%; flex-wrap: wrap; align-items: center; box-sizing: border-box; margin-top: 18px; margin-bottom: 24px !important; }
.section { margin-top: 20px; }
.workspace-panel :deep(.ant-card) { border-color: #e1e6ef; border-radius: 14px; }
.workspace-panel :deep(.ant-card-head-title) { color: #26334a; font-size: 17px; }
.workspace-panel :deep(.ant-list) { border-color: #e2e7ef; border-radius: 10px; }
.workspace-panel :deep(.ant-list-item-meta-title) { color: #25324a; }
.workspace-panel :deep(.ant-list-item-meta-description) { color: #606e80; }
@media (max-width: 720px) {
  .trip-operations { padding: 14px 12px 40px; }
  .page-heading { align-items: flex-start; flex-direction: column; gap: 12px; padding: 20px; }
  .heading-meta { justify-content: flex-start; }
  .workspace-panel { padding: 4px 16px 22px; }
  .workspace-panel :deep(.ant-tabs-tab) { padding: 12px 0; font-size: 13px; }
  .workspace-panel :deep(.ant-tabs-tab + .ant-tabs-tab) { margin-left: 8px; }
  .budget-remaining { order: -2; }
  .budget-spending { order: -1; }
  .stat-tile { min-height: 0; padding: 12px; }
  .workspace-panel :deep(.ant-list-item) { flex-wrap: wrap; }
  .workspace-panel :deep(.ant-list-item-meta) { flex: 1 0 100%; }
  .workspace-panel :deep(.ant-list-item-action) { margin: 8px 0 0; }
  .check-controls { padding: 16px; }
  .check-actions { width: 100%; }
  .check-actions :deep(.ant-btn) { white-space: normal; height: auto; min-height: 34px; }
  .results-heading, .risk-item { align-items: flex-start; flex-direction: column; }
  .risk-action { align-self: flex-start; }
}
</style>
