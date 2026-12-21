#!/usr/bin/env node
/**
 * IDV-auto 豆包 CLI 子智能体调度器。
 *
 * 优先复用 D:\TOOL\dsh-plugins\dsh-doubao-client\lib\cli-runner.mjs 导出的 CliRunner；
 * 若插件不存在则回退直接 spawn 原生 %LOCALAPPDATA%\doubao_cli\app\current\doubao.exe。
 *
 * 硬约束：
 *   - 必须使用 stdio: ['ignore', 'pipe', 'pipe']（防止非 TTY stdin 阻塞超时）；
 *   - 不清除系统代理环境变量（本机 CLI 依赖代理链路）；
 *   - 每次调用记录完整输入/输出/日志至 work/doubao_runs/<timestamp>_<tag>.json。
 */
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import {
  currentAccount,
  defaultExecutable as defaultAccountExecutable,
  isQuotaExhausted,
  listAccounts,
  loadState,
  markExhausted,
  markOk,
  pickNextAccount,
  statePath,
  switchAccount,
} from './doubao_accounts.mjs'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const DEFAULT_WORKSPACE = path.resolve(__dirname, '..')
const PLUGIN_RUNNER_PATH = 'D:/TOOL/dsh-plugins/dsh-doubao-client/lib/cli-runner.mjs'
const DEFAULT_MODEL = 'person-deepseek-v4-1-flash-261017'
const DEFAULT_EFFORT = 'max'
const DEFAULT_PERMISSION_MODE = 'always_allow'
const DEFAULT_TIMEOUT_MS = 900000

const READONLY_PREFIX = [
  '【只读子智能体硬约束】',
  '本次调用为纯只读核查/分析任务：',
  '1. 严禁修改、创建、覆盖或删除工作区内任何文件；',
  '2. 严禁向游戏发送任何键盘/鼠标真机输入；',
  '3. 仅可读取工作区文件或运行只读查询命令，并在回复中给出带依据的简洁结论。',
  '',
].join('\n')

function printHelp() {
  console.log(
    [
      '用法: node tools/doubao_subagent.mjs [选项]',
      '',
      '选项:',
      `  --model <id>              模型 ID（默认 ${DEFAULT_MODEL}）`,
      `  --effort <level>          推理档位（默认 ${DEFAULT_EFFORT}）`,
      `  --cwd <dir>               工作区路径（默认 ${DEFAULT_WORKSPACE}）`,
      `  --permission-mode <mode>  权限模式（默认 ${DEFAULT_PERMISSION_MODE}）`,
      `  --timeout-ms <ms>         超时毫秒（默认 ${DEFAULT_TIMEOUT_MS}）`,
      '  --executable <path>       自定义 doubao.exe 路径',
      '  --prompt <text>           直接传入提示词',
      '  --prompt-file <path>      从 UTF-8 文件读取提示词',
      '  --readonly                注入只读约束前缀',
      '  --tag <name>              落盘记录标签（默认 run）',
      '  --account <uid>           先切换到指定登录账号再执行（会改写 account 指针）',
      '  --no-auto-switch          额度耗尽时不自动切换账号（默认自动换号重试）',
      '  --accounts                只列出账号池状态并退出，不执行任务',
      '  -h, --help                显示帮助',
    ].join('\n'),
  )
}

