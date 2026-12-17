import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, openSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs'
import { delimiter, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptDir = dirname(fileURLToPath(import.meta.url))
const frontendDir = resolve(scriptDir, '..')
const repositoryRoot = resolve(frontendDir, '../..')
const runtimeDir = join(frontendDir, '.runtime')
const action = process.argv[2]
const service = process.argv[3]

const readProjectEnv = () => {
  const file = join(repositoryRoot, '.env')
  if (!existsSync(file)) return {}
  return Object.fromEntries(readFileSync(file, 'utf8').split(/\r?\n/)
    .map((line) => line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/))
    .filter(Boolean)
    .map(([, key, value]) => [key, value.replace(/^(['"])(.*)\1$/, '$2')]))
}

const env = { ...readProjectEnv(), ...process.env }
const specs = {
  backend: {
    port: Number(env.PY_STREMIO_API_PORT ?? 8765),
    command: env.PY_STREMIO_API_BIN ?? [
      join(repositoryRoot, 'venv', 'Scripts', 'py-stremio-api.exe'),
      join(repositoryRoot, '.venv', 'Scripts', 'py-stremio-api.exe'),
      join(repositoryRoot, 'venv', 'bin', 'py-stremio-api'),
      join(repositoryRoot, '.venv', 'bin', 'py-stremio-api'),
    ].find(existsSync) ?? 'py-stremio-api',
    args: [],
    cwd: repositoryRoot,
  },
  frontend: {
    port: Number(env.PY_STREMIO_FRONTEND_PORT ?? 5173),
    command: process.execPath,
    args: [join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js'), '--host', '127.0.0.1', '--port', String(env.PY_STREMIO_FRONTEND_PORT ?? 5173), '--strictPort'],
    cwd: frontendDir,
  },
}

const pidFile = (name) => join(runtimeDir, `${name}.json`)
const stop = (name) => {
  const file = pidFile(name)
  if (!existsSync(file)) {
    console.log(`${name}: no recorded process is running.`)
    return
  }
  const record = JSON.parse(readFileSync(file, 'utf8'))
  try {
    if (process.platform === 'win32') {
      const killer = spawn('taskkill', ['/PID', String(record.pid), '/T', '/F'], { stdio: 'ignore' })
      killer.once('exit', (code) => {
        if (code !== 0) console.log(`${name}: process ${record.pid} was already stopped.`)
      })
    } else {
      process.kill(-record.pid, 'SIGTERM')
    }
    console.log(`${name}: stopping process ${record.pid} (port ${record.port}).`)
  } catch (error) {
    if (error.code !== 'ESRCH') throw error
    console.log(`${name}: process ${record.pid} was already stopped.`)
  }
  unlinkSync(file)
}

if (action === 'run' && specs[service]) {
  const spec = specs[service]
  const childEnv = {
    ...env,
    PYTHONPATH: [repositoryRoot, env.PYTHONPATH].filter(Boolean).join(delimiter),
  }
  const args = service === 'frontend' ? [...spec.args, '--debug'] : spec.args
  if (service === 'backend') {
    childEnv.PY_STREMIO_API_RELOAD ??= 'true'
    childEnv.PY_STREMIO_DEBUG = 'true'
    childEnv.PY_STREMIO_API_LOG_LEVEL = 'debug'
    childEnv.PYTHONUNBUFFERED = '1'
  }
  console.log(`${service}: running in foreground with ${service === 'frontend' ? 'Vite debug' : 'Python and API debug'} output. Press Ctrl+C to stop.`)
  const child = spawn(spec.command, args, {
    cwd: spec.cwd,
    stdio: 'inherit',
    env: childEnv,
  })
  child.once('error', (error) => {
    console.error(`${service}: failed to start: ${error.message}`)
    process.exitCode = 1
  })
  child.once('exit', (code, signal) => {
    process.exitCode = signal ? 1 : (code ?? 1)
  })
} else if (action === 'stop') {
  const names = service === 'all' ? ['frontend', 'backend'] : [service]
  for (const name of names) {
    if (!specs[name]) throw new Error(`Unknown service: ${name}`)
    stop(name)
  }
} else if (action === 'start' && specs[service]) {
  const file = pidFile(service)
  if (existsSync(file) && readFileSync(file, 'utf8').trim()) {
    const existing = JSON.parse(readFileSync(file, 'utf8'))
    try {
      process.kill(existing.pid, 0)
      console.log(`${service}: already running as process ${existing.pid} on port ${existing.port}.`)
      process.exit(0)
    } catch (error) {
      if (error.code !== 'ESRCH') throw error
    }
  }
  mkdirSync(runtimeDir, { recursive: true })
  const spec = specs[service]
  const logPath = join(runtimeDir, `${service}.log`)
  const output = openSync(logPath, 'a')
  const child = spawn(spec.command, spec.args, {
    cwd: spec.cwd,
    detached: true,
    stdio: ['ignore', output, output],
    env: { ...env, PYTHONPATH: [repositoryRoot, env.PYTHONPATH].filter(Boolean).join(delimiter) },
  })
  child.once('error', (error) => {
    console.error(`${service}: failed to start: ${error.message}`)
    process.exitCode = 1
  })
  await new Promise((resolve, reject) => {
    child.once('spawn', resolve)
    child.once('error', reject)
  }).catch(() => {})
  if (!child.pid) process.exit(1)
  writeFileSync(file, JSON.stringify({ pid: child.pid, port: spec.port }))
  child.unref()
  await new Promise((resolve) => setTimeout(resolve, 750))
  if (child.exitCode !== null || child.signalCode !== null) {
    unlinkSync(file)
    console.error(`${service}: exited during startup. Check ${logPath} (port ${spec.port}).`)
    process.exitCode = 1
  } else {
    console.log(`${service}: started as process ${child.pid} on port ${spec.port}. Log: ${logPath}`)
  }
} else {
  throw new Error('Usage: node scripts/service.mjs <run|start|stop> <backend|frontend|all>')
}
