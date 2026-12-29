import { expect, test, type Page, type Route } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route('**/api/trips/*/checks/latest?all_days=true', route => route.fulfill({ json: { data: [] } }))
})

const planning = { timezone: 'Asia/Shanghai', day_start: '09:00', day_end: '20:00', day_windows: [], city_segments: [], commitments: [], hotel_stays: [], meal_windows: [], opening_windows: [], locks: [], completed_activity_ids: [], budget_mode: 'estimate' }
const plan = { city: '北京', start_date: '2026-11-01', end_date: '2026-11-01', weather_info: [], overall_suggestions: '核对预约', days: [{ day_index: 0, date: '2026-11-01', attractions: [{ activity_id: 'activity-1', poi_id: 'P1', name: '故宫', address: '北京', description: '游览', visit_duration: 120, location: { longitude: 116.4, latitude: 39.9 } }], meals: [], transportation: '公共交通', accommodation: '酒店', description: '按预约游览', timeline: [{ activity_id: 'activity-1', title: '故宫', kind: 'attraction', status: 'estimated', start_at: '2026-11-01T09:00:00+08:00', end_at: '2026-11-01T11:00:00+08:00', notes: ['营业信息待核实'] }], feasibility: { status: 'unverified', unknown: ['opening_unknown_or_stale:activity-1'] } }] }

test('reduced attraction count stays visible alongside the final itinerary', async ({ page }) => {
  await page.addInitScript(({ plan }) => {
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripQuality', JSON.stringify({ attraction_adjustments: [{ day_index: 0, before_count: 2, after_count: 1 }] }))
  }, { plan })
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  await expect(page.getByTestId('attraction-count-adjustment')).toContainText('第1天的景点由2个减少为1个，原数量未保留')
  await expect(page.getByTestId('attraction-count-adjustment')).toContainText('如需保留原数量')
})

test('an unmet daily attraction target explains the final count without a duplicate reduction notice', async ({ page }) => {
  await page.addInitScript(plan => {
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripQuality', JSON.stringify({
      attraction_targets: [{ day_index: 0, target_count: 2, actual_count: 1, met: false }],
      attraction_adjustments: [{ day_index: 0, before_count: 2, after_count: 1 }]
    }))
  }, plan)
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  await expect(page.getByTestId('attraction-target-unmet')).toContainText('第1天要求2个景点，实际安排1个，数量目标尚未满足')
  await expect(page.getByTestId('attraction-target-unmet')).toContainText('补充可用景点或调整每日时间')
  await expect(page.getByTestId('attraction-count-adjustment')).toHaveCount(0)
})

for (const [code, phrase] of [
  ['arrival_endpoint_unknown', '抵达地点尚未确认'],
  ['departure_endpoint_unknown', '离开地点尚未确认'],
  ['start_endpoint_unknown', '当天出发地点尚未确认']
] as const) {
  test(`${code} has a useful endpoint explanation`, async ({ page }) => {
    await page.addInitScript(({ plan, code }) => {
      sessionStorage.setItem('tripPlan', JSON.stringify(plan))
      sessionStorage.setItem('tripQuality', JSON.stringify({ data_gaps: [code] }))
    }, { plan, code })
    await page.route('https://*.amap.com/**', route => route.abort())
    await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
    await page.goto('/result')
    await expect(page.getByText(new RegExp(phrase))).toBeVisible()
    await expect(page.getByText(code, { exact: true })).toHaveCount(0)
  })
}

test('fact warning lists only the unresolved evidence instead of fixed missing-fact claims', async ({ page }) => {
  await page.addInitScript(({ plan }) => {
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripQuality', JSON.stringify({ data_gaps: ['in_attraction_walking_unknown'] }))
  }, { plan })
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  await expect(page.getByText('景区内部步行距离尚无可靠数据。', { exact: true })).toBeVisible()
  await expect(page.getByText(/酒店或餐厅接驳路线仍待核实/)).toHaveCount(0)
  await expect(page.getByText(/预约要求及余票请通过景区官方渠道确认/)).toHaveCount(0)
  await expect(page.getByText(/部分景点或餐厅的出行日开放时间待核实/)).toHaveCount(0)
})

