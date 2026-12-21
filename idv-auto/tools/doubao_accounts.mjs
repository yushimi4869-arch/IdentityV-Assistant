#!/usr/bin/env node
/**
 * 豆包 CLI 账号池：列出 / 校验 / 切换登录账号，供 `tools/doubao_subagent.mjs` 在额度耗尽时自动换号。
 *
 * 机制（2026-12-07 实测确认）：
 *   · 登录态按 UID 分目录存放：`%LOCALAPPDATA%\doubao_cli\doubao-cli-pc-login\<uid>\`
 *   · 当前账号由**指针文件**决定：`%LOCALAPPDATA%\doubao_cli\doubao-cli-pc-login\account`
 *     内容形如 `{"format":1,"user_id":"<uid>"}`（40 字节、UTF-8 无 BOM、无换行）。
 *   · 改写该指针即可切换账号；切换后 `doubao auth status --verify` 立即生效。
 *   · 每个 UID 目录下的 `generation` 的 `state` 为 `active` 才可直接使用；
 *     `revoked` 表示会话已被吊销，必须重新 `doubao login`（扫码）后才能作为备用号。
 *
 * 安全边界：**只读写 `account` 指针文件**；绝不触碰 `device`、顶层 `generation`、
 * 各 UID 目录下的 `db_storage.json` / `session`。切换失败一律回滚原指针。
 */
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const LOGIN_DIR_NAME = 'doubao-cli-pc-login'
const STATE_REL = path.join('work', 'doubao_runs', 'account_state.json')

export function loginDir() {
  if (process.env.LOCALAPPDATA) {
    return path.join(process.env.LOCALAPPDATA, 'doubao_cli', LOGIN_DIR_NAME)
  }
  if (process.platform === 'darwin') {
    return path.join(process.env.HOME ?? '', 'Library/Application Support/doubao_cli', LOGIN_DIR_NAME)
  }
  return path.join(process.env.HOME ?? '', '.local/share/doubao_cli', LOGIN_DIR_NAME)
}

export function defaultExecutable() {
  if (process.env.LOCALAPPDATA) {
    return path.join(process.env.LOCALAPPDATA, 'doubao_cli', 'app', 'current', 'doubao.exe')
  }
  if (process.platform === 'darwin') {
    return path.join(process.env.HOME ?? '', 'Library/Application Support/doubao_cli/app/current/doubao')
  }
  return path.join(process.env.HOME ?? '', '.local/share/doubao_cli/app/current/doubao')
}

function accountFile() {
  return path.join(loginDir(), 'account')
}

function readJsonSafe(filePath) {
  try {
    return JSON.parse(readFileSync(filePath, 'utf8').replace(/^\uFEFF/, ''))
  } catch {
    return null
  }
}

export function currentAccount() {
  const obj = readJsonSafe(accountFile())
  const uid = obj?.user_id
  return uid ? String(uid) : ''
}

function readGeneration(uid) {
  return readJsonSafe(path.join(loginDir(), uid, 'generation'))
}

export function listAccounts() {
  const dir = loginDir()
  if (!existsSync(dir)) return []
  const current = currentAccount()
  const out = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (!entry.isDirectory() || !/^\d{6,24}$/.test(entry.name)) continue
    const uid = entry.name
    const gen = readGeneration(uid)
    out.push({
      uid,
      is_current: uid === current,
      state: String(gen?.state ?? 'unknown'),
      generation: String(gen?.generation ?? ''),
      has_session: existsSync(path.join(dir, uid, 'db_storage.json')),
    })
  }
  return out.sort((a, b) => a.uid.localeCompare(b.uid))
}

