/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

const proxy = { '/api': { target: process.env.TENDERLENS_API_TARGET || 'http://127.0.0.1:8000', changeOrigin: true } }
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { strictPort: true, proxy },
  preview: { strictPort: true, proxy },
  test: { environment: 'jsdom', include: ['tests/**/*.test.tsx'], setupFiles: ['./tests/setup.ts'], maxWorkers: 2 },
})