for (const missing of [true, false]) {
test(`legacy ${missing ? 'missing' : 'stale'} schedule explains why the unchanged day still needs verification`, async ({ page }) => {
  const code = 'schedule_unknown_or_stale'
  const sample = { ...plan, days: [{ ...plan.days[0], timeline: missing ? [] : plan.days[0].timeline, feasibility: { status: 'unverified', unknown: [code] } }] }
  await page.addInitScript(({ sample, code }) => { sessionStorage.setItem('tripPlan', JSON.stringify(sample)); sessionStorage.setItem('tripQuality', JSON.stringify({ data_gaps: [code], feasibility_status: 'unverified', facts_complete: false })) }, { sample, code })
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  await expect(page.locator('.timeline')).toContainText('旧时间轴缺失或已过期，请重新核验或改排。')
  if (missing) {
    await expect(page.locator('.timeline')).toContainText('尚未生成可用时间轴，请先处理下列约束或缺失条件后重新排程。')
    await expect(page.locator('.timeline').getByText('时间轴待重新核验', { exact: true })).toHaveCount(0)
  } else {
    await expect(page.locator('.timeline')).toContainText('时间轴待重新核验')
    await expect(page.locator('.timeline')).toContainText('此时间轴的条件或事实已变化或过期，仅供对照；请补充事实并重新规划后再锁定时段或标记完成。')
  }
  await expect(page.getByText(/部分日期的旧时间轴缺失或已过期，请重新核验或改排/)).toBeVisible()
  await expect(page.getByText(code, { exact: true })).toHaveCount(0)
  await expect(page.locator('.timeline').getByText('满足已知时间约束', { exact: true })).toHaveCount(0)
})
}

test('omitted restaurant candidate remains an explicit dated meal gap', async ({ page }) => {
  const code = 'meal_candidate_unassigned:lunch:omitted-lunch'
  const sample = { ...plan, days: [{ ...plan.days[0], feasibility: { status: 'unverified', unknown: [code] } }] }
  await page.addInitScript(({ sample, code }) => { sessionStorage.setItem('tripPlan', JSON.stringify(sample)); sessionStorage.setItem('tripQuality', JSON.stringify({ data_gaps: [code], unmet_meals: [{ day_index: 0, activity_id: 'omitted-lunch', type: 'lunch', title: '远郊餐厅', reason: 'restaurant_candidate_does_not_fit_time_and_routes', action: '该餐厅未安排，需就近用餐并重新核验' }] })) }, { sample, code })
  await page.route('https://webapi.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  const gap = page.getByTestId('unmet-meals')
  await expect(gap.getByText('第 1 天（2026-11-01） · 午餐 · 远郊餐厅：未安排')).toBeVisible()
  await expect(gap.getByText('原方案未说明具体原因。 该餐厅未安排，需就近用餐并重新核验')).toBeVisible()
  await expect(gap).not.toContainText('无法同时满足')
  await expect(page.getByText('午餐候选未安排，需就近用餐并重新核验。')).toBeVisible()
  await expect(page.getByText(code, { exact: true })).toHaveCount(0)
  await expect(page.getByText('restaurant_candidate_does_not_fit_time_and_routes', { exact: true })).toHaveCount(0)
})

for (const [category, status] of [['transport', 'confirmed'], ['train', null], ['flight', undefined]] as const) {
test(`legacy ${category} cross-city service still warns about unmodeled station arrival buffer`, async ({ page }) => {
  const code = 'transport_predeparture_buffer_unverified:confirmed-train'
  const sample = { ...plan, planning_input: { ...planning, commitments: [{ id: 'confirmed-train', version: 1, day_index: 0, category, status, title: 'G123', origin_city: '杭州', destination_city: '上海', start_at: '2026-11-01T08:00:00+08:00', end_at: '2026-11-01T09:00:00+08:00' }] }, days: [{ ...plan.days[0], feasibility: { status: 'unverified', unknown: [code] } }] }
  await page.addInitScript(sample => { sessionStorage.setItem('tripPlan', JSON.stringify(sample)); sessionStorage.setItem('tripQuality', '{}') }, sample)
  await page.route('https://webapi.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.goto('/result')
  await expect(page.getByTestId('transport-predeparture-warning')).toContainText('尚未核实进站、安检和检票所需提前量；请按班次要求提前到站并调整出发时间或住宿。')
  await expect(page.locator('.timeline')).toContainText('G123：尚未核实进站、安检和检票所需提前量；请按班次要求提前到站并调整出发时间或住宿。')
  await expect(page.getByText(code, { exact: true })).toHaveCount(0)
})
}

test('owner saves structured daily windows and reviews a version conflict', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('access_token', 'fixture-browser-token'))
  await page.route('**/api/trips/42/workspace', route => route.fulfill({ json: { data: { id: 42, version: 3, role: 'owner', city: '北京', travel_days: 1, plan } } }))
  await page.route('**/api/trips/42/checks/latest*', route => route.fulfill({ json: { data: { status: 'never_checked', risks: [] } } }))
  await page.route('**/api/trips/42/commitments', route => route.fulfill({ json: { data: [] } }))
  await page.route('**/api/trips/42/expenses', route => route.fulfill({ json: { data: [], summary: {} } }))
  await page.route('**/api/trips/42/members', route => route.fulfill({ json: { data: [] } }))
  let saved = 0
  await page.route('**/api/trips/42/planning-input', route => {
    if (route.request().method() === 'PUT') {
      const payload = route.request().postDataJSON()
      expect(payload.planning_revision).toBe(saved ? 5 : 4)
      expect(payload.planning_input.day_start).toBe('08:30')
      expect(route.request().headers()['if-match']).toBe('3')
      if (saved++) return route.fulfill({ status: 409, json: { message: 'INPUT_CHANGED' } })
      return route.fulfill({ json: { success: true, data: { planning_input: payload.planning_input, planning_revision: 5, trip_version: 3, plan } } })
    }
    return route.fulfill({ json: { data: { planning_input: planning, planning_revision: 4, trip_version: 3, plan } } })
  })
  await page.goto('/trips/42/operations')
  await page.getByRole('tab', { name: '时间与约束' }).click()
  await page.getByLabel('每日最早出发', { exact: true }).fill('08:30')
  await page.getByTestId('planning-save').click()
  await expect(page.getByText('规划输入已保存；当前行程未自动改排')).toBeVisible()
  await page.getByTestId('planning-save').click()
  await expect(page.getByText('行程或输入已变化，请重新加载后检查并保存。')).toBeVisible()
})

