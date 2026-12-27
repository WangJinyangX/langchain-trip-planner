import { nextTick, ref, useTemplateRef, type Ref } from 'vue'
import { message } from 'ant-design-vue'
import type RevisionScopeEditor from '@/components/trip/RevisionScopeEditor.vue'
import { previewRevision } from '@/services/api'
import { zonedTimestamp } from '@/utils/tripDay'
import type { PlanningInput, RevisionScope, TripPlan } from '@/types'

interface RevisionContext {
  tripPlan: Ref<TripPlan | null>
  planningInput: Ref<PlanningInput | undefined>
  canRevise: Readonly<Ref<boolean>>
  zone: Readonly<Ref<string>>
  historyRecordId: Ref<number>
  recordVersion: Ref<number>
  planningRevision: Ref<number>
  acceptVersion: (response: Awaited<ReturnType<typeof previewRevision>>) => void
  loadProposalDetails: () => Promise<unknown>
  loadAttractionPhotos: () => void
  initMap: () => void
}

export function useTripRevision({
  tripPlan, planningInput, canRevise, zone, historyRecordId, recordVersion, planningRevision,
  acceptVersion, loadProposalDetails, loadAttractionPhotos, initMap,
}: RevisionContext) {
  const scopeEditor = useTemplateRef<InstanceType<typeof RevisionScopeEditor>>('scopeEditor')
  const revisionScope = ref<RevisionScope>({ day_indices: [], activity_ids: [] })
  const revisionOpen = ref(false)
  const revisionLoading = ref(false)
  const revisionDayIndex = ref<number | null>(null)
  const revisionInstruction = ref('')
  const revisionInitialScope = ref<RevisionScope>()
  function openRevision(dayIndex: number, activityId?: string, window?: { start_at: string; end_at: string }) {
    if (!canRevise.value) return
    if (revisionLoading.value) {
      message.info('改排仍在处理中，请到我的行程查看任务状态。')
      return
    }
    const day = tripPlan.value?.days[dayIndex]
    const selected = activityId && [...(day?.attractions || []), ...(day?.meals || [])].some(item => item.activity_id === activityId)
    revisionDayIndex.value = dayIndex
    revisionInstruction.value = ''
    revisionInitialScope.value = { day_indices: [dayIndex], activity_ids: selected ? [activityId] : [], ...window }
    revisionScope.value = revisionInitialScope.value
    revisionOpen.value = true
  }

  function openRemainingRevision(dayIndex: number) {
    const day = tripPlan.value?.days[dayIndex], input = planningInput.value
    if (!day || !input) return
    const finish = input.day_windows.find(window => window.day_index === dayIndex)?.end || input.day_end
    const windowEnd = zonedTimestamp(day.date + 'T' + finish, zone.value)
    const scheduledEnd = Math.max(0, ...(day.timeline || []).map(item => Date.parse(item.end_at || '') || 0))
    const end = windowEnd && scheduledEnd ? new Date(Math.min(scheduledEnd, Date.parse(windowEnd))).toISOString() : windowEnd
    const start = new Date(Math.ceil(Date.now() / 60000) * 60000).toISOString()
    if (end && Date.parse(end) > Date.parse(start)) openRevision(dayIndex, undefined, { start_at: start, end_at: end })
    else message.info('当天的计划时间已结束，请选择需要调整的具体活动。')
  }

  const submitRevision = async () => {
    if (revisionLoading.value || !canRevise.value || revisionDayIndex.value === null || !tripPlan.value) return
    const scopeError = scopeEditor.value?.validate()
    if (scopeError) { message.warning(scopeError); return }
    const instruction = revisionInstruction.value.trim()
    if (instruction.length < 2) {
      message.warning('请填写具体的改排要求')
      return
    }
    const id = historyRecordId.value, version = recordVersion.value
    revisionLoading.value = true
    try {
      const response = await previewRevision(id, revisionDayIndex.value, instruction, version, revisionScope.value, planningRevision.value)
      if (!revisionOpen.value || id !== historyRecordId.value) return
      if (version !== recordVersion.value || !canRevise.value) {
        message.warning('行程已更新，请到我的行程查看改排任务并核对版本。')
        return
      }
      if (!response.success || !response.data) throw new Error(response.message || '改排失败')
      if (response.id) {
        historyRecordId.value = response.id
        sessionStorage.setItem('tripPlanId', String(response.id))
      }
      acceptVersion(response)
      tripPlan.value = response.data
      sessionStorage.setItem('tripPlan', JSON.stringify(response.data))
      revisionOpen.value = false
      await loadProposalDetails()
      if (historyRecordId.value !== (response.id || id)) return
      message.success(response.message || '改排提案已生成，请预览并确认')
      await nextTick()
      loadAttractionPhotos()
      initMap()
    } catch (error: any) {
      if (!revisionOpen.value || id !== historyRecordId.value) return
      message.error(error.response?.data?.detail || error.message || '改排失败')
    } finally {
      revisionLoading.value = false
    }
  }

  return {
    revisionScope, revisionOpen, revisionLoading, revisionDayIndex, revisionInstruction,
    revisionInitialScope, openRevision, openRemainingRevision, submitRevision,
  }
}
