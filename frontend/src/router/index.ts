import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppShell from '@/components/layout/AppShell.vue'
import LoginPage from '@/pages/LoginPage.vue'
import PreviewPage from '@/pages/PreviewPage.vue'
import PlaybackPage from '@/pages/PlaybackPage.vue'
import ConfigPage from '@/pages/ConfigPage.vue'
import EventsPage from '@/pages/EventsPage.vue'
import InsightsPage from '@/pages/InsightsPage.vue'
import AuditPage from '@/pages/AuditPage.vue'
import SystemPage from '@/pages/SystemPage.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/preview' },
    { path: '/login', name: 'login', component: LoginPage, meta: { public: true } },
    {
      path: '/',
      component: AppShell,
      children: [
        { path: 'preview', name: 'preview', component: PreviewPage },
        { path: 'playback', name: 'playback', component: PlaybackPage },
        { path: 'config', name: 'config', component: ConfigPage },
        { path: 'events', name: 'events', component: EventsPage },
        { path: 'insights', name: 'insights', component: InsightsPage },
        { path: 'audit', name: 'audit', component: AuditPage },
        { path: 'system', name: 'system', component: SystemPage },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/preview' },
  ],
})

/**
 * 路由守卫：未登录跳转 Login；首登强制改密。
 * 前端仅做展示层收敛（SideNav / 页面按钮 / CapabilityGuide chips），
 * 不作最终权限裁决，后端对每个 REST 端点与工具调用强校验（FR-06 / 反模式门禁）。
 */
router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (to.meta.public) {
    if (auth.isLoggedIn && !auth.mustChangePassword && to.path === '/login') return '/preview'
    return true
  }
  if (!auth.initialized) await auth.fetchMe()
  if (!auth.isLoggedIn) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  if (auth.mustChangePassword) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  return true
})

export default router
