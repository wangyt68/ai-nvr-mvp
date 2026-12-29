import { apiFetch, unwrap } from './client'
import type { DeviceStatusData, StorageStatusData } from '@/types/business'

export const devicesApi = {
  status(): Promise<DeviceStatusData> {
    return apiFetch('GET', '/api/devices/status').then(unwrap)
  },
}

export const storageApi = {
  status(): Promise<StorageStatusData> {
    return apiFetch('GET', '/api/storage/status').then(unwrap)
  },
}