test('owner timeline state action sends concurrency guards and scope keeps one activity', async ({ page }) => {
  await page.addInitScript(({ plan }) => { sessionStorage.setItem('access_token', 'fixture-browser-token'); sessionStorage.setItem('tripPlan', JSON.stringify(plan)); sessionStorage.setItem('tripPlanId', '42'); sessionStorage.setItem('tripPlanVersion', '3') }, { plan })
  await page.route('**/api/history/42', route => route.fulfill({ json: { success: true, data: { plan, version: 3, quality: {} } } }))
  await page.route('**/api/trips/42/planning-input', route => route.fulfill({ json: { data: { planning_input: planning, planning_revision: 4, trip_version: 3 } } }))
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  let stateSaved = false
  await page.route('**/api/trips/42/activities/activity-1/state', route => {
    expect(route.request().headers()['if-match']).toBe('3')
    expect(route.request().postDataJSON()).toMatchObject({ locked: true, planning_revision: 4 })
    stateSaved = true
    return route.fulfill({ json: { data: { planning_input: { ...planning, locks: [{ activity_id: 'activity-1', mode: 'content' }] }, planning_revision: 5, trip_version: 3, plan } } })
  })
  await page.goto('/result')
  await expect(page.getByText('故宫：尚无本次出行日期的有效营业信息，请核对开放与最后入场时间。')).toBeVisible()
  await expect(page.getByText('opening_unknown_or_stale:activity-1', { exact: true })).toHaveCount(0)
  await page.getByTestId('activity-activity-1').getByRole('button', { name: '锁定安排' }).click()
  await expect.poll(() => stateSaved).toBe(true)
  await expect(page.getByTestId('activity-activity-1').getByText('已锁定')).toBeVisible()
  await page.getByRole('button', { name: 'AI 重新安排' }).click()
  await page.getByTestId('revision-scope').locator('.ant-select-selector').first().click()
  await page.getByText('选定活动', { exact: true }).click()
  await expect(page.getByTestId('revision-scope').getByRole('combobox').nth(1)).toBeVisible()
  await page.getByPlaceholder('例如：下雨，改为室内博物馆并减少步行').fill('替换为室内景点')
  let scopeSubmitted = false
  let conversations = 0
  await page.route('**/api/assistant/conversations', route => {
    conversations++
    return route.fulfill({ json: { id: 'conversation-1' } })
  })
  await page.getByRole('button', { name: '生成差异提案' }).click()
  await expect(page.locator('.ant-message').getByText('至少选择一个允许调整的活动。')).toBeVisible()
  expect(conversations).toBe(0)
  await page.getByTestId('revision-scope').locator('.ant-select-selector').nth(1).click()
  await page.getByTestId('revision-scope').getByRole('combobox').nth(1).press('ArrowDown')
  await page.getByTestId('revision-scope').getByRole('combobox').nth(1).press('Enter')
  await page.route('**/api/assistant/conversations/conversation-1/messages', route => { expect(route.request().postDataJSON()).toMatchObject({ mode: 'revise', record_id: 42, planning_revision: 5, revision_scope: { day_indices: [0], activity_ids: ['activity-1'] } }); scopeSubmitted = true; return route.fulfill({ status: 202, json: { task_id: 'revision-1' } }) })
  await page.route('**/api/trip/tasks/revision-1', route => route.fulfill({ json: { data: { status: 'succeeded', result: { success: true, id: 43, version: 1, data: plan, quality: {} } } } }))
  await expect(page.getByText('范围外、已完成和锁定的安排会保留。', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: '生成差异提案' }).click()
  await expect.poll(() => scopeSubmitted).toBe(true)
  expect(conversations).toBe(1)
})

