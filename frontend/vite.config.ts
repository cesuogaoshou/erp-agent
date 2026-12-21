import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig(({ mode }) => {
  const { ERP_API_TARGET } = loadEnv(mode, process.cwd(), 'ERP_')
  const proxy = {
    '/api': { target: ERP_API_TARGET || 'http://127.0.0.1:8000' },
  }
  return { plugins: [vue()], server: { proxy }, preview: { proxy } }
})
