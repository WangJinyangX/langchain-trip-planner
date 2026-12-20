import { computed, ref, type Ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Attraction, PlanningInput, POIInfo, TripPlan } from '@/types'

interface EditContext {
  tripPlan: Ref<TripPlan | null>
  planningInput: Ref<PlanningInput | undefined>
  editMode: Ref<boolean>
  selectTripDay: (day: number) => void
  canReplace: () => boolean
  toggleEditMode: () => void
  invalidateChecks: () => void
  loadAttractionPhotos: () => void
}

export function useActivityReplacement({
  tripPlan, planningInput, editMode, selectTripDay, canReplace, toggleEditMode, invalidateChecks, loadAttractionPhotos,
}: EditContext) {
  const pickerDay = ref<number | null>(null)
  const replacementTarget = ref<{ day: number; index: number }>()
  const replacementCandidate = ref<POIInfo>()
  const replacementOriginal = computed(() => replacementTarget.value && tripPlan.value?.days[replacementTarget.value.day]?.attractions[replacementTarget.value.index])
  function protectedActivity(activity?: Attraction) {
    const identity = activity?.activity_id
    return !!identity && (planningInput.value?.completed_activity_ids?.includes(identity) || planningInput.value?.locks?.some(lock => lock.activity_id === identity))
  }
  function beginReplacement(poiId: string) {
    if (!tripPlan.value || !canReplace()) return
    for (const [day, plan] of tripPlan.value.days.entries()) {
      const index = plan.attractions.findIndex(a => a.poi_id === poiId)
      if (index < 0) continue
      selectTripDay(day)
      if (protectedActivity(plan.attractions[index])) { message.warning('该安排已锁定或已完成，请保留保护项或由所有者明确解除后再替换'); return }
      toggleEditMode()
      replacementTarget.value = { day, index }
      pickerDay.value = day
      return
    }
    message.warning('原景点已变化，请重新打开当前行程')
  }
  function confirmReplacement() {
    const target = replacementTarget.value, candidate = replacementCandidate.value
    if (!target || !candidate || !tripPlan.value || !editMode.value) return
    const original = tripPlan.value.days[target.day].attractions[target.index]
    if (protectedActivity(original)) { message.warning('该安排已受到保护，未替换'); return }
    tripPlan.value.days[target.day].attractions.splice(target.index, 1, {
      poi_id: candidate.id, name: candidate.name, address: candidate.address, location: { ...candidate.location },
      category: candidate.type, opening_hours: candidate.opening_hours, fact_source: 'amap', price_source: 'unknown',
      visit_duration: original.visit_duration, description: '用户确认的替换候选，须重新核验路线、营业与预约。'
    })
    invalidateChecks(); replacementCandidate.value = undefined; replacementTarget.value = undefined; pickerDay.value = null
    message.info('替换已加入编辑草稿；保存前原行程不变')
  }
  const usedPoiIds = computed(() => tripPlan.value?.days.flatMap(day => day.attractions.map(a => a.poi_id || '')) || [])
  const addAttraction = (poi: POIInfo) => {
    if (!editMode.value || pickerDay.value === null || !tripPlan.value || usedPoiIds.value.includes(poi.id)) return
    if (replacementTarget.value) { replacementCandidate.value = poi; pickerDay.value = null; return }
    tripPlan.value.days[pickerDay.value].attractions.push({
      poi_id: poi.id, name: poi.name, address: poi.address, location: { ...poi.location },
      category: poi.type, opening_hours: poi.opening_hours, fact_source: 'amap', price_source: 'unknown',
      visit_duration: 120, description: '手动添加的景点，请确认游览时间及预约要求。'
    })
    invalidateChecks()
    pickerDay.value = null
    loadAttractionPhotos()
  }

  return {
    pickerDay, replacementTarget, replacementCandidate, replacementOriginal, usedPoiIds,
    beginReplacement, confirmReplacement, addAttraction,
  }
}
