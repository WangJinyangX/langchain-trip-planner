<template>
  <a-alert type="warning" show-icon :message="title">
    <template #description>
      <template v-if="expired">对比所用的事实已过期，请重新核验当天安排。</template>
      <template v-else-if="meal.reason === 'feasible_tradeoff' && meal.alternative">
        <p>{{ meal.facts_complete ? '按当前时间窗和接驳可以保留这餐。' : '按现有估算可以保留这餐，营业或接驳等事实仍需核实。' }}</p>
        <div>接驳 {{ signed(meal.alternative.route_delta_minutes) }} 分钟 · 预算预留 {{ signed(meal.alternative.estimated_delta_cents / 100) }} 元 · 预计 {{ meal.alternative.finish_at.slice(11, 16) }} 结束</div>
        <ul>
          <li v-for="item in meal.alternative.changes" :key="item.activity_id">
            {{ labels[item.type] }} {{ item.title }} · {{ item.before?.slice(11, 16) || '未安排' }} → {{ item.after?.slice(11, 16) || '未安排' }}
          </li>
        </ul>
        <template v-if="editable">
          <a-button size="small" @click="preview">优先保留{{ labels[meal.type] }}，改排当天</a-button>
          <div>将重新查询并生成待确认方案，实际变化以预览为准。</div>
        </template>
      </template>
      <template v-else>{{ reasons[meal.reason] || '原方案未说明具体原因。' }} {{ meal.action }}</template>
    </template>
  </a-alert>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Alert as AAlert, Button as AButton } from 'ant-design-vue'
import type { DayPlan } from '@/types'
import { scheduleCurrent } from '@/utils/scheduleValidity'

interface MealGap {
  day_index: number
  type: string
  title?: string
  reason: string
  action?: string
  expires_at?: string
  facts_complete?: boolean
  alternative?: {
    route_delta_minutes: number
    estimated_delta_cents: number
    finish_at: string
    changes: { activity_id: string; type: string; title: string; before: string | null; after: string | null }[]
  }
}

const props = defineProps<{ meal: MealGap; day: DayPlan; now: number; editable: boolean; revision: number }>()
const emit = defineEmits<{ preview: [day: number, instruction: string] }>()
const labels: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐', snack: '小吃' }
const reasons: Record<string, string> = {
  no_candidate: '当天没有该餐次的可信餐厅候选。',
  candidate_conflict: '在当前候选和已核实的时间、接驳约束下，无法保留这餐。',
  solver_timeout: '在求解时限内未能确认能否保留这餐。',
  insufficient_facts: '现有事实不足以判断能否保留这餐。',
  walking_exceeded: '保餐方案超过景点间步行上限。',
  count_conflict: '保餐方案不符合指定景点数量。',
  budget_exceeded: '保餐方案的估算费用超过当前预算。'
}
const title = computed(() => {
  const { day_index, type, title } = props.meal
  return `第 ${day_index + 1} 天（${props.day.date}） · ${labels[type] || type}${title ? ' · ' + title : ''}：未安排`
})
function stale(now: number) {
  const binding = props.day.schedule_dependencies
  if (!props.meal.alternative && props.meal.reason !== 'candidate_conflict') return false
  return !scheduleCurrent(props.day, now) || (binding && props.revision && binding.planning_revision !== props.revision)
    || (props.meal.expires_at && !(Date.parse(props.meal.expires_at) > now))
}
const expired = computed(() => stale(props.now))
const signed = (n: number) => n > 0 ? '+' + n : String(n)
function preview() {
  const meal = props.meal
  if (stale(Date.now())) return
  emit('preview', meal.day_index, `优先安排${labels[meal.type]}，尽量选择${meal.title}，保留锁定项，减少其他变化。`)
}
</script>

<style scoped>
p, ul { margin: 0 0 6px; }
ul { padding-inline-start: 20px; }
li { overflow-wrap: anywhere; }
</style>
