<template>
  <div id="app">
    <a-config-provider :theme="{ token: { colorPrimary: '#08695e' } }">
      <router-view v-slot="{ Component, route }">
        <transition name="page" mode="out-in">
          <component :is="Component" :key="route.params.id?.toString() ?? route.params.token?.toString()" />
        </transition>
      </router-view>
    </a-config-provider>
  </div>
</template>

<script setup lang="ts">
import { ConfigProvider as AConfigProvider } from 'ant-design-vue'
</script>

<style>
:root {
  --trip-text-on-dark: #f5f7ff;
  --trip-muted-on-dark: #d5def2;
  --trip-text-on-light: #202b40;
  --trip-muted-on-light: #58677d;
}

#app {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC',
    'Microsoft YaHei', 'Noto Sans SC', sans-serif;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  position: relative;
  z-index: 1;
  min-height: 100vh;
}

#app .ant-empty-description { color: var(--trip-muted-on-light); }
#app .ant-input::placeholder,
#app .ant-input-number-input::placeholder { color: #667085; }
#app .ant-select-selection-placeholder { color: #667085; }

body {
  margin: 0;
  min-height: 100vh;
  background: #143d39;
}

/* 玻璃拟态卡片 (各页面复用) */
.glass-card {
  background: rgba(255, 255, 255, 0.92) !important;
  backdrop-filter: blur(20px) saturate(150%);
  border: 1px solid rgba(255, 255, 255, 0.55) !important;
  box-shadow: 0 20px 50px rgba(2, 6, 23, 0.45);
}

/* 页面切换过渡动画 */
.page-enter-active,
.page-leave-active {
  transition: opacity 0.3s ease, transform 0.3s ease;
}
.page-enter-from {
  opacity: 0;
  transform: translateY(12px);
}
.page-leave-to {
  opacity: 0;
  transform: translateY(-12px);
}

/* 全局滚动条美化 */
::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}
::-webkit-scrollbar-track {
  background: transparent;
}
::-webkit-scrollbar-thumb {
  background: rgba(8, 105, 94, 0.45);
  border-radius: 4px;
}
::-webkit-scrollbar-thumb:hover {
  background: rgba(8, 105, 94, 0.75);
}
</style>
