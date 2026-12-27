import { installMapFixture } from './map-sdk-fixture'
import { test, expect } from '@playwright/test'

const attraction = { poi_id: 'P1', name: '原有景点', address: '北京', location: { longitude: 116.4, latitude: 39.9 }, visit_duration: 120, description: '原行程' }
const plan = { city: '北京', start_date: '2026-09-14', end_date: '2026-09-14', overall_suggestions: '测试',
  days: [{ date: '2026-09-14', day_index: 0, description: '第一天', transportation: '步行', accommodation: '无需住宿', attractions: [attraction], meals: [] }] }
const poi = { id: 'P2', name: '新增景点', address: '北京市东城区', location: { longitude: 116.41, latitude: 39.91 }, type: '景点', photos: [], opening_hours: '09:00-17:00' }

test.beforeEach(async ({ page }) => {
  await page.route('**/api/poi/photo/image*', route => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="30"/>' }))
  await installMapFixture(page)
  await page.addInitScript(plan => {
    if (!sessionStorage.getItem('tripPlan')) sessionStorage.setItem('tripPlan', JSON.stringify(plan))
    sessionStorage.setItem('tripQuality', JSON.stringify({ policy_version: 'constraints-v2', rules_passed: true }))
  }, plan)
})

test('add, prevent duplicates, redraw order, delete and cancel restore original plan', async ({ page }) => {
  await page.route('**/api/map/poi*', route => {
    expect(new URL(route.request().url()).searchParams.get('city')).toBe('北京')
    return route.fulfill({ json: { success: true, data: [poi] } })
  })
  await page.goto('/result')
  await page.getByRole('button', { name: /编辑行程/ }).click()
  await page.getByRole('button', { name: /添加景点/ }).click()
  await page.getByPlaceholder('输入景点名称').fill('新增')
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await page.getByRole('button', { name: /^添\s*加$/ }).click()
  await expect(page.locator('.attraction-card')).toHaveCount(2)
  await expect.poll(() => page.evaluate(() => (window as any).mapSnapshots?.at(-1))).toEqual(['原有景点', '新增景点'])
  await page.getByRole('button', { name: /添加景点/ }).click()
  await page.getByPlaceholder('输入景点名称').fill('新增')
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await expect(page.getByRole('button', { name: '已在行程中' })).toBeDisabled()
  await page.getByRole('button', { name: 'Close', exact: true }).click()
  await page.locator('.attraction-card').nth(1).getByRole('button', { name: '↑', exact: true }).click()
  await expect.poll(() => page.evaluate(() => (window as any).mapSnapshots.at(-1))).toEqual(['新增景点', '原有景点'])
  await page.locator('.attraction-card').first().getByRole('button', { name: '🗑️', exact: true }).click()
  await expect(page.locator('.attraction-card')).toHaveCount(1)
  await page.getByRole('button', { name: /取消编辑/ }).click()
  await expect(page.getByText('已通过生成时的规则检查', { exact: false })).toBeVisible()
  expect(await page.evaluate(() => JSON.parse(sessionStorage.getItem('tripPlan')!).days[0].attractions.length)).toBe(1)
})

test('search errors are recoverable and failed saves retain local additions with If-Match', async ({ page }) => {
  let searches = 0
  await page.route('**/api/map/poi*', route => {
    searches++
    if (searches === 1) return route.fulfill({ status: 503, json: { detail: 'unavailable' } })
    if (searches === 2) return route.fulfill({ status: 429, json: { code: 'USER_OUTBOUND_QUOTA' } })
    return route.fulfill({ json: { success: true, data: [poi] } })
  })
  await page.route('**/api/history/99', route => {
    expect(route.request().method()).toBe('PUT')
    expect(route.request().headers()['if-match']).toBe('3')
    expect(route.request().postDataJSON().days[0].attractions[1].poi_id).toBe('P2')
    return route.fulfill({ status: 409, json: { detail: 'version conflict' } })
  })
  await page.addInitScript(() => { sessionStorage.setItem('tripPlanId', '99'); sessionStorage.setItem('tripPlanVersion', '3') })
  await page.goto('/result')
  await page.getByRole('button', { name: /编辑行程/ }).click()
  await page.getByRole('button', { name: /添加景点/ }).click()
  await page.getByPlaceholder('输入景点名称').fill('新增')
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await expect(page.getByText('景点搜索失败，请稍后重试')).toBeVisible()
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await expect(page.getByText('地图调用额度已用完，暂时无法搜索景点')).toBeVisible()
  await page.getByRole('button', { name: /^搜\s*索$/ }).click()
  await page.getByRole('button', { name: /^添\s*加$/ }).click()
  await page.getByRole('button', { name: /保存修改/ }).click()
  await expect(page.getByText(/其它页面已修改行程/)).toBeVisible()
  expect(await page.evaluate(() => sessionStorage.getItem('tripUnsaved'))).toBe('true')
  expect(await page.evaluate(() => JSON.parse(sessionStorage.getItem('tripPlan')!).days[0].attractions[1].poi_id)).toBe('P2')
})

const walkDay = { ...plan.days[0], attractions: [attraction, { ...attraction, name: poi.name, location: poi.location },
  { ...attraction, name: '终点', location: { longitude: 116.42, latitude: 39.92 } }] }
const paths = [[[116.4, 39.9], [116.402, 39.901], [116.41, 39.91]], [[116.41, 39.91], [116.419, 39.911], [116.42, 39.92]]]
const leg = (polyline: number[][]) => ({ success: true, data: { route_type: 'walking', distance: 1800, duration: 1200, expires_at: new Date(Date.now() + 1800000).toISOString(), polyline } })

test('walking view requests every leg on demand, keeps turns and clears on edit', async ({ page }) => {
  const requests: any[] = []
  await page.route('**/api/map/route', route => {
    requests.push(route.request().postDataJSON())
    return route.fulfill({ json: leg(paths[requests.length - 1]) })
  })
  await page.goto('/result')
  await page.evaluate(plan => sessionStorage.setItem('tripPlan', JSON.stringify(plan)), { ...plan, days: [walkDay] })
  await page.reload()
  const walk = page.getByRole('button', { name: '查看步行路线' })
  await expect(walk).toBeEnabled({ timeout: 8000 })
  expect(requests).toHaveLength(0)
  await walk.click()
  await expect(page.locator('#map')).toContainText('3.60 公里 · 40 分钟')
  expect(requests).toEqual(walkDay.attractions.slice(1).map((stop, i) => ({
    origin: walkDay.attractions[i].location, destination: stop.location, route_type: 'walking', city: '北京', destination_city: '北京'
  })))
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual(paths)
  expect(await page.evaluate(() => (window as any).fitPaths)).toEqual(paths)
  await page.setViewportSize({ width: 390, height: 900 })
  await page.locator('#map').scrollIntoViewIfNeeded()
  await expect.poll(() => page.evaluate(() => (window as any).fittedWidth)).toBe(390)
  await expect(page.getByRole('button', { name: '全部景点' })).toBeInViewport()
  await page.getByRole('button', { name: '全部景点' }).click({ trial: true, timeout: 3000 })
  expect(await page.evaluate(() => (window as any).fitPaths)).toEqual(paths)
  expect(requests).toHaveLength(2)
  await page.getByRole('button', { name: /编辑行程/ }).click()
  await expect.poll(() => page.evaluate(() => (window as any).mapPaths)).toEqual([])
})

test('missing or invalid middle geometry never draws a partial walk, retry can be cancelled', async ({ page }) => {
  let count = 0
  let finish!: () => void
  const hold = new Promise<void>(resolve => { finish = resolve })
  await page.route('**/api/map/route', async route => {
    const n = ++count
    if (n === 3) await hold
    await route.fulfill({ json: leg(n === 2 ? [[181, 40], [116, 39]] : paths[0]) })
  })
  await page.goto('/result')
  await page.evaluate(plan => sessionStorage.setItem('tripPlan', JSON.stringify(plan)), { ...plan, days: [walkDay] })
  await page.reload()
  const walk = page.getByRole('button', { name: '查看步行路线' })
  await walk.click({ timeout: 8000 })
  await expect(page.locator('#map')).toContainText('未取得完整步行路线')
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual([])
  await walk.click()
  await expect.poll(() => count).toBe(3)
  await page.getByRole('button', { name: /编辑行程/ }).click()
  finish()
  await expect(walk).toBeDisabled()
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual([])
  expect(count).toBe(3)
})

test('changing the day drops pending legs and expired walks disappear without requerying', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.clock.install()
  const days = Array.from({ length: 11 }, (_, day_index) => ({
    ...walkDay, day_index, date: '2026-09-' + (14 + day_index)
  }))
  let count = 0
  let finish!: () => void
  const hold = new Promise<void>(resolve => { finish = resolve })
  await page.route('**/api/map/route', async route => {
    const n = ++count
    if (n === 1) await hold
    await route.fulfill({ json: leg(paths[(n - 1) % 2]) })
  })
  await page.goto('/result')
  await page.evaluate(plan => sessionStorage.setItem('tripPlan', JSON.stringify(plan)), { ...plan, days })
  await page.reload()
  const walk = page.getByRole('button', { name: '查看步行路线' })
  await walk.click()
  await expect.poll(() => count).toBe(1)
  await page.locator('#day-10 .day-title').click()
  finish()
  const day = page.getByLabel('步行路线日期')
  await expect(day).toHaveValue('10')
  await page.locator('#day-10 .day-title').click()
  await expect(day).toHaveValue('0')
  expect(errors).toEqual([])
  await day.selectOption('1')
  await walk.click()
  await expect(page.locator('#map')).toContainText('3.60 公里')
  await page.clock.fastForward(32 * 60 * 1000)
  await expect(page.locator('#map')).toContainText('步行路线已过期')
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual([])
  expect(count).toBe(3)
})

