<template>
  <div class="result-container">
    <AttractionPicker v-if="tripPlan" :open="pickerDay !== null" :city="(pickerDay !== null && tripPlan.days[pickerDay]?.city) || tripPlan.city"
      :used-ids="usedPoiIds" @close="pickerDay = null; replacementTarget = undefined" @select="addAttraction" />
    <AttractionReplacementReview :original="replacementOriginal" :candidate="replacementCandidate" @confirm="confirmReplacement" @cancel="replacementCandidate = undefined; replacementTarget = undefined" />
    <!-- 页面头部 -->
    <div class="page-header">
      <a-button class="back-button" size="large" @click="goBack">
        ← {{ returnLabel }}
      </a-button>
      <a-space v-if="tripPlan && !planLoading" class="result-actions" size="middle" wrap>
        <a-button v-if="!readOnlyPlan && !editMode && !quality.assistant_proposal_status" :disabled="saving || activityBusy" @click="toggleEditMode" type="default">
          ✏️ 编辑行程
        </a-button>
        <a-button v-else-if="editMode" @click="saveChanges" type="primary">
          💾 保存修改
        </a-button>
        <a-button v-if="editMode" @click="cancelEdit" type="default">
          ❌ 取消编辑
        </a-button>
        <a-button v-if="!readOnlyPlan && !editMode && !unsaved && historyRecordId && !quality.assistant_proposal_status" @click="shareDialog?.openShares()">🔗 分享</a-button>
        <a-button v-if="!editMode && historyRecordId && !quality.assistant_proposal_status" @click="$router.push(`/trips/${historyRecordId}/operations`)">📋 行程执行</a-button>

        <!-- 导出按钮 -->
        <a-dropdown v-if="!editMode" :disabled="exportBusy" :trigger="['click']">
          <template #overlay>
            <a-menu>
              <a-menu-item key="image" @click="exportAsImage">
                📷 导出为图片
              </a-menu-item>
              <a-menu-item key="pdf" @click="exportAsPDF">
                📄 导出为PDF
              </a-menu-item>
              <a-menu-item key="html" @click="downloadOfflinePlan">
                🌐 导出离线网页（可展开/收起）
              </a-menu-item>
            </a-menu>
          </template>
          <a-button type="default" :loading="exportBusy" :disabled="exportBusy">
            📥 导出行程 <DownOutlined />
          </a-button>
        </a-dropdown>
      </a-space>
    </div>

    <TripShareDialog ref="shareDialog" :history-record-id="historyRecordId" :unsaved="unsaved" @schedule-changed="refreshAccess" />
    <a-alert v-if="tripPlan && !planLoading && !editMode && offlineReminderTrip === historyRecordId"
      class="offline-export-reminder" type="info" show-icon message="行程已更新"
      description="如果已下载旧版离线网页，请重新导出，出行时使用新文件。">
      <template #action>
        <a-button type="primary" size="small" :loading="exportBusy" :disabled="proposalBusy" @click="downloadOfflinePlan">重新导出离线网页</a-button>
      </template>
    </a-alert>

    <div v-if="tripPlan && !planLoading" class="content-wrapper">
      <!-- 侧边导航 -->
      <div class="side-nav">
        <a-menu mode="inline" :selected-keys="[activeSection]" @click="scrollToSection">
          <a-menu-item key="overview">
            <span>📋 行程概览</span>
          </a-menu-item>
          <a-menu-item key="budget" v-if="tripPlan.budget">
            <span>💰 预算明细</span>
          </a-menu-item>
          <a-menu-item key="map">
            <span>📍 景点地图</span>
          </a-menu-item>
          <a-sub-menu key="days" title="📅 每日行程">
            <a-menu-item v-for="(day, index) in tripPlan.days" :key="`day-${index}`">
              第{{ day.day_index + 1 }}天
            </a-menu-item>
          </a-sub-menu>
          <a-menu-item key="weather" v-if="tripPlan.weather_info && tripPlan.weather_info.length > 0">
            <span>🌤️ 天气信息</span>
          </a-menu-item>
        </a-menu>
      </div>

      <!-- 主内容区 -->
      <div class="main-content">
        <div v-if="!quality.assistant_proposal_status && !editMode" class="trip-action-summary">
          <TripToday :plan="tripPlan" :planning="planningInput" :now="now" :selected="activeDays[0]" :editable="canRevise"
            @day="selectTripDay" @full="openFullTrip" @remaining="openRemainingRevision" />
          <TripAttention :plan="tripPlan" :planning="planningInput" :checks="dailyChecks" :unavailable="checksUnavailable"
            :now="now" :editable="canRevise" @locate="locateAttention" @fact="openAttentionFact"
            @revise="item => openRevision(item.day, item.activityId)" />
        </div>
        <div class="result-notices">
          <a-alert v-if="editMode || editNotice || unsaved" type="info" show-icon message="编辑期间预算为上次保存值；保存到服务器后重新计算预算和规则，路线信息仍需确认。" />
          <a-alert v-if="quality.assistant_proposal_status === 'pending'" type="info" show-icon
            :message="`待确认的助手改排方案；原行程 #${quality.revision_parent?.record_id} 尚未更新。`"
            :description="proposalQualityMessage" />
          <a-alert v-else-if="quality.assistant_proposal_status === 'confirmed'" type="success" show-icon
            :message="`方案已确认，原行程 #${quality.applied_to} 已更新。`" />
          <a-alert v-else-if="quality.assistant_proposal_status === 'discarded'" type="info" show-icon message="方案已放弃，原行程未改变。" />
          <ProposalReviewPanel v-if="quality.assistant_proposal_status === 'pending'" :details="proposalDetails" :details-error="proposalDetailsError" :confirm-error="proposalConfirmError" :changes="proposalChanges" :busy="proposalBusy" :zone="zone" @refresh="loadProposalDetails" />
          <a-alert v-else-if="quality.outcome === 'draft'" type="warning" show-icon message="未完成草稿：以下要求尚未满足，不能视为完整可执行行程。" />
          <p v-for="check in countChecks" :key="check.scope" class="count-summary" data-testid="attraction-count-check">
            {{ check.label }}{{ check.mode === 'exact' ? '指定' : '最多' }} {{ check.target_count }} 个景点，实际 {{ check.actual_count }} 个。
            <strong v-if="!check.met">要求未满足，请检查冲突后调整。</strong>
          </p>
          <a-alert v-for="notice in tripPlan.enrichment_notices || []" :key="notice" type="info" :message="notice" />
          <a-alert v-if="quality.completion_policy === 'unassessed'" type="info" message="历史结果尚未按新的完成标准评估。" />
          <a-alert v-for="(issue, index) in (quality.issues || []).filter((i: any) => i.blocking)" :key="`issue-${index}`"
            type="error" show-icon :message="issue.reason" :description="issue.action" />
          <a-space v-if="!readOnlyPlan && quality.assistant_confirmation_required">
            <a-button type="primary" :loading="proposalBusy" :disabled="!proposalDetails || proposalDetails.stale || !!proposalDetailsError" @click="confirmAssistant">确认应用到原行程</a-button>
            <a-button v-if="proposalDetails?.stale" @click="openOriginalTrip">返回原行程重新预览</a-button>
            <a-button :disabled="proposalBusy" @click="discardAssistant">放弃方案</a-button>
          </a-space>
          <a-button v-else-if="!readOnlyPlan && !unsaved && !editMode && quality.revision_parent?.record_id" @click="applyRevisionDraft">确认将此草稿应用到原行程（原行程将更新）</a-button>
          <a-alert v-if="quality.policy_version" :type="quality.rules_passed ? 'info' : 'warning'" show-icon
            :message="quality.rules_passed ? '已通过生成时的规则检查；规则或输入变化后应重新核验，开放与预约等事实仍需核实' : '部分旅行要求尚未满足，请检查下方说明并调整行程'" />
          <a-alert v-for="check in quality.day_checks || []" :key="`check-${check.day_index}`" type="info"
            :message="dayCheckMessage(check)" />
          <a-alert v-if="quality.repairs?.length" type="info" :message="`已调整 ${quality.repairs.length} 处候选安排；请检查省略的活动、餐饮缺口及必去要求是否满足。`" />
          <a-alert v-for="target in unmetAttractionTargets" :key="`attraction-target-${target.day_index}`"
            data-testid="attraction-target-unmet" type="warning" show-icon
            :message="`第${target.day_index + 1}天要求${target.target_count}个景点，实际安排${target.actual_count}个，数量目标尚未满足`"
            description="请补充可用景点或调整每日时间后重新规划；当前行程仍可查看和编辑。" />
          <a-alert v-for="change in visibleAttractionAdjustments" :key="`attraction-count-${change.day_index}`"
            data-testid="attraction-count-adjustment" type="warning" show-icon
            :message="`第${change.day_index + 1}天的景点由${change.before_count}个减少为${change.after_count}个，原数量未保留`"
            description="如需保留原数量，请调整每日时间或景点选择后重新核验。" />
          <a-alert v-if="unsaved" type="warning" show-icon message="当前修改尚未保存到服务器，请重新保存或从历史记录加载。" />
          <a-alert v-if="quality.degraded_days?.length" type="warning" show-icon
            :message="`第 ${quality.degraded_days.map((d: number) => d + 1).join('、')} 天使用规则兜底，请核对安排`" />
          <a-alert v-if="quality.data_gaps?.length" type="info" show-icon
            :message="factGapMessage" />
          <a-alert v-if="needsTransportArrivalBuffer" data-testid="transport-predeparture-warning" type="warning" show-icon
            message="跨城交通到站提前量待核实" description="尚未核实进站、安检和检票所需提前量；请按班次要求提前到站并调整出发时间或住宿。" />
          <section v-if="quality.unmet_meals?.length" data-testid="unmet-meals" aria-label="未安排的餐饮候选">
            <a-alert v-for="(meal, index) in quality.unmet_meals" :key="meal.activity_id || `${meal.day_index}-${meal.type}-${index}`" type="warning" show-icon
              :message="unmetMealTitle(meal)" :description="unmetMealDescription(meal)" />
          </section>
          <a-alert v-for="warning in (quality.warnings || []).filter((w: string) => !(quality.issues || []).some((i: any) => i.blocking && i.reason === w))" :key="warning" type="warning" :message="warning" />
        </div>
        <!-- 顶部信息区:左侧概览+预算,右侧地图 -->
        <div class="top-info-section" :class="{ compact: mapUnavailable }">
          <!-- 左侧:行程概览和预算明细 -->
          <div class="left-info">
            <!-- 行程概览 -->
            <a-card id="overview" :title="`${tripPlan.city}旅行计划`" :bordered="false" class="overview-card">
              <template #extra>
                <span class="overview-days">{{ tripPlan.days.length }} 天行程</span>
              </template>
              <div class="overview-content">
                <div class="info-item">
                  <span class="info-label">📅 日期</span>
                  <span class="info-value">{{ tripPlan.start_date }} 至 {{ tripPlan.end_date }}</span>
                </div>
                <!-- 行程统计 -->
                <div class="overview-stats">
                  <div class="stat-box">
                    <div class="stat-num">{{ tripPlan.days.length }}</div>
                    <div class="stat-label">天行程</div>
                  </div>
                  <div class="stat-box">
                    <div class="stat-num">{{ totalAttractions }}</div>
                    <div class="stat-label">个景点</div>
                  </div>
                  <div class="stat-box">
                    <div class="stat-num">¥{{ formatMoney(tripPlan.budget?.total || 0) }}</div>
                    <div class="stat-label">预估总预算</div>
                  </div>
                </div>
                <div class="info-item">
                  <span class="info-label">💡 旅行建议</span>
                  <span class="info-value">{{ tripPlan.overall_suggestions }}</span>
                </div>
              </div>
            </a-card>

            <!-- 预算明细 -->
            <a-card id="budget" v-if="tripPlan.budget" title="💰 预算估算（含费用预留，非实时报价）" :bordered="false" class="budget-card">
              <div class="budget-grid">
                <div class="budget-item">
                  <div class="budget-label">景点门票</div>
                  <div class="budget-value">¥{{ formatMoney(tripPlan.budget.total_attractions) }}</div>
                </div>
                <div class="budget-item">
                  <div class="budget-label">酒店住宿</div>
                  <div class="budget-value">¥{{ formatMoney(tripPlan.budget.total_hotels) }}</div>
                </div>
                <div class="budget-item">
                  <div class="budget-label">餐饮费用</div>
                  <div class="budget-value">¥{{ formatMoney(tripPlan.budget.total_meals) }}</div>
                </div>
                <div class="budget-item">
                  <div class="budget-label">交通费用</div>
                  <div class="budget-value">¥{{ formatMoney(tripPlan.budget.total_transportation) }}</div>
                </div>
              </div>
              <p v-for="note in tripPlan.budget.assumptions || []" :key="note" class="budget-note">{{ note }}</p>
              <a-alert v-if="budgetDifferenceCents != null" :type="budgetDifferenceCents >= 0 ? 'success' : 'warning'" show-icon
                :message="`${budgetDifferenceCents >= 0 ? '预算内，距离上限还剩' : '预计超出预算'} ¥${(Math.abs(budgetDifferenceCents) / 100).toFixed(2)}`" />
              <div class="budget-total">
                <span class="total-label">预估总费用</span>
                <span class="total-value">¥{{ formatMoney(tripPlan.budget.total) }}</span>
              </div>
            </a-card>
          </div>

          <!-- 右侧:地图 -->
          <div class="right-map">
            <a-card id="map" title="📍 景点地图" :bordered="false" class="map-card">
              <div v-if="!mapUnavailable" class="walk-controls">
                <div class="walk-actions">
                  <select v-if="tripPlan.days.length > 1" :value="mapDay" aria-label="步行路线日期"
                    @change="selectTripDay(Number(($event.target as HTMLSelectElement).value))">
                    <option v-for="(day, index) in tripPlan.days" :key="day.date" :value="index">第 {{ index + 1 }} 天 · {{ day.date }}</option>
                  </select>
                  <a-button v-if="!walk.length && !walking" type="primary" size="small" :disabled="!canWalk" @click="showWalk">查看步行路线</a-button>
                  <a-button v-else size="small" @click="resetWalk">{{ walking ? '取消查询' : '全部景点' }}</a-button>
                  <strong v-if="walk.length">高德步行 · {{ distance }} 公里 · {{ minutes }} 分钟</strong>
                </div>
                <div role="status">
                  <template v-if="walkError">{{ walkError }}</template>
                  <template v-else-if="walking">正在逐段核对步行路线…</template>
                  <template v-else-if="walk.length">{{ stops.map(stop => stop.name).join(' → ') }}</template>
                  <template v-else-if="editMode">结束编辑后可查询步行路线。</template>
                  <template v-else-if="!canWalk">当天需至少两个位置明确的景点。</template>
                  <template v-else>按当天景点顺序查询 {{ stops.length - 1 }} 段步行路线，不含餐宿接驳。</template>
                </div>
              </div>
              <div id="amap-container"><span v-if="mapUnavailable" role="status">地图暂不可用，仍可查看、编辑和导出行程。</span></div>
            </a-card>
          </div>
        </div>

        <!-- 每日行程:可折叠 -->
        <a-card title="📅 每日行程" :bordered="false" class="days-card">
          <a-collapse :activeKey="activeDays" @update:activeKey="updateDays" :accordion="!showAllDays">
            <a-collapse-panel
              v-for="(day, index) in tripPlan.days"
              :key="index"
              :id="`day-${index}`"
              :force-render="true"
            >
              <template #header>
                <div class="day-header">
                  <span class="day-title">第{{ day.day_index + 1 }}天</span>
                  <a-space>
                    <span class="day-date">{{ day.date }}</span>
                    <a-button
                      v-if="canRevise"
                      size="small"
                      type="dashed"
                      @click.stop="openRevision(day.day_index)"
                    >✨ AI 重新安排</a-button>
                  </a-space>
                </div>
              </template>

              <!-- 行程基本信息 -->
              <div class="day-info">
                <div class="info-row" v-if="day.theme">
                  <span class="label">🎨 当日主题:</span>
                  <span class="value">{{ day.theme }}</span>
                </div>
                <div class="info-row">
                  <span class="label">📝 行程描述:</span>
                  <span class="value">{{ day.description }}</span>
                </div>
                <div class="info-row">
                  <span class="label">🚗 交通方式:</span>
                  <span class="value">{{ day.transportation }}</span>
                </div>
                <div class="info-row">
                  <span class="label">🏨 住宿:</span>
                  <span class="value">{{ day.accommodation }}</span>
                </div>
              </div>
              <a-space v-if="day.activities?.length" wrap class="activity-tags"><a-tag v-for="activity in day.activities" :key="activity" color="purple">{{ activity }}</a-tag></a-space>
              <ActivityTimeline :day="day" :planning="planningInput || tripPlan.planning_input" :editable="canRevise" :busy="activityBusy"
                @locate="locateActivity" @state="changeActivityState" @revise="activity => openRevision(day.day_index, activity)" />

              <a-card v-if="quality.day_checks?.find((c: any) => c.day_index === day.day_index)?.routes?.length" size="small" class="route-card" title="景点间交通（高德路线参考）">
                <p v-for="leg in quality.day_checks.find((c: any) => c.day_index === day.day_index).routes" :key="leg.from + leg.to">
                  {{ leg.from }} → {{ leg.to }}（{{ leg.route_type === 'walking' ? '步行' : leg.route_type === 'driving' ? '驾车' : '公共交通' }}）：{{ leg.minutes == null ? '暂未取得路线，请在地图中确认' : `${leg.minutes} 分钟 / ${formatDistance(leg.distance_km)}` }}
                  <span v-if="leg.walking_km != null">，其中步行 {{ formatDistance(leg.walking_km) }}</span>
                </p>
                <p class="route-total">{{ routeTotalMessage(day.day_index) }}</p>
              </a-card>
              <!-- 景点安排 -->
              <a-divider orientation="left">🎯 景点安排</a-divider>
              <a-button v-if="editMode" type="dashed" @click="pickerDay = index">＋ 添加景点</a-button>
              <a-list
                :data-source="day.attractions"
                :grid="{ gutter: 16, column: 2 }"
              >
                <template #renderItem="{ item, index }">
                  <a-list-item>
                    <a-card :title="item.name" size="small" class="attraction-card">
                      <!-- 编辑模式下的操作按钮 -->
                      <template #extra v-if="editMode">
                        <a-space>
                          <a-button
                            size="small"
                            @click="moveAttraction(day.day_index, index, 'up')"
                            :disabled="index === 0"
                          >
                            ↑
                          </a-button>
                          <a-button
                            size="small"
                            @click="moveAttraction(day.day_index, index, 'down')"
                            :disabled="index === day.attractions.length - 1"
                          >
                            ↓
                          </a-button>
                          <a-button
                            size="small"
                            danger
                            @click="deleteAttraction(day.day_index, index)"
                          >
                            🗑️
                          </a-button>
                        </a-space>
                      </template>

                      <!-- 景点图片 -->
                      <div class="attraction-image-wrapper">
                        <img
                          :src="getAttractionImage(item, index, day.city || tripPlan.city)"
                          :alt="item.name"
                          class="attraction-image"
                          loading="lazy"
                          @error="handleImageError"
                        />
                        <div class="attraction-badge">
                          <span class="badge-number">{{ index + 1 }}</span>
                        </div>
                        <div v-if="item.ticket_price" class="price-tag">
                          估算 ¥{{ item.ticket_price }}
                        </div>
                      </div>

                      <!-- 编辑模式下可编辑的字段 -->
                      <div v-if="editMode">
                        <p><strong>地址:</strong></p>
                        <a-input v-model:value="item.address" size="small" style="margin-bottom: 8px" />

                        <p><strong>游览时长(分钟):</strong></p>
                        <a-input-number v-model:value="item.visit_duration" :min="10" :max="480" size="small" style="width: 100%; margin-bottom: 8px" />

                        <p><strong>描述:</strong></p>
                        <a-textarea v-model:value="item.description" :rows="2" size="small" style="margin-bottom: 8px" />
                      </div>

                      <!-- 查看模式 -->
                      <div v-else>
                        <p v-if="item.requested_names?.length"><strong>必去要求:</strong> {{ item.requested_names.join('、') }}（已匹配此景点）</p>
                        <p><strong>地址:</strong> {{ item.address }}</p>
                        <p><strong>游览时长:</strong> {{ item.visit_duration }}分钟</p>
                        <p><strong>开放时间:</strong> {{ item.opening_hours ? item.opening_hours + "（高德参考，出行日请确认）" : "暂无可靠数据，请查景区公告" }}</p>
                        <p><strong>预约:</strong> 请通过景区官方渠道确认是否需要预约及剩余名额</p>
                        <p><strong>描述:</strong> <span class="attraction-desc">{{ item.description }}</span></p>
                        <p v-if="item.rating"><strong>评分:</strong> {{ item.rating }}⭐</p>
                      </div>
                    </a-card>
                  </a-list-item>
                </template>
              </a-list>

              <!-- 酒店推荐 -->
              <a-divider v-if="day.hotel" orientation="left">🏨 住宿推荐</a-divider>
              <a-card v-if="day.hotel" size="small" class="hotel-card">
                <template #title>
                  <span class="hotel-title">{{ day.hotel.name }}</span>
                </template>
                <a-descriptions :column="2" size="small">
                  <a-descriptions-item label="地址">{{ day.hotel.address }}</a-descriptions-item>
                  <a-descriptions-item label="类型">{{ day.hotel.type }}</a-descriptions-item>
                  <a-descriptions-item label="价格范围">{{ day.hotel.price_range }}</a-descriptions-item>
                  <a-descriptions-item label="评分">{{ day.hotel.rating }}⭐</a-descriptions-item>
                  <a-descriptions-item label="距离" :span="2">{{ day.hotel.distance }}</a-descriptions-item>
                </a-descriptions>
              </a-card>

              <!-- 餐饮安排 -->
              <a-divider orientation="left">🍽️ 餐饮安排</a-divider>
              <a-descriptions :column="1" bordered size="small">
                <a-descriptions-item
                  v-for="meal in day.meals"
                  :key="meal.type"
                  :label="getMealLabel(meal.type)"
                >
                  {{ meal.name }}
                  <span v-if="meal.description"> - {{ meal.description }}</span>
                  <div v-if="meal.address">📍 {{ meal.address }}</div>
                  <div>{{ meal.opening_hours ? `营业时间：${meal.opening_hours}（出行前确认）` : '营业时间暂无可靠数据' }}</div>
                </a-descriptions-item>
              </a-descriptions>
            </a-collapse-panel>
          </a-collapse>
        </a-card>

        <a-alert
          v-if="tripPlan.weather_notice"
          class="weather-notice"
          type="warning"
          show-icon
          :message="tripPlan.weather_notice"
        />
        <a-card id="weather" v-if="tripPlan.weather_info && tripPlan.weather_info.length > 0" title="🌤️ 天气信息" class="weather-section" :bordered="false">
        <a-list
          :data-source="tripPlan.weather_info"
          :grid="{ gutter: 16, column: 3 }"
        >
          <template #renderItem="{ item }">
            <a-list-item>
              <a-card size="small" class="weather-card">
                <div class="weather-date">{{ item.date }}</div>
                <div class="weather-info-row">
                  <span class="weather-icon">☀️</span>
                  <div>
                    <div class="weather-label">白天</div>
                    <div class="weather-value">{{ item.day_weather }} {{ item.day_temp == null ? '温度未知' : `${item.day_temp}°C` }}</div>
                  </div>
                </div>
                <div class="weather-info-row">
                  <span class="weather-icon">🌙</span>
                  <div>
                    <div class="weather-label">夜间</div>
                    <div class="weather-value">{{ item.night_weather }} {{ item.night_temp == null ? '温度未知' : `${item.night_temp}°C` }}</div>
                  </div>
                </div>
                <div class="weather-wind">
                  💨 {{ item.wind_direction }} {{ item.wind_power }}
                </div>
              </a-card>
            </a-list-item>
          </template>
        </a-list>
        </a-card>
      </div>
    </div>

    <a-empty v-else-if="!planLoading" class="result-empty" :description="planError || '没有找到旅行计划数据'">
      <template #image>
        <div style="font-size: 80px;">🗺️</div>
      </template>
      <template #description>
        <span>{{ planError || '暂无旅行计划数据，请先创建行程' }}</span>
      </template>
      <a-button type="primary" @click="goBack">{{ returnLabel }}</a-button>
    </a-empty>

    <a-modal
      v-model:open="revisionOpen"
      title="生成受限改排提案"
      :confirm-loading="revisionLoading"
      ok-text="生成差异提案"
      cancel-text="返回行程"
      @ok="submitRevision"
    >
      <a-alert
        type="info"
        show-icon
        message="在明确的范围内调整，保留锁定与已完成安排。确认提案后才会更新原行程。"
        style="margin-bottom: 16px"
      />
      <RevisionScopeEditor v-if="revisionOpen && tripPlan && revisionDayIndex !== null" ref="scopeEditor" :plan="tripPlan"
        :day-index="revisionDayIndex" :initial="revisionInitialScope" :zone="zone" @change="revisionScope = $event" />
      <a-textarea
        v-model:value="revisionInstruction"
        :rows="4"
        :maxlength="500"
        show-count
        placeholder="例如：下雨，改为室内博物馆并减少步行"
      />
    </a-modal>

    <!-- 回到顶部按钮 -->
    <a-back-top :visibility-height="300">
      <div class="back-top-button">
        ↑
      </div>
    </a-back-top>
  </div>
