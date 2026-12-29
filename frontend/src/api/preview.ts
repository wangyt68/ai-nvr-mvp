import { apiFetch, unwrap } from './client'
import type { StreamUrlData, StreamUrlsData } from '@/types/business'

export const previewApi = {
  /** 返回短时效 HTTP-FLV 鉴权 URL（MVP-02 §5，有效期约 5min） */
  url(channelId: number): Promise<StreamUrlData> {
    return apiFetch('POST', '/api/preview/url', { channel_id: channelId }).then(unwrap)
  },

  layout(layout: 1 | 4 | 9, channelIds: number[]): Promise<StreamUrlsData> {
    return apiFetch('PUT', '/api/preview/layout', {
      layout,
      channel_ids: channelIds,
    }).then(unwrap)
  },
}
