import { nextTick, ref, type Ref } from 'vue'
import type { TripPlan } from '@/types'

export function useTripDayNavigation(tripPlan: Ref<TripPlan | null>) {
  const activeSection = ref('overview')
  const activeDays = ref<number[]>([0])
  const showAllDays = ref(false)
  // Accordion mode emits one key or undefined, full view emits the expanded key list.
  function updateDays(keys?: string | number | (string | number)[]) {
    activeDays.value = (keys == null ? [] : Array.isArray(keys) ? keys : [keys]).map(Number)
  }
  function selectTripDay(day: number) {
    showAllDays.value = false
    activeDays.value = [day]
  }
  function openFullTrip() {
    showAllDays.value = true
    activeDays.value = tripPlan.value?.days.map(day => day.day_index) || []
    nextTick(() => document.getElementById('day-0')?.scrollIntoView({ behavior: 'smooth' }))
  }
  function locateAttention(item: { day: number; activityId?: string }) {
    selectTripDay(item.day)
    const panel = document.getElementById('day-' + item.day)
    nextTick(() => {
      const activity = item.activityId && panel?.querySelector('[data-testid="activity-' + CSS.escape(item.activityId) + '"]')
      ;(activity || panel)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }

  // 滚动到指定区域
  const scrollToSection = ({ key: selectedKey }: { key: string | number }) => {
    const key = String(selectedKey)
    activeSection.value = key
    // 每日行程: 先展开对应面板再滚动定位
    if (key.startsWith('day-')) {
      const dayIndex = Number(key.replace('day-', ''))
      selectTripDay(dayIndex)
      nextTick(() => {
        document.getElementById(key)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      })
      return
    }
    document.getElementById(key)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return { activeSection, activeDays, showAllDays, updateDays, selectTripDay, openFullTrip, locateAttention, scrollToSection }
}