for (const expired of [false, true]) {
  test(`meal comparison ${expired ? 'expires without offering changes' : 'prepares a one-day proposal without writing'}`, async ({ page }) => {
    const quality = { unmet_meals: [{
      day_index: 0, type: 'breakfast', activity_id: 'early', title: '早茶店',
      reason: 'feasible_tradeoff', facts_complete: false,
      expires_at: new Date(Date.now() + (expired ? -60000 : 300000)).toISOString(),
      alternative: { route_delta_minutes: 30, estimated_delta_cents: -4000, finish_at: '2026-11-01T18:30:00+08:00',
        changes: [{ activity_id: 'noon', type: 'lunch', title: '午餐店', before: '2026-11-01T11:30:00+08:00', after: null }] }
    }] }
    const binding = { planning_revision: 4, input_hash: 'input', fact_hash: 'facts', computed_at: new Date().toISOString(), expires_at: null }
    await openSavedPlan(page, quality, { ...plan, days: [{ ...plan.days[0], schedule_dependencies: binding }] })
    const gap = page.getByTestId('unmet-meals')
    if (expired) {
      await expect(gap).toContainText('事实已过期')
      await expect(gap.getByRole('button')).toHaveCount(0)
      await expect(gap).not.toContainText('预算预留')
      return
    }
    await expect(gap).toContainText('按现有估算')
    await expect(gap).toContainText('接驳 +30 分钟 · 预算预留 -40 元')
    await expect(gap).toContainText('午餐 午餐店 · 11:30 → 未安排')
    await gap.getByRole('button').click()
    await expect(page.getByRole('dialog').locator('textarea')).toHaveValue(/优先安排早餐，尽量选择早茶店/)
    await expect(page.getByRole('dialog')).toContainText('确认提案后才会更新原行程')
    await page.getByRole('button', { name: '返回行程' }).click()
    expect(await page.evaluate(() => [sessionStorage.tripPlanId, sessionStorage.tripPlanVersion])).toEqual(['42', '3'])
  })
}

async function openSavedPlan(page: Page, quality = {}, saved: typeof plan = plan) {
  await page.addInitScript(quality => sessionStorage.setItem('tripQuality', JSON.stringify(quality)), quality)
  await page.addInitScript(plan => {
    sessionStorage.setItem('access_token', 'fixture-browser-token')
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripPlanId', '42')
    sessionStorage.setItem('tripPlanVersion', '3')
  }, saved)
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  await page.route('**/api/history/42', route => route.fulfill({ json: { success: true, data: { plan: saved, version: 3, quality } } }))
  await page.route('**/api/trips/42/planning-input', route => route.fulfill({ json: { data: { planning_input: planning, planning_revision: 4, trip_version: 3 } } }))
  await page.goto('/result')
  await expect(page.getByRole('button', { name: 'AI 重新安排' })).toBeVisible()
}

async function delayResultRequest(page: Page, path: string, start?: () => Promise<void>) {
  let capture!: (route: Route) => void
  const intercepted = new Promise<Route>(resolve => { capture = resolve })
  await page.route('**/api/' + path, route => capture(route), { times: 1 })
  if (start) await start()
  else await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  const route = await intercepted
  return async (response: Parameters<Route['fulfill']>[0]) => {
    const finished = page.waitForEvent('requestfinished', request => request === route.request())
    await route.fulfill(response)
    await finished
    await page.evaluate(() => new Promise(requestAnimationFrame))
  }
}

async function preparePreview(page: Page) {
  await openSavedPlan(page)
  const preview = { ...plan, overall_suggestions: '改排后的安排' }
  const quality = { assistant_confirmation_required: true, assistant_proposal_status: 'pending',
    assistant_conversation_id: 'preview', revision_parent: { record_id: 42, version: 3 } }
  await page.route('**/api/assistant/conversations', route => route.fulfill({ json: { id: 'preview' } }))
  await page.route('**/api/assistant/conversations/preview/messages', route => route.fulfill({ status: 202, json: { task_id: 'revision' } }))
  await page.route('**/api/trip/tasks/revision', route => route.fulfill({
    json: { data: { status: 'succeeded', result: { success: true, id: 43, version: 1, data: preview, quality } } }
  }))
  await page.route('**/api/history/43', route => route.fulfill({ json: { success: true, data: { plan: preview, version: 1, quality } } }))
  await page.route('**/api/assistant/conversations/preview/proposals/43', route => route.fulfill({
    json: { data: { diff: { added: [], removed: [] }, stale: false } }
  }))
}

