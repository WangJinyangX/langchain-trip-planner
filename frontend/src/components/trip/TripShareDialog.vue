<template>
  <a-modal v-model:open="shareOpen" title="分享链接" :footer="null" :closable="!shareBusy" :mask-closable="!shareBusy" :keyboard="!shareBusy">
    <p>有链接的人七天内可以查看行程日期、景点和时间轴。预约详情、费用、联系方式等私有字段不会随快照公开。填写在行程标题中的文字会公开。</p>
    <p>链接可以转发。撤销会阻止再次打开链接，已保存的独立副本仍可保留。</p>
    <p v-if="localShare">当前是本机地址，其他设备无法直接打开。</p>
    <p><a-checkbox v-model:checked="allowSuggestions" :disabled="shareBusy">允许登录的朋友提交建议</a-checkbox></p>
    <a-space wrap>
      <a-button type="primary" :loading="shareBusy" @click="shareTrip">创建七天分享链接</a-button>
      <a-button v-if="shareUrl" @click="copyTripShare">复制链接</a-button>
    </a-space>
    <a-input v-if="shareUrl" :value="shareUrl" readonly aria-label="已创建的分享链接" />
    <a-alert v-if="shareError" type="error" :message="shareError" show-icon />
    <a-list :data-source="shares" :locale="{ emptyText: '暂无分享链接' }">
      <template #renderItem="{ item }">
        <a-list-item>
          <span>版本 {{ item.record_version }} · {{ item.allow_suggestions ? '可提建议' : '只读' }} · {{ item.revoked_at ? '已撤销' : Date.parse(item.expires_at) <= Date.now() ? '已到期' : `有效至 ${new Date(item.expires_at).toLocaleString('zh-CN')}` }}</span>
          <a-button v-if="!item.revoked_at && Date.parse(item.expires_at) > Date.now()" size="small" danger :disabled="shareBusy" @click="revokeShare(item.id)">撤销链接</a-button>
        </a-list-item>
      </template>
    </a-list>
    <TripSuggestionsPanel v-if="shareOpen" :trip-id="historyRecordId" :can-apply="!unsaved" @schedule-changed="emit('scheduleChanged')" />
  </a-modal>
</template>

<script setup lang="ts">
import { ref, toRef, watch } from 'vue'
import {
  Alert as AAlert, Button as AButton, Checkbox as ACheckbox, Input as AInput,
  List as AList, ListItem as AListItem, Modal as AModal, Space as ASpace, message,
} from 'ant-design-vue'
import { createTripShare, listTripShares, revokeTripShare, type TripShare } from '@/services/api'
import TripSuggestionsPanel from './TripSuggestionsPanel.vue'

const props = defineProps<{ historyRecordId: number; unsaved: boolean }>()
const emit = defineEmits<{ scheduleChanged: [] }>()
const historyRecordId = toRef(props, 'historyRecordId')
const shareOpen = ref(false)
const shareBusy = ref(false)
const allowSuggestions = ref(false)
const shareError = ref('')
const shareUrl = ref('')
const newShareId = ref<number>()
const shares = ref<TripShare[]>([])
const localShare = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname)
watch(shareOpen, open => { if (!open) { shareUrl.value = ''; newShareId.value = undefined } })
async function refreshShares() {
  try {
    shares.value = await listTripShares(historyRecordId.value)
  } catch {
    shareError.value = '无法刷新分享列表，请重新打开分享窗口。'
  }
}
async function openShares() {
  shares.value = []
  allowSuggestions.value = false
  shareError.value = ''
  shareOpen.value = true
  shareBusy.value = true
  try { await refreshShares() } finally { shareBusy.value = false }
}
async function shareTrip() {
  if (shareBusy.value) return
  shareBusy.value = true
  shareError.value = ''
  try {
    const response = await createTripShare(historyRecordId.value, 7, allowSuggestions.value)
    shareUrl.value = `${window.location.origin}/shared/${response.token}`
    newShareId.value = response.id
    message.success('分享链接已创建')
  } catch (error: any) {
    shareError.value = error.response?.data?.message || '暂时无法确认创建结果，请查看分享列表。'
  } finally {
    await refreshShares()
    shareBusy.value = false
  }
}
async function copyTripShare() {
  try {
    await navigator.clipboard.writeText(shareUrl.value)
    message.success('已复制分享链接')
  } catch {
    message.warning('分享已创建，请从输入框手动复制链接。')
  }
}
async function revokeShare(shareId: number) {
  if (shareBusy.value) return
  shareBusy.value = true
  shareError.value = ''
  try {
    await revokeTripShare(historyRecordId.value, shareId)
    if (newShareId.value === shareId) {
      shareUrl.value = ''
      newShareId.value = undefined
    }
    message.success('分享链接已撤销')
  } catch (error: any) {
    shareError.value = error.response?.data?.message || '暂时无法确认撤销结果，请查看分享列表。'
  } finally {
    await refreshShares()
    shareBusy.value = false
  }
}

defineExpose({ openShares })
</script>