function parseArgs(argv) {
  const opts = {
    model: DEFAULT_MODEL,
    effort: DEFAULT_EFFORT,
    cwd: DEFAULT_WORKSPACE,
    permissionMode: DEFAULT_PERMISSION_MODE,
    timeoutMs: DEFAULT_TIMEOUT_MS,
    executable: '',
    prompt: '',
    promptFile: '',
    readonly: false,
    tag: 'run',
    account: '',
    autoSwitch: true,
    accounts: false,
    help: false,
  }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    const nextValue = () => {
      if (i + 1 >= argv.length) {
        throw new Error(`参数 ${arg} 缺少取值`)
      }
      i += 1
      return argv[i]
    }
    if (arg === '-h' || arg === '--help') {
      opts.help = true
    } else if (arg === '--readonly') {
      opts.readonly = true
    } else if (arg === '--model') {
      opts.model = nextValue()
    } else if (arg === '--effort') {
      opts.effort = nextValue()
    } else if (arg === '--cwd') {
      opts.cwd = path.resolve(nextValue())
    } else if (arg === '--permission-mode') {
      opts.permissionMode = nextValue()
    } else if (arg === '--timeout-ms') {
      const parsed = Number(nextValue())
      if (!Number.isFinite(parsed) || parsed <= 0) {
        throw new Error('--timeout-ms 必须为正整数')
      }
      opts.timeoutMs = Math.floor(parsed)
    } else if (arg === '--executable') {
      opts.executable = nextValue()
    } else if (arg === '--prompt') {
      opts.prompt = nextValue()
    } else if (arg === '--prompt-file') {
      opts.promptFile = nextValue()
    } else if (arg === '--tag') {
      opts.tag = nextValue()
    } else if (arg === '--account') {
      opts.account = nextValue()
    } else if (arg === '--no-auto-switch') {
      opts.autoSwitch = false
    } else if (arg === '--accounts') {
      opts.accounts = true
    } else {
      throw new Error(`未知参数：${arg}`)
    }
  }
  return opts
}

function defaultCliExecutable() {
  if (process.env.LOCALAPPDATA) {
    return path.join(process.env.LOCALAPPDATA, 'doubao_cli', 'app', 'current', 'doubao.exe')
  }
  if (process.platform === 'darwin') {
    return path.join(process.env.HOME ?? '', 'Library/Application Support/doubao_cli/app/current/doubao')
  }
  if (process.platform === 'linux') {
    return path.join(process.env.HOME ?? '', '.local/share/doubao_cli/app/current/doubao')
  }
  return ''
}

function parseResultJson(stdout) {
  const lines = String(stdout ?? '').split(/\r?\n/)
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].trim()
    if (!line.startsWith('{')) continue
    try {
      const obj = JSON.parse(line)
      if (obj?.type === 'result') {
        return {
          text: String(obj.result?.content ?? ''),
          sessionId: String(obj.session_id ?? ''),
          isError: Boolean(obj.is_error),
        }
      }
    } catch {
      // 跳过非 JSON 行
    }
  }
  return null
}

class BuiltinCliRunner {
  constructor(options = {}) {
    this.executable = options.executable || defaultCliExecutable()
    this.workspace = options.workspace || process.cwd()
    this.effort = options.effort || DEFAULT_EFFORT
    this.permissionMode = options.permissionMode || DEFAULT_PERMISSION_MODE
    this.timeoutMs = options.timeoutMs || DEFAULT_TIMEOUT_MS
  }