async function generatePreview(page: Page) {
  await page.getByRole('button', { name: 'AI 重新安排' }).click()
  await page.getByPlaceholder('例如：下雨，改为室内博物馆并减少步行').fill('改为室内景点')
  await page.getByRole('button', { name: '生成差异提案' }).click()
}

for (const [path, status] of [
  ['history/42', 200],
  ['history/42', 404],
  ['trips/42/planning-input', 403],
  ['trips/42/activities/activity-1/state', 404],
] as const) {
  test(`a delayed response from ${path} (${status}) preserves the new proposal`, async ({ page }) => {
    await preparePreview(page)
    const release = await delayResultRequest(page, path, path.endsWith('/state')
      ? () => page.getByTestId('activity-activity-1').getByRole('button', { name: '锁定安排' }).click()
      : undefined)
    await generatePreview(page)
    const confirm = page.getByRole('button', { name: '确认应用到原行程' })
    await expect(confirm).toBeEnabled()
    await release({ status, json: status === 200 ? { success: true, data: { plan, version: 3, quality: {} } } : {} })
    expect(await page.evaluate(() => [sessionStorage.tripPlanId, sessionStorage.tripPlanVersion,
      JSON.parse(sessionStorage.tripPlan || '{}').overall_suggestions, JSON.parse(sessionStorage.tripQuality || '{}').assistant_proposal_status]))
      .toEqual(['43', '1', '改排后的安排', 'pending'])
    await expect(confirm).toBeEnabled()
  })
}

for (const denied of [true, false]) {
  test(`a late focus response cannot undo a newer ${denied ? 'access denial' : 'successful refresh'} for the same trip`, async ({ page }) => {
    await openSavedPlan(page)
    const release = await delayResultRequest(page, 'history/42')
    if (denied) await page.route('**/api/history/42', route => route.fulfill({ status: 404, json: {} }))
    else {
      await page.route('**/api/history/42', route => route.fulfill({ json: { success: true, data: { plan, version: 4, quality: {} } } }))
      await page.route('**/api/trips/42/planning-input', route => route.fulfill({
        json: { data: { planning_input: planning, planning_revision: 5, trip_version: 4 } }
      }))
    }
    const refreshed = page.waitForResponse('**/api/history/42')
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await refreshed
    if (denied) await expect(page.getByText(/行程不存在或访问权限已变化/)).toBeVisible()
    else await expect.poll(() => page.evaluate(() => sessionStorage.tripPlanVersion)).toBe('4')
    await release(denied ? { json: { success: true, data: { plan, version: 3, quality: {} } } } : { status: 403, json: {} })
    expect(await page.evaluate(() => [sessionStorage.getItem('tripPlanId'), !!sessionStorage.tripPlan]))
      .toEqual(denied ? [null, false] : ['42', true])
    await expect(page.getByRole('button', { name: 'AI 重新安排' })).toHaveCount(denied ? 0 : 1)
  })
}

for (const operation of ['proposal lookup', 'export check']) {
  test(`a delayed ${operation} cannot revoke the confirmed original trip`, async ({ page }) => {
    await preparePreview(page)
    await page.route('**/api/assistant/conversations/preview/proposals/43/confirm', route => route.fulfill({
      json: { success: true, id: 42, version: 4, data: plan, quality: {}, message: '已保存' }
    }))
    await page.route('**/api/trips/42/planning-input', route => route.fulfill({
      json: { data: { planning_input: planning, planning_revision: 5, trip_version: 4 } }
    }))
    await generatePreview(page)
    const confirm = page.getByRole('button', { name: '确认应用到原行程' })
    await expect(confirm).toBeEnabled()
    const release = operation === 'proposal lookup'
      ? await delayResultRequest(page, 'assistant/conversations/preview/proposals/43')
      : await delayResultRequest(page, 'history/43', async () => {
          await page.getByRole('button', { name: /导出行程/ }).click()
          await page.getByRole('menuitem').filter({ hasText: '导出离线网页' }).click()
        })
    await confirm.click()
    await expect(page.getByRole('button', { name: 'AI 重新安排' })).toBeVisible()
    await release({ status: 404, json: {} })
    expect(await page.evaluate(() => [sessionStorage.tripPlanId, sessionStorage.tripPlanVersion])).toEqual(['42', '4'])
  })
}

