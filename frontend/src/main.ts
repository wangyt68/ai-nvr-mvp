import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import { setupElementPlus } from './plugins/element-plus'
import { setupIcons } from './plugins/icons'
import './styles/index.css'

const app = createApp(App)
app.use(createPinia())
setupElementPlus(app)
setupIcons(app)
app.use(router)
app.mount('#app')