  run(request) {
    if (!this.executable || !existsSync(this.executable)) {
      return Promise.reject(
        new Error(`找不到 doubao CLI 可执行文件：${this.executable || '未配置'}`),
      )
    }
    if (!existsSync(this.workspace)) {
      return Promise.reject(new Error(`工作区不存在：${this.workspace}`))
    }
    const args = [
      '-C',
      this.workspace,
      '--model',
      request.model,
      '--effort',
      request.effort || this.effort,
      '--permission-mode',
      this.permissionMode,
      '--output-format',
      'json',
      '-p',
      request.prompt,
    ]
    return new Promise((resolve, reject) => {
      const child = spawn(this.executable, args, {
        cwd: this.workspace,
        windowsHide: true,
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      let stdout = ''
      let stderr = ''
      let settled = false
      const finish = (fn, value) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        fn(value)
      }
      const timer = setTimeout(() => {
        child.kill()
        finish(reject, new Error(`CLI 任务超时（>${Math.round(this.timeoutMs / 1000)}s）`))
      }, this.timeoutMs)

      child.stdout?.on('data', (chunk) => {
        stdout += chunk.toString()
      })
      child.stderr?.on('data', (chunk) => {
        const text = chunk.toString()
        stderr += text
        for (const line of text.split(/\r?\n/)) {
          if (line.trim()) request.onLog?.(line.trim())
        }
      })
      child.on('error', (err) => {
        finish(reject, new Error(`启动 CLI 失败：${err.message}`))
      })
      child.on('close', (code) => {
        if (code !== 0) {
          finish(reject, new Error(`CLI 退出码 ${code}：${stderr.slice(-600)}`))
          return
        }
        const parsed = parseResultJson(stdout)
        if (!parsed) {
          finish(reject, new Error(`无法解析 CLI 输出：${stdout.slice(-600)}`))
          return
        }
        finish(resolve, parsed)
      })
    })
  }
}

async function createRunner(runnerConfig) {
  if (existsSync(PLUGIN_RUNNER_PATH)) {
    const mod = await import(pathToFileURL(PLUGIN_RUNNER_PATH).href)
    if (typeof mod?.CliRunner === 'function') {
      return { source: 'dsh-doubao-client', instance: new mod.CliRunner(runnerConfig) }
    }
  }
  return { source: 'builtin-fallback', instance: new BuiltinCliRunner(runnerConfig) }
}

function sanitizeTag(tag) {
  const cleaned = String(tag ?? 'run')
    .trim()
    .replace(/[^0-9A-Za-z._-]+/g, '_')
    .replace(/^[._-]+|[._-]+$/g, '')
  return cleaned || 'run'
}

function writeRunRecord({ workspace, tag, payload }) {
  const dir = path.join(workspace, 'work', 'doubao_runs')
  mkdirSync(dir, { recursive: true })
  const stamp = new Date().toISOString().replace(/[:.]/g, '-')
  const filePath = path.join(dir, `${stamp}_${sanitizeTag(tag)}.json`)
  writeFileSync(filePath, `${JSON.stringify(payload, null, 2)}\n`, 'utf8')
  return filePath
}

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  if (opts.help) {
    printHelp()
    return
  }

  const cliExecutable = opts.executable || defaultCliExecutable()

  if (opts.accounts) {
    const state = loadState(opts.cwd)
    console.log(
      JSON.stringify(
        {
          ok: true,
          current: currentAccount(),
          state_path: statePath(opts.cwd),
          accounts: listAccounts().map((a) => ({
            ...a,
            quota_exhausted_at: state.accounts?.[a.uid]?.quota_exhausted_at ?? null,
            last_ok_at: state.accounts?.[a.uid]?.last_ok_at ?? null,
          })),
        },
        null,
        2,
      ),
    )
    return
  }

  let basePrompt = opts.prompt
  if (opts.promptFile) {
    const filePath = path.resolve(opts.promptFile)
    basePrompt = readFileSync(filePath, 'utf8').replace(/^\uFEFF/, '')
  }
  if (!String(basePrompt ?? '').trim()) {
    throw new Error('必须提供 --prompt 或 --prompt-file')
  }
  const finalPrompt = opts.readonly ? `${READONLY_PREFIX}${basePrompt}` : basePrompt

  const { source, instance } = await createRunner({
    executable: opts.executable,
    workspace: opts.cwd,
    effort: opts.effort,
    permissionMode: opts.permissionMode,
    timeoutMs: opts.timeoutMs,
  })

  const startedAt = Date.now()
  const logs = []
  const accountAttempts = []
  let result = null
  let errorInfo = null
  let quotaExhausted = false
  let usedAccount = currentAccount()

  if (opts.account) {
    const sw = switchAccount(opts.account, { executable: cliExecutable, verify: true })
    accountAttempts.push({
      uid: opts.account,
      action: 'explicit',
      ok: sw.ok,
      reason: sw.reason,
      verify: sw.verify?.text ?? '',
    })
    if (!sw.ok) {
      throw new Error(`切换到账号 ${opts.account} 失败（${sw.reason}）：${sw.verify?.text ?? ''}`)
    }
    usedAccount = opts.account
  }