</template>

<script setup lang="ts">
import { Alert as AAlert, BackTop as ABackTop, Button as AButton, Card as ACard, Collapse as ACollapse, CollapsePanel as ACollapsePanel, Descriptions as ADescriptions, DescriptionsItem as ADescriptionsItem, Divider as ADivider, Dropdown as ADropdown, Empty as AEmpty, Input as AInput, InputNumber as AInputNumber, List as AList, ListItem as AListItem, Menu as AMenu, MenuItem as AMenuItem, Modal as AModal, Space as ASpace, SubMenu as ASubMenu, Tag as ATag, Textarea as ATextarea, message } from 'ant-design-vue'

import { ref, onMounted, onBeforeUnmount, nextTick, computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { DownOutlined } from '@ant-design/icons-vue'
import { useAssistantProposal } from '@/composables/useAssistantProposal'
import { useAttractionPhotos } from '@/composables/useAttractionPhotos'
import { useTripMap } from '@/composables/useTripMap'
import { isAuthenticated } from '@/services/auth'
import AttractionPicker from '@/components/trip/AttractionPicker.vue'
import AttractionReplacementReview from '@/components/trip/AttractionReplacementReview.vue'
import TripShareDialog from '@/components/trip/TripShareDialog.vue'
import { useTripDayNavigation } from '@/composables/useTripDayNavigation'
import { useActivityReplacement } from '@/composables/useActivityReplacement'
import { useTripRevision } from '@/composables/useTripRevision'
import ProposalReviewPanel from '@/components/trip/ProposalReviewPanel.vue'
import ActivityTimeline from '@/components/trip/ActivityTimeline.vue'
import RevisionScopeEditor from '@/components/trip/RevisionScopeEditor.vue'
import TripAttention from '@/components/trip/TripAttention.vue'
import TripToday from '@/components/trip/TripToday.vue'
import { useTripExport } from '@/composables/useTripExport'
import { refreshScheduleValidity } from '@/utils/scheduleValidity'
import { tripDate, tripZone } from '@/utils/tripDay'
import type { FactGap } from '@/utils/factChecklist'
import type { TripPlan, PlanningInput, TimelineItem, DailyTripCheck, AssistantConfirmation } from '@/types'
import api, { updateHistory, fetchHistoryDetail, tripOperations, tripPlanning, clearTripCache } from '@/services/api'

const router = useRouter()
const route = useRoute()
const readOnlyPlan = computed(() => Boolean(route.params.id))
const returnLabel = computed(() => readOnlyPlan.value ? '返回执行工作台' : route.query.from === 'history' ? '返回我的行程' : '返回首页')
const tripPlan = ref<TripPlan | null>(null)
const budgetDifferenceCents = computed(() => {
  const plan = tripPlan.value
  if (!plan?.budget) return null
  const limit = plan.planning_input?.budget_cents ??
    (plan.budget.limit_total == null ? null : Math.round(plan.budget.limit_total * 100))
  return limit == null ? null : limit - Math.round(plan.budget.total * 100)
})
const planLoading = ref(true)
const planError = ref('')
const recordVersion = ref(Number(sessionStorage.getItem('tripPlanVersion') || 1))
const offlineReminderTrip = ref<number>()
const unsaved = ref(!readOnlyPlan.value && sessionStorage.getItem('tripUnsaved') === 'true')
const planningInput = ref<PlanningInput>()
const zone = computed(() => tripZone(planningInput.value || tripPlan.value?.planning_input))
const now = ref(Date.now())
let tripClock: ReturnType<typeof setInterval>
onMounted(() => { tripClock = setInterval(() => { now.value = Date.now() }, 15_000) })
onBeforeUnmount(() => clearInterval(tripClock))
const dailyChecks = ref<DailyTripCheck[]>([])
const checksUnavailable = ref(false)
const historyRecordId = ref(0)
// A focus refresh can span a preview and a return to the same original record.
let refreshGeneration = 0
let disposed = false
watch(historyRecordId, () => {
  refreshGeneration++
  planningInput.value = undefined
  dailyChecks.value = []
  checksUnavailable.value = false
}, { flush: 'sync' })

function guardRead() {
  const generation = refreshGeneration, version = recordVersion.value
  return () => generation === refreshGeneration && version === recordVersion.value
}

async function loadDailyChecks() {
  const current = guardRead()
  const id = historyRecordId.value
  dailyChecks.value = []
  checksUnavailable.value = false
  if (!id || !isAuthenticated() || quality.value.assistant_proposal_status) return
  try {
    const checks = await tripOperations.dailyChecks(id)
    if (current() && Array.isArray(checks)) dailyChecks.value = checks
  } catch (error) {
    if (current()) checksUnavailable.value = true
  }
}
const planningRevision = ref(0)
const activityBusy = ref(false)
async function loadPlanningInput() {
  if (readOnlyPlan.value || !historyRecordId.value || quality.value.assistant_proposal_status || !isAuthenticated()) return
  const current = guardRead()
  try {
    const data = await tripPlanning.get(historyRecordId.value)
    // Only the response containing the displayed plan can advance its If-Match version.
    if (!current() || editMode.value || unsaved.value) return
    if (data.trip_version !== recordVersion.value) {
      planningInput.value = undefined
      message.warning('行程版本已变化，请重新打开后再改排。')
      return
    }
    planningInput.value = data.planning_input
    planningRevision.value = data.planning_revision
  } catch (error) {
    if (!current()) return
    planningInput.value = undefined
    revokeAccess(error)
  }
}

function revokeAccess(e: any) {
  if (![401, 403, 404].includes(e?.response?.status)) return
  clearTripCache(historyRecordId.value)
  historyRecordId.value = 0
  tripPlan.value = null
  proposalDetails.value = null
  planError.value = '行程不存在或访问权限已变化，请返回后重新打开。'
}

async function changeActivityState(activityId: string, state: { locked?: boolean; completed?: boolean; lock_mode?: string }) {
  if (!canRevise.value || activityBusy.value) return
  const id = historyRecordId.value, version = recordVersion.value
  activityBusy.value = true
  try {
    const data = await tripPlanning.activityState(id, activityId, planningRevision.value, version, state)
    if (id !== historyRecordId.value || version !== recordVersion.value) return
    refreshGeneration++
    planningInput.value = data.planning_input
    planningRevision.value = data.planning_revision
    recordVersion.value = data.trip_version
    if (data.plan) {
      tripPlan.value = data.plan
      sessionStorage.setItem('tripPlan', JSON.stringify(data.plan))
    }
    sessionStorage.setItem('tripPlanVersion', String(data.trip_version))
    message.success('活动状态已保存，旧提案将重新校验')
  } catch (e: any) {
    if (id !== historyRecordId.value || version !== recordVersion.value) return
    revokeAccess(e)
    message.error(e?.response?.status === 409 ? '行程或约束已变化，请重新加载后操作。' : e?.response?.data?.message || '活动状态保存失败')
  } finally {
    activityBusy.value = false
  }
}
function locateActivity(item: TimelineItem) { if (!item.location) return; focusLocation(item.location, item.title); document.getElementById('map')?.scrollIntoView({ behavior: 'smooth', block: 'center' }) }
async function refreshAccess() {
  const id = historyRecordId.value
  if (document.visibilityState !== 'visible' || !id) return
  const request = ++refreshGeneration
  try {
    if (readOnlyPlan.value) {
      const workspace = await tripOperations.workspace(id)
      if (request !== refreshGeneration) return
      tripPlan.value = workspace.plan
      quality.value = workspace.quality || {}
      recordVersion.value = workspace.version
    } else {
      const detail = await fetchHistoryDetail(id)
      if (request !== refreshGeneration) return
      if (editMode.value || unsaved.value) {
        if (detail.data?.version !== recordVersion.value) message.warning('其他页面已修改行程，本地编辑已保留。请核对后从历史记录重新打开。')
        return
      }
      if (detail.success && detail.data && detail.data.version >= recordVersion.value) {
        tripPlan.value = detail.data.plan
        acceptVersion(detail.data)
        sessionStorage.setItem('tripPlan', JSON.stringify(tripPlan.value))
      }
      await Promise.all([loadPlanningInput(), loadProposalDetails()])
    }
    if (request === refreshGeneration) await loadDailyChecks()
  } catch (error) {
    if (request === refreshGeneration) revokeAccess(error)
  }
}
onMounted(() => { window.addEventListener('focus', refreshAccess); document.addEventListener('visibilitychange', refreshAccess) })
onBeforeUnmount(() => {
  disposed = true
  historyRecordId.value = 0
  window.removeEventListener('focus', refreshAccess)
  document.removeEventListener('visibilitychange', refreshAccess)
})
async function applyRevisionDraft() {
  const draft = tripPlan.value, parent = quality.value.revision_parent
  const id = historyRecordId.value, version = recordVersion.value
  if (!id || !draft || !parent) return
  try {
    const { data } = await api.post(`/api/history/${id}/apply-draft`, {}, { headers: { 'If-Match': String(version) } })
    if (historyRecordId.value !== id || recordVersion.value !== version) return
    const appliedQuality = { ...quality.value }
    delete appliedQuality.revision_parent
    await acceptConfirmedRevision({ id: data.id, version: parent.version + 1, data: draft, quality: appliedQuality, message: data.message })
  } catch (e: any) {
    if (historyRecordId.value !== id || recordVersion.value !== version) return
    message.error(e.response?.data?.message || e.response?.data?.detail || '应用失败，请重新打开原行程确认版本')
  }
}
const quality = ref(JSON.parse(sessionStorage.getItem('tripQuality') || '{}'))
const countChecks = computed(() => (quality.value.attraction_count_checks || []).map((check: {
  scope: string; mode: string; target_count: number; actual_count: number; met: boolean
}) => ({ ...check, label: check.scope === 'trip' ? '全程' : '第 ' + (Number(check.scope.split(':')[1]) + 1) + ' 天' })))
const unmetAttractionTargets = computed(() => (quality.value.attraction_targets || []).filter((target: any) => target.met === false))
const visibleAttractionAdjustments = computed(() => (quality.value.attraction_adjustments || []).filter((change: any) =>
  !unmetAttractionTargets.value.some((target: any) => target.day_index === change.day_index)))
const proposalQualityMessage = computed(() => ({
  complete: '已通过现有质量检查；开放与预约信息仍需出行前核实。',
  degraded: '规划使用了降级结果，请先检查页面上的原因与缺口。',
  draft: '仍有未满足的要求，请先查看问题说明。'
}[quality.value.validated_outcome as 'complete' | 'degraded' | 'draft'] || '请检查方案及质量说明。'))
const factGapMessage = computed(() => {
  const gaps: string[] = quality.value.data_gaps || []
  const notes: string[] = []
  if (gaps.some(gap => gap.startsWith('reservation_unverified'))) notes.push('预约要求及余票请通过景区官方渠道确认')
  if (gaps.some(gap => gap.split(':')[0] === 'schedule_unknown_or_stale')) notes.push('部分日期的旧时间轴缺失或已过期，请重新核验或改排')
  if (gaps.some(gap => gap.startsWith('opening_') || gap.startsWith('meal_opening_'))) notes.push('部分景点或餐厅的出行日开放时间待核实，请在工作台补充来源及有效期')
  if (gaps.includes('route_duration_unavailable_fallback_to_straight_line')) notes.push('部分景点间路线查询失败，详见每日交通')
  if (gaps.some(gap => gap.startsWith('meal_candidate_unassigned:'))) notes.push('部分餐饮候选未能安排，用餐仍有缺口，请就近用餐并重新核验')
  if (gaps.some(gap => gap.startsWith('route_fact_expired_or_unobserved'))) notes.push('部分路线证据已过期或缺少观测时间，请重新核验')
  if (gaps.includes('hotel_and_meal_routes_unverified')) notes.push('酒店或餐厅接驳路线仍待核实，请补充准确地点并重新核验')
  if (gaps.includes('in_attraction_walking_unknown')) notes.push('景区内部步行距离尚无可靠数据')
  if (gaps.includes('meal_pois_unavailable')) notes.push('部分用餐尚无可信餐厅，可补充餐厅或在工作台确认自理用餐')
  if (gaps.some(gap => gap.split(':')[0] === 'arrival_endpoint_unknown')) notes.push('抵达地点尚未确认，请补充实际到达车站、机场或其他地点后重新核验首段接驳')
  if (gaps.some(gap => gap.split(':')[0] === 'departure_endpoint_unknown')) notes.push('离开地点尚未确认，请补充实际离开车站、机场或其他地点后重新核验末段接驳')
  if (gaps.some(gap => gap.split(':')[0] === 'start_endpoint_unknown')) notes.push('当天出发地点尚未确认，请补充酒店或其他实际出发地点后重新核验首段接驳')
  if (!notes.length) notes.push('部分行程事实仍待核实，请在工作台查看对应活动和来源')
  return notes.join('；') + '。'
})
const needsTransportArrivalBuffer = computed(() => {
  if ((quality.value.data_gaps || []).some((gap: string) => gap.startsWith('transport_predeparture_buffer_unverified:'))) return true
  const input = planningInput.value || tripPlan.value?.planning_input
  if (!input) return false
  const cities = new Set([...(input.city_segments || []).map(segment => segment.city.trim()), ...(tripPlan.value?.days || []).map(day => day.city?.trim())].filter(Boolean))
  // The current planning contract has no validated station/security/check-in
  // buffer. A saved legacy plan must not imply that reaching a station exactly
  // at the service start time is sufficient, even when its quality predates gaps.
  return (input.commitments || []).some(commitment => {
    if (!['transport', 'train', 'flight'].includes(String(commitment.category)) || (commitment.status != null && commitment.status !== 'confirmed')) return false
    const origin = commitment.origin_city?.trim(), destination = commitment.destination_city?.trim()
    return origin && destination ? origin !== destination : cities.size > 1
  })
})
function unmetMealTitle(meal: { day_index: number; type: string; title?: string }) {
  const date = tripPlan.value?.days.find(day => day.day_index === meal.day_index)?.date
  return `第 ${meal.day_index + 1} 天${date ? `（${date}）` : ''} · ${getMealLabel(meal.type)} · ${meal.title || '餐饮候选'}：未安排`
}
function unmetMealDescription(meal: { reason?: string; action?: string }) {
  const reason = meal.reason === 'restaurant_candidate_does_not_fit_time_and_routes' ? '该餐厅无法同时满足用餐时间与接驳路线。' : meal.reason && /[\u3400-\u9fff]/.test(meal.reason) ? meal.reason : '餐饮候选无法纳入当前安排。'
  return `${reason} ${meal.action || '该餐厅未安排，需就近用餐并重新核验'}`
}
const acceptVersion = (response: any) => {
  recordVersion.value = response.version
  quality.value = response.quality || {}
  if (readOnlyPlan.value) return
  sessionStorage.setItem('tripPlanVersion', String(response.version))
  sessionStorage.setItem('tripQuality', JSON.stringify(quality.value))
}
const editMode = ref(false)
const saving = ref(false)
const canRevise = computed(() => !unsaved.value && !readOnlyPlan.value && !!historyRecordId.value && !!planningInput.value && !editMode.value && !quality.value.assistant_proposal_status)
const originalQuality = ref<any>(null)
const editNotice = ref(false)
const invalidateChecks = () => {
  editNotice.value = true
  quality.value = { data_gaps: ['user_edited_plan_not_externally_verified'] }
}
watch(tripPlan, () => { if (editMode.value) invalidateChecks() }, { deep: true, flush: 'sync' })
const { exportBusy, exportAsHTML, exportAsImage, exportAsPDF } = useTripExport(tripPlan, async requireSavedVersion => {
  if (!tripPlan.value) return 'draft'
  if (historyRecordId.value && !isAuthenticated()) throw new Error('请重新登录并核对行程权限后导出')
  let verifiedVersion: number | undefined
  if (historyRecordId.value && isAuthenticated()) {
    const current = guardRead()
    const detail = readOnlyPlan.value
      ? tripOperations.workspace(historyRecordId.value)
      : fetchHistoryDetail(historyRecordId.value).then(response => response.data)
    const data = await detail.catch((error: any) => {
      if (current() && [401, 403, 404].includes(error?.response?.status)) {
        revokeAccess(error)
        throw new Error('行程权限已变化，无法导出')
      }
      return undefined
    })
    if (!current()) throw new Error('当前行程已切换或刷新，请重新导出')
    // Editing can begin while the export permission check is in flight.
    if (editMode.value) throw new Error('正在编辑行程，请完成编辑后重新导出')
    if (data && !unsaved.value) {
      tripPlan.value = data.plan
      acceptVersion(data)
      if (!readOnlyPlan.value) sessionStorage.setItem('tripPlan', JSON.stringify(data.plan))
      if (Number.isSafeInteger(data.version) && data.version > 0) verifiedVersion = data.version
    } else {
      if (tripPlan.value) refreshScheduleValidity(tripPlan.value, true)
      if (!data && !requireSavedVersion) message.warning('暂时无法复核当前版本，导出将标记为待重新核验')
    }
  }
  if (tripPlan.value) refreshScheduleValidity(tripPlan.value)
  if (!historyRecordId.value || unsaved.value) return 'draft'
  if (quality.value.assistant_proposal_status || quality.value.revision_parent?.record_id) return 'proposal'
  return verifiedVersion ?? 'unverified'
})
async function downloadOfflinePlan() {
  const tripId = historyRecordId.value
  const isReplacement = offlineReminderTrip.value === tripId
  if (await exportAsHTML(isReplacement) && isReplacement && offlineReminderTrip.value === tripId) {
    offlineReminderTrip.value = undefined
  }
}
const originalPlan = ref<TripPlan | null>(null)
const { loadAttractionPhotos, getAttractionImage, handleImageError } = useAttractionPhotos(tripPlan)
const {
  activeSection, activeDays, showAllDays, updateDays, selectTripDay, openFullTrip, locateAttention, scrollToSection,
} = useTripDayNavigation(tripPlan)
function openAttentionFact(item: { day: number; fact?: FactGap }) {
  if (!item.fact) return
  void router.push({ path: '/trips/' + historyRecordId.value + '/operations',
    query: { day: item.day, fact: item.fact.kind, poi: item.fact.poiId, commitment: item.fact.commitmentId } })
}
function openInitialTripDay() {
  const requested = typeof route.query.day === 'string' ? Number(route.query.day) : -1
  const today = tripDate(now.value, zone.value)
  const found = tripPlan.value?.days.find(day => day.day_index === requested) ||
    tripPlan.value?.days.find(day => day.date === today)
  if (found) selectTripDay(found.day_index)
  if (found && route.query.revise === '1')
    openRevision(found.day_index, typeof route.query.activity === 'string' ? route.query.activity : undefined)
}
async function acceptConfirmedRevision(response: AssistantConfirmation) {
  historyRecordId.value = response.id
  tripPlan.value = response.data
  acceptVersion(response)
  sessionStorage.setItem('tripPlanId', String(response.id))
  sessionStorage.setItem('tripPlan', JSON.stringify(response.data))
  offlineReminderTrip.value = response.id
  message.success(response.message)
  await Promise.all([loadPlanningInput(), loadDailyChecks()])
}
const {
  details: proposalDetails, detailsError: proposalDetailsError, confirmError: proposalConfirmError,
  busy: proposalBusy, changes: proposalChanges, load: loadProposalDetails,
  confirm: confirmAssistant, discard: discardAssistant,
} = useAssistantProposal({
  recordId: historyRecordId, version: recordVersion, quality, guardRead, accessError: revokeAccess,
  reopen: () => router.push('/history'),
  confirmed: acceptConfirmedRevision,
  discarded: async response => {
    recordVersion.value = response.version; quality.value = response.quality
    sessionStorage.setItem('tripPlanVersion', String(response.version)); sessionStorage.setItem('tripQuality', JSON.stringify(response.quality))
    message.success(response.message)
    await router.push('/history')
  },
})
const shareDialog = ref<InstanceType<typeof TripShareDialog>>()
const mapDay = computed(() => activeDays.value[0] ?? 0)
const { initMap, focusLocation, mapUnavailable, canWalk, stops, walk, walking, distance, minutes,
  walkError, showWalk, resetWalk } = useTripMap(tripPlan, mapDay, editMode, now)
const {
  revisionScope, revisionOpen, revisionLoading, revisionDayIndex, revisionInstruction,
  revisionInitialScope, openRevision, openRemainingRevision, submitRevision,
} = useTripRevision({
  tripPlan, planningInput, canRevise, zone, historyRecordId, recordVersion, planningRevision,
  acceptVersion, loadProposalDetails, loadAttractionPhotos, initMap,
})
const {
  pickerDay, replacementTarget, replacementCandidate, replacementOriginal, usedPoiIds,
  beginReplacement, confirmReplacement, addAttraction,
} = useActivityReplacement({
  tripPlan, editMode, selectTripDay, loadAttractionPhotos, invalidateChecks,
  planningInput: computed(() => historyRecordId.value ? planningInput.value : tripPlan.value?.planning_input),
  canReplace: () => !saving.value && !activityBusy.value && !readOnlyPlan.value && !quality.value.assistant_proposal_status,
  toggleEditMode,
})

// 统计所有景点数量
const totalAttractions = computed(() => {
  if (!tripPlan.value) return 0
  return tripPlan.value.days.reduce((sum, day) => sum + day.attractions.length, 0)
})

// 金额千分位格式化
const formatMoney = (value: number): string => {
  return (value || 0).toLocaleString('zh-CN')
}

const formatDistance = (km: number): string => {
  if (!Number.isFinite(km)) return '暂未核实'
  if (km < 0.1) return `${Math.round(km * 1000)} 米`
  return `${km < 1 ? km.toFixed(2) : km.toFixed(1)} 公里`
}

const dayCheckMessage = (check: any): string => {
  const timeline = tripPlan.value?.days[check.day_index]?.timeline
  const durations = timeline?.map(item => (Date.parse(item.end_at || '') - Date.parse(item.start_at || '')) / 60000)
  const scheduledMinutes = durations?.length && durations.every(minutes => Number.isFinite(minutes) && minutes >= 0)
    ? durations.reduce((sum, minutes) => sum + minutes, 0) : null
  const schedule = scheduledMinutes == null
    ? `第${check.day_index + 1}天：预计占用 ${check.planned_minutes == null ? '待核实' : check.planned_minutes + ' 分钟'}（含用餐与缓冲预留）`
    : `第${check.day_index + 1}天：已排程合计 ${scheduledMinutes} 分钟（含时间轴中的交通、用餐与缓冲）`
  if (check.walking_status === 'no_attractions') return `${schedule}；当天没有可验证景点，无法统计景点间距离`
  if (check.walking_status === 'single_stop') return `${schedule}；当天只有一个景点，无景点间步行`
  if (check.walking_status === 'not_applicable') return `${schedule}；自驾路线不含停车后步行`
  return `${schedule}；景点间步行 ${check.inter_stop_walking_km == null ? '暂未核实' : formatDistance(check.inter_stop_walking_km)}`
}

const routeTotalMessage = (dayIndex: number): string => {
  const check = (quality.value.day_checks || []).find((item: any) => item.day_index === dayIndex)
  if (!check || check.route_distance_km == null) return '合计：部分路线暂未取得，不能给出虚假的 0 公里。'
  const walking = check.inter_stop_walking_km == null ? '步行距离暂未核实' : `步行 ${formatDistance(check.inter_stop_walking_km)}`
  return `当日景点间路线合计 ${formatDistance(check.route_distance_km)}，${walking}。`
}

onMounted(async () => {
  if (readOnlyPlan.value) {
    const routeId = route.params.id
    const id = Number(routeId)
    const current = () => !disposed && route.params.id === routeId
    try {
      if (!Number.isSafeInteger(id) || id <= 0) throw new Error('行程编号无效')
      const workspace = await tripOperations.workspace(id)
      if (!current()) return
      tripPlan.value = workspace.plan
      quality.value = workspace.quality || {}
      recordVersion.value = workspace.version
      historyRecordId.value = id
      openInitialTripDay()
      void loadDailyChecks()
      planLoading.value = false
      loadAttractionPhotos()
      await nextTick()
      initMap()
    } catch (e: any) {
      if (!current()) return
      tripPlan.value = null
      clearTripCache(id)
      planError.value = e?.response?.data?.detail || e?.response?.data?.message || e?.message || '行程不存在或无权访问'
    } finally {
      if (current()) planLoading.value = false
    }
    return
  }
  const data = sessionStorage.getItem('tripPlan')
  if (data) {
    tripPlan.value = JSON.parse(data)
    // 历史打开时记录 id (供编辑保存写回数据库); 新规划则为 0
    historyRecordId.value = Number(sessionStorage.getItem('tripPlanId') || '0')
    if (historyRecordId.value && isAuthenticated()) {
      const current = guardRead()
      try {
        const response = await fetchHistoryDetail(historyRecordId.value)
        if (current() && response.success && response.data) {
          if (!unsaved.value) { tripPlan.value = response.data.plan; acceptVersion(response.data); sessionStorage.setItem('tripPlan', JSON.stringify(tripPlan.value)) }
        }
      } catch (e: any) {
        if (current()) {
          revokeAccess(e)
          if (tripPlan.value) message.warning('暂时无法刷新行程检查，当前显示上次保存结果')
        }
      }
      if (!historyRecordId.value) { planLoading.value = false; return }
    }
    await Promise.all([loadPlanningInput(), loadProposalDetails()])
    if (!tripPlan.value) { planLoading.value = false; return }
    refreshScheduleValidity(tripPlan.value)
    openInitialTripDay()
    void loadDailyChecks()
    planLoading.value = false
    // 加载景点图片
    loadAttractionPhotos()
    // 等待DOM渲染完成后初始化地图
    await nextTick()
    initMap()
    if (typeof route.query.replace_poi === 'string') {
      if (historyRecordId.value && !planningInput.value) {
        message.warning('无法确认当前行程的锁定或完成状态，请重新打开行程后再替换')
      } else {
        beginReplacement(route.query.replace_poi)
      }
    }
  }
  planLoading.value = false
})

const goBack = () => {
  router.push(readOnlyPlan.value ? `/trips/${route.params.id}/operations` : route.query.from === 'history' ? '/history' : '/')
}

// 切换编辑模式
function toggleEditMode() {
  if (readOnlyPlan.value || saving.value || activityBusy.value) return
  editMode.value = true
  originalQuality.value = JSON.parse(JSON.stringify(quality.value))
  // 保存原始数据用于取消编辑
  originalPlan.value = JSON.parse(JSON.stringify(tripPlan.value))
  message.info('进入编辑模式')
}

// 保存修改
const saveChanges = async () => {
  if (!editMode.value || saving.value) return
  invalidateChecks()
  pickerDay.value = null
  sessionStorage.setItem('tripQuality', JSON.stringify(quality.value))
  editMode.value = false
  unsaved.value = true
  sessionStorage.setItem('tripUnsaved', 'true')
  // 更新sessionStorage (始终保留当前渲染数据)
  if (tripPlan.value) {
    sessionStorage.setItem('tripPlan', JSON.stringify(tripPlan.value))
  }
  // 从历史打开时: 把编辑结果持久化回数据库, 下次打开历史仍是编辑后的内容
  if (historyRecordId.value && tripPlan.value) {
    const id = historyRecordId.value
    saving.value = true
    try {
      const response = await updateHistory(id, tripPlan.value, recordVersion.value)
      if (historyRecordId.value !== id) return
      acceptVersion(response)
      editNotice.value = false
      tripPlan.value = response.data
      sessionStorage.setItem('tripPlan', JSON.stringify(response.data))
      unsaved.value = false
      sessionStorage.removeItem('tripUnsaved')
      message.success('修改已保存到历史记录')
    } catch (error: any) {
      if (historyRecordId.value !== id) return
      message.error(error.response?.status === 409 ? '其它页面已修改行程，请从历史记录重新打开；本次修改未保存' : '保存失败，本次修改仅保留在本地')
    } finally {
      saving.value = false
    }
  } else {
    message.info('修改仅保留在当前浏览器')
  }

  // 重新初始化地图以反映更改
  nextTick(() => {
    initMap()
  })
}

// 取消编辑
const cancelEdit = () => {
  replacementTarget.value = undefined
  replacementCandidate.value = undefined
  if (originalPlan.value) {
    tripPlan.value = JSON.parse(JSON.stringify(originalPlan.value))
  }
  editMode.value = false
  pickerDay.value = null
  quality.value = originalQuality.value || {}
  editNotice.value = false
  message.info('已取消编辑')
}

async function openOriginalTrip() {
  const proposalId = historyRecordId.value
  const id = Number(quality.value.revision_parent?.record_id)
  const scope = proposalDetails.value?.revision_scope
  if (!id) return
  try {
    const response = await fetchHistoryDetail(id)
    if (proposalId !== historyRecordId.value) return
    tripPlan.value = response.data.plan
    historyRecordId.value = id
    acceptVersion(response.data)
    sessionStorage.setItem('tripPlanId', String(id))
    sessionStorage.setItem('tripPlan', JSON.stringify(tripPlan.value))
    await Promise.all([loadPlanningInput(), loadDailyChecks(), loadProposalDetails()])
    if (historyRecordId.value !== id) return
    const day = scope?.day_indices[0]
    if (day !== undefined) {
      selectTripDay(day)
      openRevision(day, scope?.activity_ids[0])
    }
    loadAttractionPhotos()
    await nextTick()
    initMap()
  } catch (error) {
    if (proposalId !== historyRecordId.value) return
    revokeAccess(error)
    message.error('无法打开原行程，请从我的行程重新进入。')
  }
}

// 删除景点
const deleteAttraction = (dayIndex: number, attrIndex: number) => {
  if (!tripPlan.value) return

  const day = tripPlan.value.days[dayIndex]
  if (day.attractions.length <= 1) {
    message.warning('每天至少需要保留一个景点')
    return
  }

  day.attractions.splice(attrIndex, 1)
  invalidateChecks()
  message.success('景点已删除')
}

// 移动景点顺序
const moveAttraction = (dayIndex: number, attrIndex: number, direction: 'up' | 'down') => {
  if (!tripPlan.value) return

  const day = tripPlan.value.days[dayIndex]
  const attractions = day.attractions
  invalidateChecks()

  if (direction === 'up' && attrIndex > 0) {
    [attractions[attrIndex], attractions[attrIndex - 1]] = [attractions[attrIndex - 1], attractions[attrIndex]]
  } else if (direction === 'down' && attrIndex < attractions.length - 1) {
    [attractions[attrIndex], attractions[attrIndex + 1]] = [attractions[attrIndex + 1], attractions[attrIndex]]
  }
}

const getMealLabel = (type: string): string => {
  const labels: Record<string, string> = {
    breakfast: '早餐',
    lunch: '午餐',
    dinner: '晚餐',
    snack: '小吃'
  }
  return labels[type] || type
}

</script>

<style scoped>
.proposal-review { background: #fff; color: #25324a; border: 1px solid #dfe5ed; border-radius: 10px; padding: 18px; margin: 12px 0; }
.result-empty { max-width: 900px; margin: 0 auto; padding: 76px 20px; border-radius: 20px; background: rgba(255,255,255,.96); box-shadow: 0 6px 24px #204d4312; }
.result-empty :deep(.ant-empty-description) { color: var(--trip-text-on-light); font-size: 16px; }
.activity-tags { display: flex; flex-wrap: wrap; margin-bottom: 18px !important; }
.result-container {
  min-height: 100vh;
  background: #f2f7f5;
  padding: 28px 20px;
}

.page-header {
  max-width: 1200px;
  margin: 0 auto 30px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  animation: fadeInDown 0.6s ease-out;
}

.back-button {
  border-radius: 8px;
  font-weight: 500;
}

/* 内容布局 */
.offline-export-reminder {
  max-width: 1400px;
  margin: 0 auto 16px;
}

.content-wrapper {
  max-width: 1400px;
  margin: 0 auto;
  display: flex;
  gap: 24px;
}

.side-nav {
  width: 240px;
  flex-shrink: 0;
}

.side-nav :deep(.ant-menu) {
  position: sticky;
  top: 80px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.93);
  backdrop-filter: blur(16px) saturate(140%);
  border: 1px solid rgba(255, 255, 255, 0.5);
  box-shadow: 0 6px 24px #204d4312;
}

.side-nav :deep(.ant-menu-item) {
  margin: 4px 8px;
  border-radius: 8px;
  transition: all 0.3s ease;
}

.side-nav :deep(.ant-menu-item-selected) {
  background: #08695e;
  color: white;
}

.side-nav :deep(.ant-menu-item:hover) {
  background: #e0f0eb;
}

.main-content {
  flex: 1;
  min-width: 0;
}

.result-notices {
  display: grid;
  gap: 8px;
  margin-bottom: 16px;
}

.result-notices :deep(.ant-alert) {
  color: #1f2937;
}

.route-card p {
  color: #344054;
  line-height: 1.7;
}

.route-total {
  margin: 12px 0 0;
  padding-top: 12px;
  border-top: 1px dashed #d0d5dd;
  font-weight: 700;
  color: #4338ca !important;
}

/* 景点图片样式 */
.attraction-image-wrapper {
  position: relative;
  margin-bottom: 12px;
  border-radius: 8px;
  overflow: hidden;
}

/* 景点描述: 保留换行, 展示知识库多行详情 (门票/开放时间/交通/避坑) */
.attraction-desc {
  white-space: pre-line;
  color: #666;
  font-size: 13px;
  line-height: 1.6;
}

.attraction-image {
  width: 100%;
  height: auto;
  /* Match the reference SVG's 800x500 canvas: fill the card without cropping its caption. */
  aspect-ratio: 8 / 5;
  object-fit: cover;
  display: block;
  background: #f1f5f9;
  transition: transform 0.3s ease;
}

.attraction-image-wrapper:hover .attraction-image {
  transform: none;
}

.attraction-badge {
  position: absolute;
  top: 12px;
  left: 12px;
  background: #08695e;
  color: white;
  width: 36px;
  height: 36px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: bold;
  box-shadow: 0 6px 24px #204d4312;
}

.badge-number {
  font-size: 18px;
}

.price-tag {
  position: absolute;
  top: 12px;
  right: 12px;
  background: rgba(255, 77, 79, 0.9);
  color: white;
  padding: 4px 12px;
  border-radius: 12px;
  font-weight: bold;
  font-size: 14px;
  box-shadow: 0 6px 24px #204d4312;
}

/* 天气卡片样式 */
.weather-card {
  background: linear-gradient(135deg, #e0f7fa 0%, #b2ebf2 100%);
  border: none !important;
  transition: all 0.3s ease;
}

.weather-card:hover {
  transform: translateY(-4px);
  box-shadow: 0 6px 24px #204d4312;
}

.weather-date {
  font-size: 16px;
  font-weight: bold;
  color: #00796b;
  margin-bottom: 12px;
  text-align: center;
}

.weather-info-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
}

.weather-icon {
  font-size: 24px;
}

.weather-label {
  font-size: 12px;
  color: #666;
}

.weather-value {
  font-size: 16px;
  font-weight: 600;
  color: #00796b;
}

.weather-wind {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid rgba(0, 121, 107, 0.2);
  text-align: center;
  color: #00796b;
  font-size: 14px;
}

/* 回到顶部按钮 */
.back-top-button {
  width: 50px;
  height: 50px;
  background: #08695e;
  color: white;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 24px;
  font-weight: bold;
  box-shadow: 0 6px 24px #204d4312;
  cursor: pointer;
  transition: all 0.3s ease;
}

.back-top-button:hover {
  transform: scale(1.1);
  box-shadow: 0 6px 24px #204d4312;
}

/* 酒店卡片样式 */
.hotel-card {
  background: linear-gradient(135deg, #e3f2fd 0%, #bbdefb 100%);
  border: none !important;
}

.hotel-card :deep(.ant-card-head) {
  background: linear-gradient(135deg, #1976d2 0%, #1565c0 100%);
}

.hotel-title {
  color: white !important;
  font-weight: 600;
}

/* 顶部信息区布局 */
.top-info-section {
  display: flex;
  gap: 20px;
  margin-bottom: 20px;
}

.left-info {
  flex: 0 0 400px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.right-map {
  flex: 1;
}

@media (max-width: 1200px) {
  .top-info-section {
    flex-direction: column;
  }

  .left-info,
  .right-map {
    flex: 1 1 auto;
    min-width: 0;
    width: 100%;
  }
}

/* 行程概览卡片 */
.overview-card {
  height: fit-content;
}

.overview-days {
  color: #08695e;
  font-weight: 600;
  font-size: 13px;
  background: #e0f0eb;
  padding: 4px 12px;
  border-radius: 12px;
}

.overview-content {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* 概览统计 */
.overview-stats {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
  margin: 4px 0;
}

.stat-box {
  text-align: center;
  padding: 12px 4px;
  background: linear-gradient(135deg, #f5f7fa 0%, #ffffff 100%);
  border-radius: 10px;
  border: 1px solid #e8e8e8;
}

.stat-num {
  font-size: 20px;
  font-weight: 700;
  color: #08695e;
}

.stat-label {
  font-size: 12px;
  color: #999;
  margin-top: 2px;
}

.info-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.info-label {
  font-size: 14px;
  font-weight: 600;
  color: #666;
}

.info-value {
  font-size: 15px;
  color: #333;
  line-height: 1.6;
}

/* 预算卡片 */
.budget-card {
  height: fit-content;
}

.budget-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 16px;
  margin-bottom: 16px;
}

.budget-item {
  text-align: center;
  padding: 12px;
  background: linear-gradient(135deg, #f5f7fa 0%, #ffffff 100%);
  border-radius: 8px;
  border: 1px solid #e8e8e8;
}

.budget-label {
  font-size: 13px;
  color: #666;
  margin-bottom: 8px;
}

.budget-value {
  font-size: 20px;
  font-weight: 700;
  color: #1890ff;
}

.budget-total {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px;
  background: #08695e;
  border-radius: 8px;
  color: white;
}

.total-label {
  font-size: 16px;
  font-weight: 600;
}

.total-value {
  font-size: 28px;
  font-weight: 700;
}

/* 地图卡片 */
.walk-controls { padding: 12px 16px; color: #435767; font-size: 13px; overflow-wrap: anywhere; }
.walk-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
.walk-actions select { padding: 3px; border: 1px solid #bbcbd9; border-radius: 4px; }
.walk-actions strong { color: #155da9; }
#amap-container { width: 100%; flex: 1; min-height: 360px; }
.top-info-section.compact { flex-direction: column; }
.compact .left-info, .compact .right-map { flex: auto; }
.compact .map-card, .compact #amap-container { min-height: 0; height: auto; }
.compact #amap-container { padding: 16px 24px; color: #48685f; }
.map-card {
  height: 100%;
  min-height: 500px;
}

.map-card :deep(.ant-card-body) {
  height: calc(100% - 57px);
  padding: 0;
  display: flex;
  flex-direction: column;
}

/* 每日行程卡片 */
.days-card {
  margin-top: 20px;
}

/* 天气信息卡片 */
.weather-section {
  margin-top: 20px;
}

.weather-notice {
  margin-top: 20px;
}

.day-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
}

.day-title {
  font-size: 18px;
  font-weight: 600;
  color: #333;
}

.day-date {
  font-size: 14px;
  color: #999;
}

.day-info {
  margin-bottom: 20px;
  padding: 16px;
  background: linear-gradient(135deg, #f5f7fa 0%, #ffffff 100%);
  border-radius: 8px;
  border: 1px solid #e8e8e8;
}

.info-row {
  display: flex;
  gap: 12px;
  margin-bottom: 8px;
}

.info-row:last-child {
  margin-bottom: 0;
}

.info-row .label {
  font-weight: 600;
  color: #666;
  min-width: 100px;
}

.info-row .value {
  color: #333;
  flex: 1;
}

/* 卡片样式优化 */
:deep(.ant-card) {
  border-radius: 12px;
  box-shadow: 0 6px 24px #204d4312;
  margin-bottom: 20px;
  transition: all 0.3s ease;
  animation: fadeInUp 0.6s ease-out;
}

:deep(.ant-card:hover) {
  box-shadow: 0 6px 24px #204d4312;
}

:deep(.ant-card-head) {
  background: #08695e;
  color: white !important;
  border-radius: 12px 12px 0 0;
  font-weight: 600;
}

:deep(.ant-card-head-title) {
  color: white !important;
  font-size: 18px;
}

:deep(.ant-card-head-title span) {
  color: white !important;
}

/* Collapse样式 */
:deep(.ant-collapse) {
  border: none;
  background: transparent;
}

:deep(.ant-collapse-item) {
  margin-bottom: 16px;
  border: 1px solid #e8e8e8;
  border-radius: 12px;
  overflow: hidden;
}

:deep(.ant-collapse-header) {
  background: linear-gradient(135deg, #f5f7fa 0%, #ffffff 100%);
  padding: 16px 20px !important;
  font-weight: 600;
}

:deep(.ant-collapse-content) {
  border-top: 1px solid #e8e8e8;
}

:deep(.ant-collapse-content-box) {
  padding: 20px;
}

/* 统计卡片样式 */
:deep(.ant-statistic-title) {
  font-size: 14px;
  color: #666;
  margin-bottom: 8px;
}

:deep(.ant-statistic-content) {
  font-size: 24px;
  font-weight: 600;
  color: #1890ff;
}

/* 景点卡片样式 */
:deep(.ant-list-item) {
  transition: all 0.3s ease;
}

:deep(.ant-list-item:hover) {
  transform: scale(1.02);
}

/* 动画 */
@keyframes fadeInDown {
  from {
    opacity: 0;
    transform: translateY(-20px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes fadeInUp {
  from {
    opacity: 0;
    transform: translateY(20px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 响应式设计 */
@media (max-width: 768px) {
  .result-container {
    padding: 20px 10px;
  }

  .page-header {
    flex-direction: column;
    gap: 16px;
  }

  .result-actions {
    max-width: 100%;
    justify-content: center;
  }
  .offline-export-reminder { flex-wrap: wrap; gap: 8px; }
  .offline-export-reminder :deep(.ant-alert-action) { margin-inline-start: auto; }

  .content-wrapper {
    flex-direction: column;
  }

  .main-content { display: contents; }
  .trip-action-summary { order: -1; }

  .side-nav :deep(.ant-menu) { position: static; }

  .side-nav {
    width: 100%;
  }
}
</style>
