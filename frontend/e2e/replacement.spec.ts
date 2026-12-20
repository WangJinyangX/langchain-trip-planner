import { expect, test, type Page } from '@playwright/test'

test.use({ serviceWorkers: 'block' })

const plan = {
  city: '北京', start_date: '2026-09-14', end_date: '2026-09-15', overall_suggestions: '离线测试', weather_info: [],
  days: ['首日景点', '次日原景点'].map((name, index) => ({
    day_index: index, date: index ? '2026-09-15' : '2026-09-14', description: name,
    transportation: '步行', accommodation: '无需住宿', meals: [],
    attractions: [{
      activity_id: index ? 'activity-2' : 'activity-1', poi_id: index ? 'P2' : 'P1',
      name, address: '北京', location: { longitude: 116.4 + index * 0.01, latitude: 39.9 },
      visit_duration: 90, description: '离线行程'
    }]
  }))
}
const candidate = { id: 'P3', name: '次日候选景点', address: '北京市东城区', type: '景点', photos: [],
  location: { longitude: 116.42, latitude: 39.91 }, opening_hours: '09:00-17:00' }

async function openReplacement(page: Page, baseURL: string, state: 'open' | 'locked' | 'completed' | 'stale' | 'unavailable') {
  const origin = new URL(baseURL).origin
  const writes: string[] = []
  const planning = {
    timezone: 'Asia/Shanghai', day_start: '09:00', day_end: '20:00', day_windows: [], city_segments: [],
    commitments: [], hotel_stays: [], meal_windows: [], opening_windows: [], budget_mode: 'estimate',
    locks: state === 'locked' ? [{ activity_id: 'activity-2', mode: 'content' }] : [],
    completed_activity_ids: state === 'completed' ? ['activity-2'] : []
  }
  // The first day is today, so a deep link must explicitly select the second day.
  await page.clock.setFixedTime(new Date('2026-09-14T01:00:00Z'))
  await page.addInitScript(plan => {
    sessionStorage.setItem('access_token', 'fixture-browser-token')
    sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripPlanId', '42')
    sessionStorage.setItem('tripPlanVersion', '3')
  }, plan)
  await page.route('**/*', route => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    if (request.method() !== 'GET') {
      writes.push(request.method() + ' ' + url.pathname)
      return route.abort()
    }
    if (!url.pathname.startsWith('/api/')) return route.continue()
    switch (url.pathname) {
      case '/api/history/42':
        return route.fulfill({ json: { success: true, data: { plan, version: 3, quality: {} } } })
      case '/api/trips/42/planning-input':
        if (state === 'unavailable') return route.fulfill({ status: 503, json: { message: 'unavailable' } })
        return route.fulfill({ json: { data: { planning_input: planning, planning_revision: 4, trip_version: state === 'stale' ? 4 : 3 } } })
      case '/api/trips/42/checks/latest':
        return route.fulfill({ json: { data: [] } })
      case '/api/map/poi':
        return route.fulfill({ json: { success: true, data: [candidate] } })
      case '/api/poi/photo/image':
        return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg"/>' })
      default:
        return route.abort()
    }
  })
  await page.goto('/result?replace_poi=P2')
  return writes
}

async function expectSavedPlanUnchanged(page: Page, writes: string[]) {
  expect(await page.evaluate(() => ({
    plan: JSON.parse(sessionStorage.getItem('tripPlan')!),
    version: sessionStorage.getItem('tripPlanVersion'),
    unsaved: sessionStorage.getItem('tripUnsaved')
  }))).toEqual({ plan, version: '3', unsaved: null })
  expect(writes).toEqual([])
}

test('replace a day-two attraction by deep link, preview locally and discard the draft', async ({ page, baseURL }) => {
  const writes = await openReplacement(page, baseURL!, 'open')
  const original = page.locator('.attraction-card').filter({ hasText: '次日原景点' })
  const replacement = page.locator('.attraction-card').filter({ hasText: '次日候选景点' })
  const search = page.getByPlaceholder('输入景点名称')
  await expect(search).toBeVisible()
  await expect(original).toBeVisible()
  await search.fill('次日候选')
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await page.getByRole('button', { name: /^添\s*加$/ }).click()
  const review = page.getByRole('dialog', { name: '预览景点替换' })
  await expect(review).toContainText('原景点：次日原景点')
  await expect(review).toContainText('拟替换为：次日候选景点')
  await expect(original).toBeVisible()
  await expect(replacement).toHaveCount(0)
  await expectSavedPlanUnchanged(page, writes)
  await review.getByRole('button', { name: '确认加入编辑草稿' }).click()
  await expect(review).toBeHidden()
  await expect(replacement).toBeVisible()
  await expect(original).toHaveCount(0)
  await expect(page.locator('.attraction-card').filter({ hasText: '首日景点' })).toHaveCount(1)
  await expectSavedPlanUnchanged(page, writes)
  await page.getByRole('button', { name: /取消编辑/ }).click()
  await expect(original).toBeVisible()
  await expect(replacement).toHaveCount(0)
  await expect(page.getByRole('button', { name: /编辑行程/ })).toBeVisible()
  await expectSavedPlanUnchanged(page, writes)
})

for (const state of ['locked', 'completed'] as const) {
  test('a ' + state + ' activity cannot be replaced by a deep link', async ({ page, baseURL }) => {
    const writes = await openReplacement(page, baseURL!, state)
    await expect(page.getByText(/该安排已锁定或已完成/)).toBeVisible()
    await expect(page.getByPlaceholder('输入景点名称')).toBeHidden()
    await expect(page.getByRole('button', { name: /取消编辑/ })).toBeHidden()
    await expect(page.getByRole('button', { name: /编辑行程/ })).toBeVisible()
    const original = page.locator('.attraction-card').filter({ hasText: '次日原景点' })
    await expect(original).toBeVisible()
    await expectSavedPlanUnchanged(page, writes)
  })
}

for (const state of ['stale', 'unavailable'] as const) {
  test('replacement waits for matching constraints when planning input is ' + state, async ({ page, baseURL }) => {
    const writes = await openReplacement(page, baseURL!, state)
    await expect(page.getByText('无法确认当前行程的锁定或完成状态，请重新打开行程后再替换')).toBeVisible()
    await expect(page.getByPlaceholder('输入景点名称')).toBeHidden()
    await expect(page.getByRole('button', { name: /编辑行程/ })).toBeVisible()
    await expectSavedPlanUnchanged(page, writes)
  })
}