  const activePool = listAccounts().filter((a) => a.state === 'active').length
  const maxTries = opts.autoSwitch ? Math.max(1, activePool) : 1
  const tried = new Set([usedAccount])

  for (let attempt = 0; attempt < maxTries; attempt += 1) {
    try {
      result = await instance.run({
        prompt: finalPrompt,
        model: opts.model,
        effort: opts.effort,
        onLog: (line) => {
          logs.push(line)
        },
      })
      errorInfo = null
    } catch (err) {
      errorInfo = {
        name: err?.name || 'Error',
        code: err?.code || null,
        message: err?.message || String(err),
      }
      result = null
    }

    quotaExhausted =
      isQuotaExhausted(result?.text ?? '') || isQuotaExhausted(errorInfo?.message ?? '')
    if (!quotaExhausted) break

    markExhausted(opts.cwd, usedAccount, result?.text ?? errorInfo?.message ?? '')
    logs.push(`[account] 账号 ${usedAccount} 额度耗尽（第 ${attempt + 1} 次尝试）`)
    if (!opts.autoSwitch) break

    const next = pickNextAccount({ exclude: [...tried], workspace: opts.cwd, requireActive: true })
    if (!next) {
      logs.push('[account] 账号池已无可用备用账号（其余账号 generation=revoked，需先 doubao login）')
      break
    }
    const sw = switchAccount(next.uid, { executable: cliExecutable, verify: true })
    accountAttempts.push({
      uid: next.uid,
      action: 'auto-switch',
      ok: sw.ok,
      reason: sw.reason,
      verify: sw.verify?.text ?? '',
    })
    tried.add(next.uid)
    if (!sw.ok) {
      logs.push(`[account] 切换到备用账号 ${next.uid} 失败（${sw.reason}），尝试下一个`)
      continue
    }
    usedAccount = next.uid
    logs.push(`[account] 已切换到备用账号 ${next.uid}，重试任务`)
  }

  if (result && !errorInfo && !result.isError && !quotaExhausted) {
    markOk(opts.cwd, usedAccount)
  }

  const elapsedMs = Date.now() - startedAt
  const ok = !errorInfo && Boolean(result) && !result.isError && !quotaExhausted
  const recordPayload = {
    schema: 1,
    timestamp: new Date().toISOString(),
    runner_source: source,
    ok,
    readonly: opts.readonly,
    model: opts.model,
    effort: opts.effort,
    workspace: opts.cwd,
    permission_mode: opts.permissionMode,
    timeout_ms: opts.timeoutMs,
    elapsed_ms: elapsedMs,
    session_id: result?.sessionId ?? '',
    is_error: result?.isError ?? true,
    account: usedAccount,
    account_attempts: accountAttempts,
    quota_exhausted: quotaExhausted,
    auto_switch: opts.autoSwitch,
    prompt: finalPrompt,
    text: result?.text ?? '',
    error: errorInfo,
    stderr_logs: logs,
  }
  const recordPath = writeRunRecord({
    workspace: opts.cwd,
    tag: opts.tag,
    payload: recordPayload,
  })

  const summary = {
    ok,
    runner_source: source,
    model: opts.model,
    effort: opts.effort,
    workspace: opts.cwd,
    elapsed_ms: elapsedMs,
    session_id: recordPayload.session_id,
    is_error: recordPayload.is_error,
    account: usedAccount,
    quota_exhausted: quotaExhausted,
    account_attempts: accountAttempts,
    record_path: recordPath,
    text: recordPayload.text,
    error: errorInfo,
  }
  console.log(JSON.stringify(summary, null, 2))
  if (!ok) {
    process.exitCode = 1
  }
}

main().catch((err) => {
  console.error(
    JSON.stringify(
      {
        ok: false,
        error: {
          name: err?.name || 'Error',
          message: err?.message || String(err),
        },
      },
      null,
      2,
    ),
  )
  process.exitCode = 1
})
