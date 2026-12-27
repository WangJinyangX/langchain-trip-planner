import { computed, ref, onBeforeUnmount, watch, type Ref } from 'vue'
import AMapLoader from '@amap/amap-jsapi-loader'
import { mapQuotaExceeded, walkingLeg, type WalkingLeg } from '@/services/map'
import type { TripPlan } from '@/types'

/** Own the SDK lifecycle and redraw whenever edited attractions change. */
export function useTripMap(plan: Ref<TripPlan | null>, selected: Ref<number>, editing: Ref<boolean>, now: Ref<number>) {
  const mapUnavailable = ref(false)

  const ready = ref(false)
  const walking = ref(false)
  const walkError = ref('')
  const walk = ref<WalkingLeg[]>([])
  const stops = computed(() => plan.value?.days[selected.value]?.attractions || [])
  const canWalk = computed(() => ready.value && !editing.value && stops.value.length > 1
    && stops.value.every(({ location }) => Number.isFinite(location?.longitude) && Number.isFinite(location?.latitude)))
  const distance = computed(() => (walk.value.reduce((sum, leg) => sum + leg.distance, 0) / 1000).toFixed(2))
  const minutes = computed(() => Math.ceil(walk.value.reduce((sum, leg) => sum + leg.duration, 0) / 60))
  let request: AbortController | null = null

  function resetWalk() {
    request?.abort()
    request = null
    walking.value = false
    walkError.value = ''
    walk.value = []
    redraw()
  }

  async function showWalk() {
    if (!canWalk.value || walking.value || !plan.value) return
    const city = plan.value.days[selected.value].city || plan.value.city
    const points = stops.value.map(stop => stop.location)
    const controller = new AbortController()
    request = controller
    walkError.value = ''
    walking.value = true
    const legs: WalkingLeg[] = []
    try {
      for (let i = 1; i < points.length; i++) {
        legs.push(await walkingLeg(points[i - 1], points[i], city, controller.signal))
        if (controller.signal.aborted) return
      }
      if (legs.some(leg => Date.parse(leg.expires_at) <= Date.now())) throw new Error('步行路线已过期')
      walk.value = legs
      redraw()
    } catch (error) {
      if (controller.signal.aborted) return
      walk.value = []
      walkError.value = mapQuotaExceeded(error)
        ? '地图调用额度已用完，已保留景点位置。' : '未取得完整步行路线，已保留景点位置。请稍后重试。'
      redraw()
    } finally {
      if (request === controller) {
        request = null
        walking.value = false
      }
    }
  }

  let map: any = null
  let sdk: any = null
  let overlays: any[] = []
  let observer: ResizeObserver | undefined
  let fitFrame = 0
  let disposed = false
  let pending: Promise<void> | null = null
  const escape = (value: string) => value.replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]!))

  function redraw() {
    if (!map || !sdk || !plan.value) return
    map.clearInfoWindow()
    map.clearMap()
    const markers: any[] = []
    plan.value.days.forEach((day, dayIndex) => {
      if (walk.value.length && selected.value !== dayIndex) return
      day.attractions.forEach((attraction, index) => {
        const { longitude, latitude } = attraction.location || {}
        if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) return
        const position = [longitude, latitude]
        const marker = new sdk.Marker({ position, title: attraction.name,
          label: { content: `${dayIndex + 1}-${index + 1}`, direction: 'top' } })
        const info = new sdk.InfoWindow({ content: `<div><strong>${escape(attraction.name)}</strong><p>${escape(attraction.address)}</p><p>${attraction.visit_duration} 分钟</p><p>${escape(attraction.description)}</p></div>` })
        marker.on('click', () => info.open(map, position))
        markers.push(marker)
      })
    })
    const lines = walk.value.map(leg => new sdk.Polyline({
      path: leg.polyline, strokeColor: '#1169d9', strokeWeight: 7, lineJoin: 'round', showDir: true,
      isOutline: true, outlineColor: '#ffffff', borderWeight: 2
    }))
    for (const line of lines) map.add(line)
    map.add(markers)
    overlays = [...markers, ...lines]
    fitOverlays()
  }

  function fitOverlays() {
    if (map && overlays.length) map.setFitView(overlays, true)
  }

  async function initMap() {
    if (disposed) return
    if (map) { redraw(); return }
    if (pending) return pending
    pending = (async () => {
      try {
        mapUnavailable.value = false
        sdk = await AMapLoader.load({ key: window.__TRIP_CONFIG__?.amapWebJsKey || import.meta.env.VITE_AMAP_WEB_JS_KEY, version: '2.0', plugins: ['AMap.Marker', 'AMap.Polyline', 'AMap.InfoWindow'] })
        const container = document.getElementById('amap-container')
        if (disposed || !container) return
        map = new sdk.Map('amap-container', { zoom: 12, center: [116.397128, 39.916527], resizeEnable: true })
        // The card also changes size when switching between column and row layouts.
        observer = new ResizeObserver(() => {
          cancelAnimationFrame(fitFrame)
          fitFrame = requestAnimationFrame(fitOverlays)
        })
        observer.observe(container)
        redraw()
        ready.value = true
      } catch {
        if (!disposed) mapUnavailable.value = true
      } finally { pending = null }
    })()
    return pending
  }

  function focusLocation(location: { longitude: number; latitude: number }, title: string) {
    if (!Number.isFinite(location?.longitude) || !Number.isFinite(location?.latitude)) return
    if (map && sdk) {
      const position = [location.longitude, location.latitude]
      map.setZoomAndCenter(15, position)
      new sdk.InfoWindow({ content: `<div><strong>${escape(title)}</strong></div>` }).open(map, position)
    }
  }

  // A focus refresh may replace the whole plan without changing any route input.
  const routeKey = computed(() => {
    const day = plan.value?.days[selected.value]
    return JSON.stringify([selected.value, day?.date, day?.city || plan.value?.city,
      stops.value.map(a => [a.poi_id, a.name, a.location?.longitude, a.location?.latitude])])
  })
  watch([routeKey, editing], resetWalk)
  watch(plan, redraw, { deep: true, flush: 'post' })
  watch(now, time => {
    if (walk.value.some(leg => Date.parse(leg.expires_at) <= time)) {
      resetWalk()
      walkError.value = '步行路线已过期，请重新查询。'
    }
  })
  onBeforeUnmount(() => {
    disposed = true
    request?.abort()
    observer?.disconnect()
    cancelAnimationFrame(fitFrame)
    map?.destroy()
    map = null
  })
  return { initMap, focusLocation, mapUnavailable, canWalk, stops, walk, walking, distance, minutes,
    walkError, showWalk, resetWalk }
}