test('a rejected new proposal does not reappear in the cache after lookup', async ({ page }) => {
  await preparePreview(page)
  await page.route('**/api/assistant/conversations/preview/proposals/43', route => route.fulfill({ status: 404, json: {} }))
  await generatePreview(page)
  await expect(page.getByText(/行程不存在或访问权限已变化/)).toBeVisible()
  expect(await page.evaluate(() => [sessionStorage.getItem('tripPlanId'), sessionStorage.getItem('tripPlan')])).toEqual([null, null])
})

for (const revoked of [false, true]) {
  test(`legacy draft application ${revoked ? 'cannot restore a revoked trip' : 'returns to the original trip'}`, async ({ page }) => {
    await page.addInitScript(plan => {
      sessionStorage.setItem('access_token', 'fixture-browser-token')
      sessionStorage.setItem('tripPlan', JSON.stringify(plan))
      sessionStorage.setItem('tripPlanId', '43')
    }, plan)
    await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
    await page.route('**/api/history/43', route => route.fulfill({ json: { success: true, data: {
      plan, version: 1, quality: { revision_parent: { record_id: 42, version: 3 } }
    } } }))
    await page.route('**/api/trips/*/planning-input', route => route.fulfill({ status: 503, json: {} }))
    await page.goto('/result')
    const release = await delayResultRequest(page, 'history/43/apply-draft',
      () => page.getByRole('button', { name: /确认将此草稿应用到原行程/ }).click())
    if (revoked) {
      await page.route('**/api/history/43', route => route.fulfill({ status: 404, json: {} }))
      await page.evaluate(() => window.dispatchEvent(new Event('focus')))
      await expect(page.getByText(/行程不存在或访问权限已变化/)).toBeVisible()
    }
    await release({ json: { success: true, id: 42, message: '已应用草稿' } })
    expect(await page.evaluate(() => [sessionStorage.getItem('tripPlanId'), sessionStorage.getItem('tripPlanVersion'), !!sessionStorage.tripPlan]))
      .toEqual(revoked ? [null, null, false] : ['42', '4', true])
  })
}

async function navigateByHistory(page: Page, path: string) {
  await page.evaluate(path => {
    window.history.pushState({}, '', path)
    window.dispatchEvent(new PopStateEvent('popstate'))
  }, path)
  await page.waitForURL('**' + path)
}

for (const status of [200, 404]) {
  test(`a delayed initial workspace response (${status}) cannot replace the next read-only itinerary`, async ({ page }) => {
    await page.addInitScript(plan => {
      sessionStorage.setItem('access_token', 'viewer-fixture')
      sessionStorage.setItem('tripPlanId', '43')
      sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    }, plan)
    await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
    const next = { ...plan, overall_suggestions: '新行程安排' }
    await page.route('**/api/trips/43/workspace', route => route.fulfill({
      json: { data: { plan: next, version: 1, quality: {} } }
    }))
    const release = await delayResultRequest(page, 'trips/42/workspace', async () => {
      await page.goto('/trips/42/plan')
    })
    await navigateByHistory(page, '/trips/43/plan')
    await release({ status, json: status === 200 ? { data: { plan, version: 3, quality: {} } } : {} })
    expect(await page.evaluate(() => sessionStorage.getItem('tripPlanId'))).toBe('43')
    await expect(page.getByText('新行程安排', { exact: true })).toBeVisible()
  })
}

test('workspace follows the trip id on browser history navigation', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('access_token', 'viewer-fixture'))
  const reads: string[] = []
  await page.route('**/api/trips/*/workspace', route => {
    const id = new URL(route.request().url()).pathname.split('/')[3]
    reads.push(id)
    return route.fulfill({ json: { data: { id: Number(id), version: 3, role: 'viewer',
      city: id === '42' ? '北京' : '杭州', travel_days: 1, plan, quality: {} } } })
  })
  await page.route('**/api/trips/*/checks/latest*', route => route.fulfill({ json: { data: { status: 'never_checked', risks: [] } } }))
  await page.route('**/api/trips/*/commitments', route => route.fulfill({ json: { data: [] } }))
  await page.route('**/api/trips/*/expenses', route => route.fulfill({ json: { data: { expenses: [], summary: {} } } }))
  await page.goto('/trips/42/operations')
  await expect(page.getByRole('heading', { name: '北京 · 执行工作台' })).toBeVisible()
  await navigateByHistory(page, '/trips/43/operations')
  await expect(page.getByRole('heading', { name: '杭州 · 执行工作台' })).toBeVisible()
  expect(reads).toEqual(['42', '43'])
})

