// Starts the demo app, opens it in Chrome, and stops it again: what agents do to look at
// their work (.claude/running-the-app.md). Exits with an error if any of it fails.
const { spawn } = require('node:child_process')
const path = require('node:path')

const started = []

function start(name, cwd, command, args, env) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, detached: true })
  let log = ''
  for (const stream of [child.stdout, child.stderr]) stream.on('data', (data) => (log += data))
  started.push({ name, child, log: () => log })
}

async function ready(url) {
  for (let tries = 0; tries < 90; tries++) {
    if (await fetch(url).then((r) => r.ok, () => false)) return
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  throw new Error(`${url} didn't answer`)
}

async function main() {
  start('backend', 'backend', '.venv/bin/python', ['scripts/demo_server.py'])
  start('frontend', 'frontend', 'npx', ['vite', '--port', '5174', '--strictPort'], {
    VITE_CLERK_PUBLISHABLE_KEY: '',
    GRE_API_TARGET: 'http://localhost:8001',
  })
  await ready('http://localhost:8001/api/health')
  await ready('http://localhost:5174')

  const { chromium } = require(path.join(process.env.BROWSER_DIR, 'node_modules/playwright-core'))
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    const page = await browser.newPage({ viewport: { width: 375, height: 667 } })
    await page.goto('http://localhost:5174')
    await page.getByText('Check-ins').waitFor({ timeout: 30000 }) // the Dashboard, with its data
  } finally {
    await browser.close()
  }
}

main()
  .then(
    () => console.log('The app and the browser both work.'),
    (error) => {
      console.log(`::error::The app or the browser can't run on this machine: ${error.message.split('\n')[0]}`)
      for (const { name, log } of started) console.log(`--- ${name}\n${log().slice(-3000)}`)
      process.exitCode = 1
    },
  )
  .finally(() => {
    for (const { child } of started) {
      try {
        process.kill(-child.pid)
      } catch {
        // already stopped
      }
    }
  })