test('refreshing identical stops keeps the walk, changed coordinates clear it', async ({ page }) => {
  let savedDay = walkDay
  let version = 1
  let legs = 0
  await page.addInitScript(() => {
    sessionStorage.setItem('access_token', 'fixture-browser-token')
    sessionStorage.setItem('tripPlanId', '42')
  })
  await page.route('**/api/history/42', route => route.fulfill({ json: {
    success: true, data: { version, plan: { ...plan, days: [savedDay] } }
  } }))
  await page.route('**/api/trips/42/planning-input', route => route.fulfill({ json: { data: { trip_version: version } } }))
  // This signed-in trip also reads daily checks on initial load and focus refresh.
  // A fixture token must not reach the deployment's real authenticated endpoint.
  await page.route('**/api/trips/42/checks/latest?all_days=true', route =>
    route.fulfill({ json: { success: true, data: [] } }))
  await page.route('**/api/map/route', route => route.fulfill({ json: leg(paths[legs++]) }))
  await page.goto('/result')
  await page.getByRole('button', { name: '查看步行路线' }).click()
  await expect(page.locator('#map')).toContainText('3.60 公里')
  async function refresh() {
    const applied = page.waitForResponse('**/api/trips/42/planning-input')
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await applied
  }
  await refresh()
  await expect(page.locator('#map')).toContainText('3.60 公里')
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual(paths)
  savedDay = { ...walkDay, attractions: walkDay.attractions.map((stop, index) => index ? stop
    : { ...stop, location: { ...stop.location, latitude: 39.9002 } }) }
  version++
  await refresh()
  await expect(page.getByRole('button', { name: '查看步行路线' })).toBeEnabled()
  expect(await page.evaluate(() => (window as any).mapPaths)).toEqual([])
  expect(legs).toBe(2)
})