export function verifyAccount(executable = defaultExecutable()) {
  const exe = executable || defaultExecutable()
  let text = ''
  try {
    text = execFileSync(exe, ['auth', 'status', '--verify'], {
      encoding: 'utf8',
      timeout: 90_000,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
  } catch (err) {
    text = `${err?.stdout ?? ''}\n${err?.stderr ?? ''}`
  }
  const flat = String(text).trim()
  const uidMatch = flat.match(/用户\s*ID[：:]\s*(\d+)/)
  return {
    ok: /登录成功/.test(flat) && !/login_required/.test(flat),
    uid: uidMatch ? uidMatch[1] : '',
    text: flat.slice(0, 400),
  }
}

function writeAccountPointer(uid) {
  const body = `{"format":1,"user_id":"${uid}"}`
  writeFileSync(accountFile(), body, { encoding: 'utf8' })
}

/**
 * 切换当前登录账号。verify=true 时切换后立刻 `auth status --verify`，
 * 校验不通过则**回滚**原指针并返回 ok=false（不抛异常，便于上层继续试下一个号）。
 */
export function switchAccount(uid, { executable = defaultExecutable(), verify = true } = {}) {
  const target = String(uid ?? '').trim()
  if (!/^\d{6,24}$/.test(target)) {
    return { ok: false, uid: target, reason: 'invalid-uid', verify: null }
  }
  const original = currentAccount()
  if (original === target) {
    const v = verify ? verifyAccount(executable) : { ok: true, uid: target, text: '(未校验)' }
    return { ok: v.ok, uid: target, reason: v.ok ? 'already-current' : 'verify-failed', verify: v, rolled_back: false }
  }
  try {
    writeAccountPointer(target)
  } catch (err) {
    return { ok: false, uid: target, reason: `write-failed: ${err?.message ?? err}`, verify: null }
  }
  if (!verify) {
    return { ok: true, uid: target, reason: 'switched-unverified', verify: null, rolled_back: false }
  }
  const v = verifyAccount(executable)
  const ok = v.ok && (!v.uid || v.uid === target)
  if (!ok) {
    try {
      if (original) writeAccountPointer(original)
    } catch {
      // 回滚失败只保留在返回值里，由上层提示人工介入
    }
    return { ok: false, uid: target, reason: 'verify-failed', verify: v, rolled_back: true, restored: original }
  }
  return { ok: true, uid: target, reason: 'switched', verify: v, rolled_back: false }
}

const QUOTA_PATTERNS = [
  '本月额度已用完',
  '额度已用完',
  '额度不足',
  '升级到标准套餐',
  'paid_quota_exhausted',
  'total_quota_limit',
  'answer_quota_limit',
  'quota_limit',
]

export function isQuotaExhausted(text) {
  const t = String(text ?? '')
  if (!t) return false
  return QUOTA_PATTERNS.some((p) => t.includes(p))
}

export function statePath(workspace) {
  return path.join(workspace, STATE_REL)
}

export function loadState(workspace) {
  const obj = readJsonSafe(statePath(workspace))
  if (obj && typeof obj === 'object' && obj.accounts && typeof obj.accounts === 'object') {
    return obj
  }
  return { schema: 1, updated_at: '', last_used: '', accounts: {} }
}

export function saveState(workspace, state) {
  const filePath = statePath(workspace)
  mkdirSync(path.dirname(filePath), { recursive: true })
  state.updated_at = new Date().toISOString()
  writeFileSync(filePath, `${JSON.stringify(state, null, 2)}\n`, 'utf8')
  return filePath
}

function ensureEntry(state, uid) {
  if (!state.accounts[uid]) state.accounts[uid] = {}
  return state.accounts[uid]
}

export function markExhausted(workspace, uid, detail = '') {
  const state = loadState(workspace)
  const entry = ensureEntry(state, uid)
  entry.quota_exhausted_at = new Date().toISOString()
  entry.quota_exhausted_detail = String(detail ?? '').slice(0, 300)
  saveState(workspace, state)
  return state
}

export function markOk(workspace, uid) {
  const state = loadState(workspace)
  const entry = ensureEntry(state, uid)
  entry.last_ok_at = new Date().toISOString()
  state.last_used = uid
  saveState(workspace, state)
  return state
}

/** 选下一个可切换的账号：优先 active 且未标记额度耗尽，排除已试过的。 */
export function pickNextAccount({ exclude = [], workspace, requireActive = true } = {}) {
  const blocked = new Set(exclude.map(String))
  const state = workspace ? loadState(workspace) : { accounts: {} }
  const pool = listAccounts().filter((a) => !blocked.has(a.uid))
  const usable = requireActive ? pool.filter((a) => a.state === 'active') : pool
  if (!usable.length) return null
  const fresh = usable.filter((a) => !state.accounts?.[a.uid]?.quota_exhausted_at)
  return (fresh.length ? fresh : usable)[0]
}

function main() {
  const [, , cmd = 'list', arg] = process.argv
  if (cmd === 'list') {
    const workspace = process.cwd()
    const state = loadState(workspace)
    const accounts = listAccounts().map((a) => ({
      ...a,
      quota_exhausted_at: state.accounts?.[a.uid]?.quota_exhausted_at ?? null,
      last_ok_at: state.accounts?.[a.uid]?.last_ok_at ?? null,
    }))
    console.log(JSON.stringify({ ok: true, login_dir: loginDir(), current: currentAccount(), accounts }, null, 2))
    return
  }
  if (cmd === 'verify') {
    console.log(JSON.stringify({ ok: true, current: currentAccount(), verify: verifyAccount() }, null, 2))
    return
  }
  if (cmd === 'switch') {
    const res = switchAccount(arg)
    console.log(JSON.stringify(res, null, 2))
    if (!res.ok) process.exitCode = 1
    return
  }
  console.log(
    JSON.stringify(
      {
        ok: false,
        error: '用法: node tools/doubao_accounts.mjs list | verify | switch <uid>',
      },
      null,
      2,
    ),
  )
  process.exitCode = 1
}

const isMain =
  Boolean(process.argv[1]) &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))

if (isMain) {
  main()
}
