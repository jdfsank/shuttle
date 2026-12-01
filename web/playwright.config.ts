import { defineConfig } from '@playwright/test'

const selectedBrowser = process.env.SHUTTLE_BROWSER ?? 'chromium'
const selectedViewport = process.env.SHUTTLE_VIEWPORT
const browserChannel = selectedBrowser === 'chrome' ? 'chrome' : undefined
const browserName =
  selectedBrowser === 'chrome'
    ? 'chromium'
    : (selectedBrowser as 'chromium' | 'firefox' | 'webkit')
const projects = selectedViewport
  ? [
      {
        name:
          selectedViewport === 'narrow'
            ? 'mobile-chromium'
            : 'desktop-chromium',
        use: {
          browserName,
          channel: browserChannel,
          isMobile: selectedViewport === 'narrow',
          hasTouch: selectedViewport === 'narrow',
          viewport:
            selectedViewport === 'narrow'
              ? { width: 390, height: 844 }
              : { width: 1440, height: 1000 },
        },
      },
    ]
  : [
      {
        name: 'desktop-chromium',
        use: {
          browserName,
          channel: browserChannel,
          viewport: { width: 1440, height: 1000 },
        },
      },
      {
        name: 'mobile-chromium',
        use: {
          browserName,
          channel: browserChannel,
          isMobile: true,
          hasTouch: true,
          viewport: { width: 390, height: 844 },
        },
      },
    ]

export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:4173', trace: 'retain-on-failure' },
  projects,
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
  },
})
