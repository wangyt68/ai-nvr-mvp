import { apiFetch, unwrap } from './client'
import type { PlaybackUrlData, RecordingSegment, TimeRangeMs } from '@/types/business'

export const playbackApi = {
  url(channelId: number, range: TimeRangeMs): Promise<PlaybackUrlData> {
    return apiFetch('POST', '/api/playback/url', {
      channel_id: channelId,
      time_range: range,
    }).then(unwrap)
  },

  recordings(channelId: number, range: TimeRangeMs): Promise<{ segments: RecordingSegment[] }> {
    const qs = new URLSearchParams({
      channel_id: String(channelId),
      start: String(range.start),
      end: String(range.end),
    })
    return apiFetch('GET', `/api/recordings?${qs}`).then(unwrap)
  },

  clip(channelId: number, range: TimeRangeMs): Promise<{ download_url: string }> {
    const qs = new URLSearchParams({
      channel_id: String(channelId),
      start: String(range.start),
      end: String(range.end),
    })
    return apiFetch('GET', `/api/playback/clip?${qs}`).then(unwrap)
  },
}