test('a focused draft keeps its original version and cannot be replaced by AI after conflict', async ({ page }) => {
  await page.addInitScript(plan => {
    sessionStorage.setItem('access_token', 'fixture-browser-token')
    sessionStorage.setItem('tripPlanId', '42')
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
  }, plan)
  await page.route('https://*.amap.com/**', route => route.abort())
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ status: 404 }))
  let version = 3
  const versions: string[] = []
  await page.route('**/api/history/42', route => {
    if (route.request().method() === 'PUT') {
      versions.push(route.request().headers()['if-match'])
      return route.fulfill({ status: 409, json: { message: 'VERSION_CONFLICT' } })
    }
    return route.fulfill({ json: { success: true, data: { plan, version, quality: {} } } })
  })
  await page.route('**/api/trips/42/planning-input', route => route.fulfill({
    json: { data: { planning_input: planning, planning_revision: 4, trip_version: version } }
  }))
  await page.goto('/result')
  const revise = page.getByRole('button', { name: 'AI 重新安排' })
  await expect(revise).toBeVisible()
  await page.getByRole('button', { name: /编辑行程/ }).click()
  version++
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByText(/其他页面已修改行程/)).toBeVisible()
  await page.getByRole('button', { name: /保存修改/ }).click()
  await expect(page.getByText(/其它页面已修改行程/)).toBeVisible()
  await expect(revise).toHaveCount(0)
  await page.reload()
  await expect(page.getByText(/当前修改尚未保存/)).toBeVisible()
  await expect(revise).toHaveCount(0)
  await page.getByRole('button', { name: /编辑行程/ }).click()
  await page.getByRole('button', { name: /保存修改/ }).click()
  await expect.poll(() => versions).toEqual(['3', '3'])
})

test('workspace refresh keeps both drafts and their versions until access is revoked', async ({ page }) => {
  await page.addInitScript(() => sessionStorage.setItem('access_token', 'fixture-browser-token'))
  let version = 3
  const writes: string[] = []
  await page.route('**/api/trips/42/**', route => {
    const path = new URL(route.request().url()).pathname
    if (route.request().method() === 'PUT') {
      writes.push(route.request().headers()['if-match'])
      return route.fulfill({ status: 409, json: { message: 'VERSION_CONFLICT' } })
    }
    if (path.endsWith('/workspace')) return version === 5
      ? route.fulfill({ status: 403, json: { message: '访问权限已变化' } })
      : route.fulfill({ json: { data: { version, role: 'owner', travel_days: 1, city: plan.city, plan } } })
    if (path.endsWith('/planning-input')) return route.fulfill({ json: { data: { planning_input: planning, planning_revision: 4, trip_version: version } } })
    return route.fulfill({ json: { data: path.endsWith('/latest') ? { status: 'never_checked', risks: [] } : [], summary: {} } })
  })
  await page.goto('/trips/42/operations')
  const tab = page.getByRole('tab', { name: '时间与约束' })
  await tab.click()
  const time = page.getByLabel('每日最早出发', { exact: true })
  await time.fill('08:30')
  await page.getByRole('tab', { name: '同行协作' }).click()
  const description = page.getByPlaceholder('当天主题或安排说明')
  await description.fill('保留草稿')
  version++
  const refreshed = page.waitForResponse('**/api/trips/42/commitments')
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await refreshed
  await expect(description).toHaveValue('保留草稿')
  await page.getByRole('button', { name: '保存顺序' }).click()
  await expect(page.getByText('VERSION_CONFLICT').first()).toBeVisible()
  await tab.click()
  await expect(time).toHaveValue('08:30')
  await page.getByTestId('planning-save').click()
  await expect(page.getByText(/行程或输入已变化/)).toBeVisible()
  expect(writes).toEqual(['3', '3'])
  version++
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(tab).toHaveCount(0)
})

for (const status of [200, 503, 403]) {
  test(`entering edit mode while export verification is pending (${status}) preserves the edit or revokes access`, async ({ page }) => {
    await openSavedPlan(page)
    let downloads = 0
    page.on('download', () => { downloads++ })
    const release = await delayResultRequest(page, 'history/42', async () => {
      await page.getByRole('button', { name: /导出行程/ }).click()
      await page.getByRole('menuitem').filter({ hasText: '导出离线网页' }).click()
    })
    await page.getByRole('button', { name: /编辑行程/ }).click()
    const description = page.locator('.attraction-card textarea').first()
    await description.fill('本地刚编辑的游览描述')
    await release({ status, json: status === 200 ? { success: true, data: { plan, version: 4, quality: {} } } : {} })
    if (status === 403) {
      await expect(page.getByText(/行程不存在或访问权限已变化/)).toBeVisible()
      expect(await page.evaluate(() => sessionStorage.getItem('tripPlanId'))).toBeNull()
    } else {
      await expect(description).toHaveValue('本地刚编辑的游览描述')
      await expect(page.getByText(/正在编辑行程，请完成编辑后重新导出/)).toBeVisible()
      expect(await page.evaluate(() => [sessionStorage.tripPlanId, sessionStorage.tripPlanVersion])).toEqual(['42', '3'])
    }
    expect(downloads).toBe(0)
  })
}

