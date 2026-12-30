import { useCallback, useEffect, useState } from "react";
import { bridge } from "./bridge";
import SettingRow, { SettingGroup } from "./SettingRow";
import type {
  ChildSessionAutoStartMode,
  ChildSessionEnvReport,
  ChildSessionHostState,
  ChildSessionSettings,
  RuntimeSessionInfo,
  Settings,
} from "./types";
import "./childSession.css";

export const DEFAULT_CHILD_SESSION_SETTINGS: ChildSessionSettings = {
  auto_launch_game: false,
  auto_start_journal: false,
  auto_start_mode: "off",
  start_muted: true,
  default_input_locked: true,
};

export default function ChildSessionPage({
  language,
  settings,
  onSettingsChange,
  runtimeSession,
  onNotice,
  onLog,
}: {
  language: Settings["app"]["language"];
  settings: Settings;
  onSettingsChange: (patch: Partial<ChildSessionSettings>) => void;
  runtimeSession: RuntimeSessionInfo;
  onNotice: (message: string, error?: boolean, details?: string) => void;
  onLog: (message: string) => void;
}) {
  const zh = language === "zh-CN";
  const cfg: ChildSessionSettings = {
    ...DEFAULT_CHILD_SESSION_SETTINGS,
    ...settings.child_session,
  };
  const autoStartMode: ChildSessionAutoStartMode =
    cfg.auto_start_mode === "off" || cfg.auto_start_mode === "journal" || cfg.auto_start_mode === "queue"
      ? cfg.auto_start_mode
      : cfg.auto_start_journal
        ? "journal"
        : "off";

  const [envReport, setEnvReport] = useState<ChildSessionEnvReport | null>(null);
  const [envLoading, setEnvLoading] = useState(true);
  const [envError, setEnvError] = useState("");
  const [hostState, setHostState] = useState<ChildSessionHostState | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);

  const refreshEnv = useCallback(async () => {
    setEnvLoading(true);
    setEnvError("");
    try {
      const report = await bridge.childSessionCheckEnv();
      setEnvReport(report);
    } catch (error) {
      setEnvError(String(error));
    } finally {
      setEnvLoading(false);
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      setHostState(await bridge.childSessionStatus());
    } catch {
      // Non-fatal: keep last status when polling.
    }
  }, []);

  useEffect(() => {
    void refreshEnv();
    if (runtimeSession.in_child_session) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await bridge.childSessionStatus();
        if (active) setHostState(next);
      } catch {
        // Ignore transient poll errors.
      } finally {
        if (active) timer = setTimeout(() => void poll(), 1200);
      }
    };
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [refreshEnv, runtimeSession.in_child_session]);

  const runAction = async (
    key: string,
    action: () => Promise<unknown>,
    successMsg?: string,
  ) => {
    if (busyAction) return;
    setBusyAction(key);
    try {
      await action();
      await refreshStatus();
      if (successMsg) {
        onNotice(successMsg);
        onLog(successMsg);
      }
    } catch (error) {
      const msg = String(error);
      onNotice(zh ? "桌面分身操作失败" : "Desktop clone action failed", true, msg);
    } finally {
      setBusyAction(null);
    }
  };

  const phase = hostState?.phase ?? "idle";
  const isActive = phase === "connecting" || phase === "connected";
  const isOrphan = phase === "orphan";
  const hasBlockingEnvError = envReport?.items.some((item) => item.status === "error") ?? false;
  const statusDot =
    phase === "connected"
      ? "running"
      : phase === "connecting"
        ? "starting"
        : phase === "error" || phase === "orphan"
          ? "error"
          : "stopped";

  const statusText = (() => {
    if (phase === "connected") {
      const sid = hostState?.session_id != null ? ` #${hostState.session_id}` : "";
      if (hostState?.hidden) {
        return zh ? `运行中（已隐藏后台）· 会话${sid}` : `Running in background · Session${sid}`;
      }
      return zh ? `运行中 · 会话${sid} · 1920×1080` : `Running · Session${sid} · 1920×1080`;
    }
    if (phase === "connecting") return zh ? "正在建立分身连接…" : "Connecting child session…";
    if (phase === "orphan") {
      const sid = hostState?.session_id != null ? ` #${hostState.session_id}` : "";
      return zh ? `后台残留会话${sid}` : `Detached child session${sid}`;
    }
    if (phase === "error") return zh ? "连接异常" : "Connection error";
    return zh ? "未启动" : "Stopped";
  })();

  if (runtimeSession.in_child_session) {
    return (
      <section className="child-session-page">
        <section className="panel child-session-hero">
          <div className="child-session-hero-head">
            <div className="child-session-hero-copy">
              <h2>{zh ? "当前正在桌面分身中运行" : "Running inside desktop clone"}</h2>
              <p>
                {zh
                  ? `本助手运行在独立 Windows 子会话 #${runtimeSession.session_id}，游戏输入与主桌面隔离。`
                  : `This assistant runs in isolated Windows Child Session #${runtimeSession.session_id}; game input stays off your primary desktop.`}
              </p>
            </div>
            <span className="child-session-status-badge">
              <span className="dot running" aria-hidden="true" />
              {zh ? `分身会话 #${runtimeSession.session_id}` : `Child session #${runtimeSession.session_id}`}
            </span>
          </div>
          <div className="child-session-banner is-info" role="status">
            <span>
              {zh
                ? "子会话不能嵌套。隐藏、静音或注销请回到外层预览窗或主桌面 IVA。"
                : "Child sessions cannot be nested. Hide, mute or log off from the host preview or primary desktop IVA."}
            </span>
          </div>
        </section>
      </section>
    );
  }

  return (
    <section className="child-session-page">
      <section className="panel child-session-hero">
        <div className="child-session-hero-head">
          <div className="child-session-hero-copy">
            <h2>{zh ? "IVA 专用远程桌面分身" : "IVA Desktop Clone (Child Session)"}</h2>
            <p>
              {zh
                ? "在本机独立桌面运行第五人格与 IVA，键鼠和窗口焦点与主桌面完全隔离。"
                : "Runs Identity V and IVA in an isolated local desktop, fully separate from your primary keyboard, mouse and focus."}
            </p>
          </div>
          <span className="child-session-status-badge" role="status" aria-live="polite">
            <span className={`dot ${statusDot}`} aria-hidden="true" />
            {statusText}
          </span>
        </div>

        {hostState?.last_error && (
          <div className="child-session-banner is-error" role="alert">
            <span>{hostState.last_error}</span>
          </div>
        )}

        {settings.game_window.resolution !== "1920x1080" && (
          <div className="child-session-banner is-warn" role="status">
            <span>
              {zh
                ? `当前游戏窗口为 ${settings.game_window.resolution}；加页手记需要 1920×1080，请先在「设置 → 游戏窗口」中调整。`
                : `Game window is ${settings.game_window.resolution}; Journal requires 1920×1080. Change it in Settings → Game window.`}
            </span>
          </div>
        )}

        <div className="child-session-actions">
          <div className="child-session-actions-secondary">
            {isActive && (
              <>
                <button
                  disabled={!!busyAction}
                  onClick={() =>
                    void runAction(
                      "mute",
                      () => bridge.childSessionToggleMute(),
                    )
                  }
                >
                  {hostState?.muted
                    ? zh ? "声音：已静音（点击开声）" : "Audio: Muted (Unmute)"
                    : zh ? "声音：已开启（点击静音）" : "Audio: On (Mute)"}
                </button>
                <button
                  disabled={!!busyAction}
                  onClick={() =>
                    void runAction(
                      "launch_iva",
                      () => bridge.childSessionLaunchIva(),
                      zh ? "已在分身内重新拉起 IVA" : "Launched IVA in child session",
                    )
                  }
                >
                  {zh ? "在分身内拉起 IVA" : "Launch IVA in clone"}
                </button>
              </>
            )}
            <button
              disabled={!!busyAction}
              onClick={() =>
                void runAction("shortcut", async () => {
                  const path = await bridge.childSessionCreateShortcut();
                  const msg = zh ? `已创建桌面快捷方式：${path}` : `Created desktop shortcut: ${path}`;
                  onNotice(msg);
                  onLog(msg);
                })
              }
            >
              {zh ? "创建桌面快捷方式" : "Create desktop shortcut"}
            </button>
          </div>
          <div className="child-session-actions-primary">
            {(isActive || isOrphan) && (
              <button
                className="danger"
                disabled={!!busyAction}
                onClick={() =>
                  void runAction(
                    "stop",
                    () => bridge.childSessionStop(),
                    zh ? "已发送注销分身指令" : "Child session logoff requested",
                  )
                }
              >
                {busyAction === "stop"
                  ? zh ? "正在注销…" : "Logging off…"
                  : zh ? "注销并关闭分身" : "Log off & close clone"}
              </button>
            )}
            {!isActive ? (
              <button
                className="primary"
                disabled={!!busyAction || hasBlockingEnvError}
                onClick={() =>
                  void runAction(
                    "start",
                    () => bridge.childSessionStart(cfg),
                    zh ? "已拉起桌面分身预览窗，正在建立子会话连接…" : "Launching desktop clone window…",
                  )
                }
              >
                {busyAction === "start"
                  ? zh ? "正在启动…" : "Starting…"
                  : isOrphan
                    ? zh ? "重新接管桌面分身" : "Reconnect desktop clone"
                    : zh ? "启动桌面分身" : "Start desktop clone"}
              </button>
            ) : (
              <button
                className="primary"
                disabled={!!busyAction}
                onClick={() =>
                  void runAction(
                    "visibility",
                    () => (hostState?.hidden ? bridge.childSessionShow() : bridge.childSessionHide()),
                    hostState?.hidden
                      ? zh ? "已恢复显示分身预览窗" : "Preview window restored"
                      : zh ? "已隐藏分身预览窗到后台，挂机继续运行" : "Preview hidden to background",
                  )
                }
              >
                {hostState?.hidden
                  ? zh ? "显示分身预览窗" : "Show preview window"
                  : zh ? "隐藏到后台" : "Hide to background"}
              </button>
            )}
          </div>
        </div>
      </section>

      <section className="panel">
        <h2>{zh ? "分身启动与衔接选项" : "Startup & automation options"}</h2>
        <p>{zh ? "开关自动保存，桌面快捷方式启动时同样生效。" : "Saved automatically and shared with the desktop shortcut."}</p>
        <SettingGroup>
          <SettingRow
            icon="game"
            title={zh ? "建连后自动启动第五人格" : "Auto-launch Identity V after connect"}
            description={
              zh
                ? "分身内启动 IVA 后自动打开第五人格。"
                : "Open Identity V after IVA starts in the clone."
            }
            language={language}
          >
            <input
              type="checkbox"
              role="switch"
              checked={cfg.auto_launch_game}
              onChange={(event) => onSettingsChange({ auto_launch_game: event.target.checked })}
            />
          </SettingRow>
          <SettingRow
            icon="play"
            title={zh ? "游戏就绪后选择自动开始的任务" : "Choose task to auto-start when game is ready"}
            description={
              zh
                ? "检测到游戏窗口后仅开始加页手记，或按已启用任务顺序自动开启队列。"
                : "Start Journal only, or run enabled tasks in queue order once the game window appears."
            }
            language={language}
          >
            <select
              aria-label={zh ? "游戏就绪后选择自动开始的任务" : "Choose task to auto-start when game is ready"}
              value={autoStartMode}
              onChange={(event) => {
                const mode = event.target.value as ChildSessionAutoStartMode;
                onSettingsChange({
                  auto_start_mode: mode,
                  auto_start_journal: mode !== "off",
                });
              }}
            >
              <option value="off">{zh ? "关闭" : "Off"}</option>
              <option value="journal">{zh ? "仅开始加页手记" : "Start Journal only"}</option>
              <option value="queue">{zh ? "自动按顺序开启任务队列" : "Auto-start enabled task queue"}</option>
            </select>
          </SettingRow>
          <SettingRow
            icon="monitor"
            title={zh ? "分身预览窗默认静音" : "Mute preview window by default"}
            description={
              zh
                ? "启动时默认静音，可随时切换。"
                : "Start muted; toggle anytime."
            }
            language={language}
          >
            <input
              type="checkbox"
              role="switch"
              checked={cfg.start_muted}
              onChange={(event) => onSettingsChange({ start_muted: event.target.checked })}
            />
          </SettingRow>
          <SettingRow
            icon="keyboard"
            title={zh ? "分身启动时默认禁用键鼠" : "Disable keyboard & mouse by default"}
            description={
              zh
                ? "启动分身时默认锁定主桌面键鼠转发，防鼠标被吸附；可在分身顶栏随时解锁。"
                : "Lock host keyboard/mouse forwarding on clone start to prevent cursor capture; toggle anytime in the toolbar."
            }
            language={language}
          >
            <input
              type="checkbox"
              role="switch"
              checked={cfg.default_input_locked ?? true}
              onChange={(event) => onSettingsChange({ default_input_locked: event.target.checked })}
            />
          </SettingRow>
        </SettingGroup>
      </section>

      <section className="panel">
        <div className="child-session-hero-copy">
          <h2>{zh ? "系统环境体检" : "Environment precheck"}</h2>
          <p>{zh ? "检查子会话、远程桌面服务与后台保活配置。" : "Checks Child Sessions, Remote Desktop and background keep-alive."}</p>
        </div>

        {envError && (
          <div className="child-session-banner is-error" role="alert">
            <span>{envError}</span>
          </div>
        )}

        {envLoading && !envReport ? (
          <p role="status">{zh ? "正在检查本机 Windows 子会话环境…" : "Checking Windows Child Session environment…"}</p>
        ) : (
          <div className="child-env-list">
            {(envReport?.items ?? []).map((item) => {
              const status = item.status === "ok" || item.status === "warn" ? item.status : "error";
              const tag =
                status === "ok"
                  ? zh ? "已就绪" : "Ready"
                  : status === "warn"
                    ? zh ? "可一键补齐" : "Auto-fixable"
                    : zh ? "不支持 / 冲突" : "Blocked";
              return (
                <div key={item.id} className="child-env-item">
                  <span className={`child-env-dot ${status}`} aria-hidden="true" />
                  <div className="child-env-copy">
                    <strong>{zh ? item.label_zh : item.label_en}</strong>
                    {status !== "ok" && <span>{zh ? item.detail_zh : item.detail_en}</span>}
                  </div>
                  <span className={`child-env-tag ${status}`}>{tag}</span>
                </div>
              );
            })}
          </div>
        )}

        <div className="child-session-actions is-end">
          <button disabled={envLoading || !!busyAction} onClick={() => void refreshEnv()}>
            {envLoading ? (zh ? "体检中…" : "Checking…") : zh ? "重新体检" : "Recheck"}
          </button>
          {envReport?.can_auto_fix && !hasBlockingEnvError && (
            <button
              className="primary"
              disabled={!!busyAction || envLoading}
              onClick={() =>
                void runAction("prepare", async () => {
                  const updated = await bridge.childSessionPrepareEnv();
                  setEnvReport(updated);
                  const msg = zh ? "系统分身环境已补齐就绪" : "Environment configured and ready";
                  onNotice(msg);
                  onLog(msg);
                })
              }
            >
              {busyAction === "prepare"
                ? zh ? "正在补齐…" : "Configuring…"
                : zh ? "一键补齐环境" : "Auto-fix environment"}
            </button>
          )}
        </div>
      </section>
    </section>
  );
}

