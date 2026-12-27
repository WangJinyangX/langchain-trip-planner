import { isAxiosError } from 'axios'
import apiClient from './api'
import type { Location, POIInfo } from '@/types'

export function mapQuotaExceeded(error: unknown) {
  return isAxiosError(error) && error.response?.status === 429
    && ['USER_OUTBOUND_QUOTA', 'OUTBOUND_BUDGET_EXHAUSTED', 'CAMPAIGN_BUDGET_EXHAUSTED'].includes(error.response.data?.code)
}

export async function searchAttractionPOIs(city: string, keywords: string): Promise<POIInfo[]> {
  const response = await apiClient.get<{ success: boolean; data: POIInfo[] }>('/api/map/poi', {
    params: { city, keywords, citylimit: true }
  })
  if (!response.data.success) throw new Error('景点搜索失败')
  return response.data.data.filter(poi => poi.id && poi.location
    && Number.isFinite(poi.location.longitude) && Number.isFinite(poi.location.latitude))
}

export interface WalkingLeg {
  route_type: 'walking'
  distance: number
  expires_at: string
  duration: number
  polyline: [number, number][]
}

export async function walkingLeg(origin: Location, destination: Location, city: string, signal: AbortSignal) {
  const { data } = await apiClient.post<{ success: boolean; data: WalkingLeg }>('/api/map/route', {
    origin, destination, city, destination_city: city, route_type: 'walking'
  }, { signal, timeout: 15000 })
  const leg = data.data
  if (!data.success || leg?.route_type !== 'walking' || !Number.isFinite(leg.distance) || leg.distance < 0
    || !Number.isFinite(leg.duration) || leg.duration <= 0 || !(Date.parse(leg.expires_at) > Date.now())
    || !Array.isArray(leg.polyline) || leg.polyline.length < 2
    || !leg.polyline.every(point => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite)
      && Math.abs(point[0]) <= 180 && Math.abs(point[1]) <= 90)) throw new Error('步行轨迹不完整')
  return leg
}