for (const status of [200, 409]) {
  test(`a pending itinerary save cannot erase a subsequent edit (${status})`, async ({ page }) => {
    await openSavedPlan(page)
    const edit = page.getByRole('button', { name: /编辑行程/ })
    const description = page.locator('.attraction-card textarea').first()
    await edit.click()
    await description.fill('第一笔已提交的编辑')
    const release = await delayResultRequest(page, 'history/42', () => page.getByRole('button', { name: /保存修改/ }).click())
    await expect(edit).toBeDisabled()
    const persisted = JSON.parse(await page.evaluate(() => sessionStorage.tripPlan))
    expect(persisted.days[0].attractions[0].description).toBe('第一笔已提交的编辑')
    await release({ status, json: status === 200 ? { success: true, version: 4, data: persisted } : { message: 'VERSION_CONFLICT' } })
    await expect(edit).toBeEnabled()
    await edit.click()
    await expect(description).toHaveValue('第一笔已提交的编辑')
    await description.fill('第二笔尚未提交的编辑')
    await expect(description).toHaveValue('第二笔尚未提交的编辑')
    expect(await page.evaluate(() => [sessionStorage.tripPlanVersion, sessionStorage.getItem('tripUnsaved')]))
      .toEqual(status === 200 ? ['4', null] : ['3', 'true'])
  })
}

for (const status of [200, 409]) {
  test(`activity state resolves before manual editing begins (${status})`, async ({ page }) => {
    await openSavedPlan(page)
    const edit = page.getByRole('button', { name: /编辑行程/ })
    const activity = page.getByTestId('activity-activity-1')
    const release = await delayResultRequest(page, 'trips/42/activities/activity-1/state',
      () => activity.getByRole('button', { name: '锁定安排' }).click())
    await expect(edit).toBeDisabled()
    await release({ status, json: status === 200 ? { data: {
      planning_input: { ...planning, locks: [{ activity_id: 'activity-1', mode: 'content' }] },
      planning_revision: 5, trip_version: 3, plan
    } } : { message: 'VERSION_CONFLICT' } })
    await expect(edit).toBeEnabled()
    if (status === 200) await expect(activity.getByText('已锁定')).toBeVisible()
    else await expect(activity.getByRole('button', { name: '锁定安排' })).toBeEnabled()
    await edit.click()
    await expect(page.locator('.attraction-card textarea').first()).toHaveValue('游览')
  })
}

test('dismissing a pending revision keeps later edits on the original trip', async ({ page }) => {
  await preparePreview(page)
  const release = await delayResultRequest(page, 'trip/tasks/revision', () => generatePreview(page))
  await page.getByRole('button', { name: '返回行程', exact: true }).click()
  await page.getByRole('button', { name: /编辑行程/ }).click()
  const description = page.locator('.attraction-card textarea').first()
  await description.fill('退出预览后编辑')
  await release({ json: { data: { status: 'succeeded', result: {
    success: true, id: 43, version: 1, data: { ...plan, overall_suggestions: '改排后的安排' },
    quality: { assistant_proposal_status: 'pending', assistant_conversation_id: 'preview' }
  } } } })
  await expect(description).toHaveValue('退出预览后编辑')
  expect(await page.evaluate(() => [sessionStorage.tripPlanId, sessionStorage.tripPlanVersion])).toEqual(['42', '3'])
})

for (const [path, data] of [
  ['assistant/conversations', { id: 'preview' }],
  ['assistant/conversations/preview/messages', { task_id: 'revision' }],
  ['trip/tasks/revision', { data: { status: 'cancelled', message: '已取消' } }]
] as const) {
  test(`a late response from ${path} leaves the new pending revision intact`, async ({ page }) => {
    await preparePreview(page)
    const release = await delayResultRequest(page, path, () => generatePreview(page))
    const newer = JSON.stringify({ key: 'newer', id: 'task-2', conversation: 'next' })
    await page.evaluate(value => sessionStorage.setItem('pendingRevision', value), newer)
    await release({ json: data })
    await expect(page.getByText('改排任务已切换，请到我的行程查看任务状态')).toBeVisible()
    expect(await page.evaluate(() => sessionStorage.getItem('pendingRevision'))).toBe(newer)
  })
}
