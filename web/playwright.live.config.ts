import { defineConfig } from '@playwright/test'
import { existsSync } from 'node:fs'
import { dirname, resolve } from 'node:path'

const selectedBrowser = process.env.SHUTTLE_BROWSER ?? 'chromium'
const selectedViewport = process.env.SHUTTLE_VIEWPORT
const selectedPort = process.env.SHUTTLE_LIVE_PORT ?? '18765'
const python =
  process.env.SHUTTLE_PYTHON ??
  (existsSync(resolve('../.venv/bin/python'))
    ? resolve('../.venv/bin/python')
    : 'python3')
const nodeBin = dirname(process.env.SHUTTLE_NODE ?? process.execPath)
const browserChannel = selectedBrowser === 'chrome' ? 'chrome' : undefined
const browserName =
  selectedBrowser === 'chrome'
    ? 'chromium'
    : (selectedBrowser as 'chromium' | 'firefox' | 'webkit')
const viewports = selectedViewport ? [selectedViewport] : ['desktop', 'narrow']

const projects = viewports.map((viewport) => ({
  name: `${viewport}-${selectedBrowser}`,
  use: {
    browserName,
    channel: browserChannel,
    isMobile: viewport === 'narrow',
    hasTouch: viewport === 'narrow',
    viewport:
      viewport === 'narrow'
        ? { width: 390, height: 844 }
        : { width: 1440, height: 1000 },
  },
}))

export default defineConfig({
  testDir: './live',
  fullyParallel: false,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${selectedPort}`,
    trace: 'retain-on-failure',
  },
  projects,
  webServer: {
    command: `SHUTTLE_LIVE_PORT=${selectedPort} PATH=${nodeBin}:$PATH ./node_modules/.bin/tsc -b && PATH=${nodeBin}:$PATH ./node_modules/.bin/vite build && SHUTTLE_LIVE_PORT=${selectedPort} ${python} ../backend/tests/serve_live.py`,
    url: `http://127.0.0.1:${selectedPort}`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
})
