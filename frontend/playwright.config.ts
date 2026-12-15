import { defineConfig } from '@playwright/test'

const python = process.env.TENDERLENS_PYTHON || (process.platform === 'win32' ? '../.venv/Scripts/python.exe' : '../.venv/bin/python')
export default defineConfig({
  testDir: './tests/browser',
  timeout: 240_000,
  expect: {timeout: 20_000},
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:4173',
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: [
    {command: `"${python}" ../tests/browser_server.py`, url: 'http://127.0.0.1:8769/openapi.json', timeout: 120_000},
    {command: 'npm run preview -- --port 4173 --configLoader runner', url: 'http://127.0.0.1:4173',
      env: {TENDERLENS_API_TARGET: 'http://127.0.0.1:8769'}, timeout: 120_000},
  ],
})
