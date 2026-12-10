import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { localePlugin } from './localePlugin'

export default defineConfig({
  base: '/admin/',
  plugins: [localePlugin(), react()],
  build: { outDir: 'dist', license: { fileName: 'assets/third-party-licenses.md' } },
  server: {
    proxy: { '/admin/api': 'http://127.0.0.1:8768' },
  },
})
