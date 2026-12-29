import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import type { App } from 'vue'

/** Element Plus 深色主题由 styles/index.css → element-dark.css 令牌覆盖（MVP-02 §1.2） */
export function setupElementPlus(app: App): void {
  app.use(ElementPlus, { locale: zhCn })
}
