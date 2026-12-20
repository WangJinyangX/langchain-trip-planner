import { defineConfig } from '@playwright/test'

const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:18080'
const loopback = [baseURL, process.env.PUBLIC_E2E_BASE_URL, process.env.TEST_MAILPIT_URL]
  .every(url => !url || ['localhost', '127.0.0.1', '[::1]'].includes(new URL(url).hostname))

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 60000,
  use: {
    baseURL,
    trace: 'retain-on-failure',
    // Local fixtures also open independent browser contexts. Keep map and photo hosts offline there too.
    launchOptions: loopback ? {
      args: ['--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1', '--no-proxy-server'],
    } : {},
  },
})
