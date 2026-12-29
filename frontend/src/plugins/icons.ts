import type { App } from 'vue'
import * as ElementPlusIconsVue from '@element-plus/icons-vue'

/** 全局注册 Element Plus 线性图标（16px / 20px, stroke 1.5px，对齐 MVP-01B §5.4） */
export function setupIcons(app: App): void {
  for (const [name, component] of Object.entries(ElementPlusIconsVue)) {
    app.component(name, component)
  }
}
