import { messageLanguage } from "./messageLanguage";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { createPortal } from "react-dom";
import { useDialog } from "./useDialog";
import { bridge, type LauncherStatus, type ComponentUpdateInfo, type ComponentUpdateProgress, type LoginAccountList } from "./bridge";
import AccountManagerTab from "./AccountManagerTab";
import ComponentUpdateDialog from "./ComponentUpdateDialog";
import type { Settings } from "./types";
import Icon from "./Icon";
import "./launcher.css";
import "./updates.css";

const skippedUpdatesKey = "idv-assistant:skipped-component-updates";
const heroKey = "idv-assistant:launcher-hero";
const lastLaunchKey = "idv-assistant:last-launch";
const defaultHero = "/launcher/hero-default.jpg";
const updateIds = (info: ComponentUpdateInfo) => [
  ...(info.available ? [`release:${info.version}`] : []),
];
const readSkippedUpdates = (): string[] => {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(skippedUpdatesKey) ?? "[]");
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
  } catch { return []; }
};
const readStoredHero = () => {
  try { return localStorage.getItem(heroKey) || defaultHero; } catch { return defaultHero; }
};
const readLastLaunch = (): number | null => {
  try {
    const value = Number(localStorage.getItem(lastLaunchKey));
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch { return null; }
};
const heroFromFile = (file: File): Promise<string> => new Promise((resolve, reject) => {
  const url = URL.createObjectURL(file);
  const image = new Image();
  image.onload = () => {
    const maxWidth = 1800;
    const maxHeight = 620;
    const scale = Math.min(1, maxWidth / image.width, maxHeight / image.height);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    if (!context) { URL.revokeObjectURL(url); reject(new Error("canvas unavailable")); return; }
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    URL.revokeObjectURL(url);
    try { resolve(canvas.toDataURL("image/jpeg", 0.86)); } catch (error) { reject(error); }
  };
  image.onerror = () => { URL.revokeObjectURL(url); reject(new Error("image decode failed")); };
  image.src = url;
});

function LauncherNotice({message, language}: {message: string; language: Settings["app"]["language"]}) {
  const [visible, setVisible] = useState<{message: string} | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const dismissed = useRef(false);
  const held = hovered || focused;
  useEffect(() => {
    if (!message) return;
    dismissed.current = false;
    setVisible({message}); setLeaving(false);
  }, [message]);
  useEffect(() => {
    if (!visible || held || leaving) return;
    const timer = window.setTimeout(() => setLeaving(true), 2000);
    return () => clearTimeout(timer);
  }, [visible, held, leaving]);
  useEffect(() => {
    if (!leaving) return;
    const timer = window.setTimeout(() => setVisible(null), window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 500);
    return () => clearTimeout(timer);
  }, [leaving]);
  if (!visible) return null;
  return <div className={`launcher-notice-slot${leaving ? " is-leaving" : ""}`}>
    <div className="notice-clip"><div className="launcher-game-error" role="alert"
      onMouseEnter={() => { if (!dismissed.current) { setHovered(true); setLeaving(false); } }}
      onMouseLeave={() => setHovered(false)}
      onFocusCapture={() => { if (!dismissed.current) { setFocused(true); setLeaving(false); } }}
      onBlurCapture={event => { if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false); }}>
      <span>{messageLanguage(visible.message, language)}</span><button aria-label={language === "zh-CN" ? "关闭启动提示" : "Dismiss launch notice"} onClick={event => {
        dismissed.current = true; setHovered(false); setFocused(false); setLeaving(true);
        event.currentTarget.closest(".launcher-actions")?.querySelector<HTMLButtonElement>(".launcher-start")?.focus();
      }}>×</button>
    </div></div>
  </div>;
}

function IdvOccupancyDialog({ detail, language, onCancel, onConfirm }: {
  detail: string;
  language: Settings["app"]["language"];
  onCancel: () => void;
  onConfirm: (remember: boolean) => void;
}) {
  const zh = language === "zh-CN";
  const [remember, setRemember] = useState(false);
  const confirmed = useRef(false);
  const { dialog, closing, close } = useDialog(true, () => {
    if (confirmed.current) onConfirm(remember);
    else onCancel();
  });
  return createPortal(<dialog ref={dialog} data-closing={closing || undefined} className="update-dialog" aria-labelledby="idv-occupancy-title"
    onCancel={(event) => { event.preventDefault(); if (!closing) close(); }}>
    <button className="update-dialog-close" aria-label={zh ? "关闭占用清理提示" : "Dismiss occupancy prompt"} onClick={() => close()}>×</button>
    <header className="update-dialog-heading phase-error">
      <span className="update-state-icon" aria-hidden="true"><Icon name="game" /></span>
      <div>
        <h2 id="idv-occupancy-title">{zh ? "登录工具还在运行" : "Login tool is still running"}</h2>
        <p>{zh ? "清除占用后会自动重新启动游戏。" : "The game relaunches automatically after cleanup."}</p>
      </div>
    </header>
    <dl className="update-facts">
      <div><dt>{zh ? "占用详情" : "Details"}</dt><dd>{detail}</dd></div>
    </dl>
    <p>{zh
      ? "IDV-LOGIN 未退出会占用 127.0.0.1:443 与本地 DNS（53），助手无法接管登录代理。清除会结束该进程、删除它的 NRPT 劫持规则并归档 lockfile。"
      : "A running IDV-LOGIN holds 127.0.0.1:443 and local DNS (53), so the assistant cannot take over the login proxy. Cleanup stops the process, removes its NRPT rules and archives the lockfile."}</p>
    <label className="check-label update-skip">
      <input type="checkbox" checked={remember} onChange={(event) => setRemember(event.target.checked)} />
      {zh ? "以后不再询问（可在设置中关闭）" : "Don't ask again (toggle it off in Settings)"}
    </label>
    <footer className="update-actions">
      <button onClick={() => close()}>{zh ? "取消" : "Cancel"}</button>
      <button className="primary" autoFocus onClick={() => { confirmed.current = true; close(); }}>{zh ? "清除占用并启动游戏" : "Clear and launch"}</button>
    </footer>
  </dialog>, document.body);
}

export default function GameLauncher({ language, appSettings, onAppSettingsChange, automationSettings, onAutomationChange, gameWindow, onGameWindowChange, executablePath, onExecutableChange, onLog, hostLaunchRequest, onHostLaunchHandled }: {
  language: Settings["app"]["language"];
  executablePath: string;
  onExecutableChange: (path: string) => void;
  onLog: (message: string) => void;
  appSettings: Settings["app"];
  onAppSettingsChange: (app: Settings["app"]) => void;
  automationSettings: Settings["automation"];
  onAutomationChange: (automation: Settings["automation"]) => void;
  gameWindow: Settings["game_window"];
  onGameWindowChange: (window: Settings["game_window"]) => void;
  hostLaunchRequest?: number;
  onHostLaunchHandled?: () => void;
}) {
  const zh = language === "zh-CN";
  const [gamePath, setGamePath] = useState("");
  const [locating, setLocating] = useState(true);
  const [choosing, setChoosing] = useState(false);
  const [gameError, setGameError] = useState("");
  const [status, setStatus] = useState<LauncherStatus | null>(null);
  const [statusError, setStatusError] = useState("");
  const [launchError, setLaunchError] = useState("");
  const [checkWarning, setCheckWarning] = useState("");
  const [launching, setLaunching] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [conflictDetail, setConflictDetail] = useState<string | null>(null);
  const [configuring, setConfiguring] = useState(false);
  const [openingNativeGui, setOpeningNativeGui] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [setup, setSetup] = useState(false);
  const [setupVisible, setSetupVisible] = useState(false);
  const [setupMounted, setSetupMounted] = useState(false);
  const setupPanel = useRef<HTMLElement>(null);
  const setupTrigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let frame = 0;
    let timer = 0;
    if (setup) {
      setSetupMounted(true);
      frame = requestAnimationFrame(() => {
        if (setupPanel.current) setupPanel.current.inert = false;
        setSetupVisible(true);
        setupPanel.current?.querySelector<HTMLButtonElement>("button")?.focus();
      });
    } else {
      setSetupVisible(false);
      if (setupPanel.current?.contains(document.activeElement)) setupTrigger.current?.focus();
      if (setupPanel.current) setupPanel.current.inert = true;
      timer = window.setTimeout(() => setSetupMounted(false), window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 180);
    }
    return () => { cancelAnimationFrame(frame); clearTimeout(timer); };
  }, [setup]);
  const [updateInfo, setUpdateInfo] = useState<ComponentUpdateInfo | null>(null);
  const [updateError, setUpdateError] = useState("");
  const [updatePhase, setUpdatePhase] = useState<"checking" | "applying" | "idle">("idle");
  const [updateOpen, setUpdateOpen] = useState(false);
  const [skipUpdates, setSkipUpdates] = useState(false);
  const [preferenceError, setPreferenceError] = useState(false);
  const [updateProgress, setUpdateProgress] = useState<ComponentUpdateProgress | null>(null);
  const [accounts, setAccounts] = useState<LoginAccountList | null>(null);
  const [accountsError, setAccountsError] = useState("");
  const [accountsBusy, setAccountsBusy] = useState(false);
  const [accountSaving, setAccountSaving] = useState(false);
  const [accountNotice, setAccountNotice] = useState("");
  const [launcherTab, setLauncherTab] = useState<"launch" | "accounts">("launch");
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const accountMenuRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!accountMenuOpen) return;
    const onPointerDown = (event: globalThis.MouseEvent) => {
      if (!accountMenuRef.current?.contains(event.target as Node)) setAccountMenuOpen(false);
    };
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setAccountMenuOpen(false); };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("pointerdown", onPointerDown); window.removeEventListener("keydown", onKey); };
  }, [accountMenuOpen]);
  const [hero, setHero] = useState<string>(readStoredHero);
  const [heroError, setHeroError] = useState("");
  const [heroMenu, setHeroMenu] = useState<{ x: number; y: number } | null>(null);
  const launcherSection = useRef<HTMLElement>(null);
  const [lastLaunch, setLastLaunch] = useState<number | null>(readLastLaunch);
  const heroInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!heroMenu) return;
    const close = () => setHeroMenu(null);
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") setHeroMenu(null); };
    window.addEventListener("pointerdown", close);
    window.addEventListener("blur", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", close);
      window.removeEventListener("blur", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [heroMenu]);
  const continueAfterUpdate = useRef(false);
  const checkPending = useRef<{cancelled: boolean} | null>(null);
  useEffect(() => () => {
    if (checkPending.current) {
      checkPending.current.cancelled = true;
      void bridge.cancelGameLaunch().catch(() => {});
    }
  }, []);
  const refreshAccounts = async () => {
    setAccountsBusy(true);
    setAccountsError("");
    try {
      const list = await bridge.listLoginAccounts();
      setAccounts(list);
      // If the persisted UUID disappeared, fall back to IDV-LOGIN's default.
      if (list.selectedUuid && !list.accounts.some((account) => account.uuid === list.selectedUuid)) {
        onAutomationChange({...automationSettings, login_account_uuid: "", login_account_name: ""});
      }
    } catch (error) {
      setAccounts(null);
      setAccountsError(String(error));
    } finally {
      setAccountsBusy(false);
    }
  };
  useEffect(() => { void refreshAccounts(); }, []);
  const syncAccounts = async () => {
    setAccountsBusy(true);
    setAccountsError("");
    setAccountNotice("");
    try {
      const result = await bridge.syncLoginAccounts();
      const list = await bridge.listLoginAccounts();
      setAccounts(list);
      setAccountNotice(result.imported > 0
        ? (zh ? `已从原生工具同步 ${result.imported} 个账号，助手账号库现有 ${result.localTotal} 个。` : `Imported ${result.imported} account(s); ${result.localTotal} available.`)
        : (zh ? `助手账号库已与原生工具一致（${result.localTotal} 个）。` : `Account store already matches IDV-LOGIN (${result.localTotal}).`));
    } catch (error) {
      setAccountsError(String(error));
    } finally {
      setAccountsBusy(false);
    }
  };
  const chooseAccount = async (uuid: string) => {
    const account = accounts?.accounts.find((item) => item.uuid === uuid);
    setAccountSaving(true);
    setAccountsError("");
    setAccountNotice("");
    try {
      await bridge.selectLoginAccount(uuid, account?.name ?? "");
      onAutomationChange({
        ...automationSettings,
        login_account_uuid: uuid,
        login_account_name: account?.name ?? "",
      });
      setAccounts((current) => current && {...current, selectedUuid: uuid});
    } catch (error) {
      setAccountsError(String(error));
    } finally {
      setAccountSaving(false);
    }
  };
  const clearDefaultAccount = async () => {
    setAccountSaving(true);
    setAccountsError("");
    setAccountNotice("");
    try {
      await bridge.clearLoginAccountDefault();
      onAutomationChange({ ...automationSettings, login_account_uuid: "", login_account_name: "" });
      setAccounts((current) => current && { ...current, selectedUuid: "" });
      setAccountNotice(zh ? "已恢复跟随 IDV-LOGIN 默认账号。" : "Switched back to IDV-LOGIN default.");
    } catch (error) {
      setAccountsError(String(error));
    } finally {
      setAccountSaving(false);
    }
  };
  const renameAccount = async (uuid: string, newName: string) => {
    setAccountSaving(true);
    setAccountsError("");
    setAccountNotice("");
    try {
      await bridge.renameLoginAccount(uuid, newName);
      const list = await bridge.listLoginAccounts();
      setAccounts(list);
      if (automationSettings.login_account_uuid === uuid) {
        onAutomationChange({ ...automationSettings, login_account_name: newName });
      }
      setAccountNotice(zh ? `账号已改名为「${newName}」。` : `Renamed account to "${newName}".`);
      return true;
    } catch (error) {
      setAccountsError(String(error));
      return false;
    } finally {
      setAccountSaving(false);
    }
  };
  const deleteAccount = async (uuid: string) => {
    setAccountSaving(true);
    setAccountsError("");
    setAccountNotice("");
    try {
      await bridge.deleteLoginAccount(uuid);
      if (automationSettings.login_account_uuid === uuid) {
        onAutomationChange({ ...automationSettings, login_account_uuid: "", login_account_name: "" });
      }
      try {
        setAccounts(await bridge.listLoginAccounts());
      } catch {
        setAccounts(null);
      }
      setAccountNotice(zh ? "账号记录已删除（已自动备份 .bak-manage）。" : "Account removed (backup saved).");
      return true;
    } catch (error) {
      setAccountsError(String(error));
      return false;
    } finally {
      setAccountSaving(false);
    }
  };
  const starting = launching || (updatePhase === "checking" && continueAfterUpdate.current) || status?.phase === "starting";  const installing = configuring || status?.phase === "configuring";
  const busy = starting || installing || cleaning || updatePhase !== "idle" || status?.phase === "stopping";
  const proxyPhase = cleaning ? "cleaning" : cancelling ? "stopping" : updatePhase !== "idle" ? "updating" : statusError ? "error" : status?.proxy_phase || status?.phase || "checking";
  const proxyLabels: Record<string, [string, string]> = {
    idle: ["登录代理未启动", "Login proxy stopped"],
    cleaning: ["正在清理登录工具占用", "Clearing stale login tool"],
    starting: ["正在启动代理", "Starting proxy"],
    configuring: ["正在配置组件", "Configuring component"],
    initializing: ["代理初始化中", "Initializing proxy"],
    updating: ["检查组件更新", "Checking component updates"],
    restarting: ["代理重启中", "Restarting proxy"],
    checking: ["正在检查代理", "Checking proxy"],
    ready: ["登录代理已就绪", "Login proxy ready"],
    stopping: ["代理停止中", "Stopping proxy"],
    error: ["登录代理不可用", "Login proxy unavailable"],
  };
  const proxyLabel = !status?.component_path && proxyPhase === "idle"
    ? (zh ? "请先配置官方登录组件" : "Set up the official login component")
    : (proxyLabels[proxyPhase] || proxyLabels.checking)[zh ? 0 : 1];
  const proxyDot = proxyPhase === "ready" ? "running" : proxyPhase === "error" ? "error" : proxyPhase === "idle" ? "stopped" : "starting";
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await bridge.getLauncherStatus();
        if (active) { setStatus(next); setStatusError(""); }
      } catch (error) { if (active) setStatusError(String(error)); }
      finally { if (active) timer = setTimeout(() => void poll(), 1000); }
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, []);
  const clearOccupancyIfNeeded = async () => {
    if (status?.phase === "ready") return true;   // 助手已接管登录代理，无需清理
    let conflict: Awaited<ReturnType<typeof bridge.checkIdvLoginConflict>> | null = null;
    try { conflict = await bridge.checkIdvLoginConflict(); }
    catch { return true; }                        // 检测失败不阻塞正常启动
    if (!conflict.running) return true;
    if (!appSettings.idv_login_auto_clean) {
      setConflictDetail(conflict.detail);
      return false;
    }
    setCleaning(true);
    setLaunchError("");
    onLog(zh ? `检测到 IDV-LOGIN 占用（${conflict.detail}），正在自动清理…` : `IDV-LOGIN is holding the login proxy (${conflict.detail}); cleaning automatically…`);
    try {
      await bridge.clearIdvLoginOccupancy();
      return true;
    } catch (error) {
      setLaunchError(String(error));
      return false;
    } finally { setCleaning(false); }
  };
  const cleanAndLaunch = async (remember: boolean) => {
    if (remember) onAppSettingsChange({ ...appSettings, idv_login_auto_clean: true });
    setConflictDetail(null);
    setCleaning(true);
    setLaunchError("");
    try {
      await bridge.clearIdvLoginOccupancy();
      try { setStatus(await bridge.getLauncherStatus()); } catch (error) { setStatusError(String(error)); }
      await checkUpdates(true);
    } catch (error) { setLaunchError(String(error)); }
    finally { setCleaning(false); }
  };
  const launch = async () => {
    if (starting || installing) {
      if (checkPending.current) checkPending.current.cancelled = true;
      continueAfterUpdate.current = false;
      setCancelling(true);
      try { await bridge.cancelGameLaunch(); }
      catch (error) { setLaunchError(String(error)); }
      finally { setCancelling(false); }
      return;
    }
    if (cleaning) return;
    if (!status?.component_path) { setSetup(true); return; }
    if (!(await clearOccupancyIfNeeded())) return;
    await checkUpdates(true);
  };
  const launchRef = useRef(launch);
  launchRef.current = launch;
  const hostLaunchHandledRef = useRef(onHostLaunchHandled);
  hostLaunchHandledRef.current = onHostLaunchHandled;
  useEffect(() => {
    if (!hostLaunchRequest) return;
    // 消费掉宿主菜单的一次性请求，避免离开再回到启动页时重复拉起。
    hostLaunchHandledRef.current?.();
    void launchRef.current();
  }, [hostLaunchRequest]);
  const startGame = async () => {
    onLog(zh ? "正在准备游戏并检查登录代理…" : "Preparing the game and checking the login proxy…");
    setLaunching(true);
    setLaunchError("");
    setStatus((previous) => previous && { ...previous, phase: "starting", proxy_phase: "starting", message: null });
    let message = "";
    try { await bridge.launchGame(gamePath); }
    catch (error) { message = String(error); }
    try { setStatus(await bridge.getLauncherStatus()); }
    catch (error) { setStatusError(String(error)); }
    setLaunchError(message);
    setCheckWarning("");
    setLaunching(false);
    if (!message) {
      const stamp = Date.now();
      setLastLaunch(stamp);
      try { localStorage.setItem(lastLaunchKey, String(stamp)); } catch { /* storage unavailable */ }
    }
  };
  const checkUpdates = async (forLaunch: boolean) => {
    if (checkPending.current) return;
    const request = {cancelled: false};
    checkPending.current = request;
    if (forLaunch) onLog(zh ? "正在检查登录组件更新…" : "Checking login component updates…");
    continueAfterUpdate.current = forLaunch;
    setUpdatePhase("checking"); setUpdateError(""); setUpdateInfo(null); setLaunchError(""); setCheckWarning(""); setPreferenceError(false);
    if (!forLaunch) setUpdateOpen(true);
    try {
      const info = await bridge.checkLoginUpdates(appSettings.update_source);
      if (request.cancelled) return;
      setUpdateInfo(info);
      const ids = updateIds(info);
      const ignored = readSkippedUpdates();
      const skipped = ids.length > 0 && ids.every(id => ignored.includes(id));
      setSkipUpdates(skipped);
      if (!forLaunch || updateOpen || (ids.length > 0 && !skipped)) setUpdateOpen(true);
      else { checkPending.current = null; setUpdatePhase("idle"); continueAfterUpdate.current = false; await startGame(); }
    } catch (error) {
      if (request.cancelled) return;
      if (String(error).includes("取消")) { continueAfterUpdate.current = false; setLaunchError(String(error)); }
      else if (forLaunch && status?.component_path) {
        const warning = zh ? "更新检查失败，继续使用已安装组件。" : "Update check failed. Continuing with the installed component.";
        onLog(`${warning} ${String(error)}`);
        checkPending.current = null; setCheckWarning(warning); setUpdatePhase("idle"); continueAfterUpdate.current = false;
        await startGame();
      }
      else { setUpdateError(String(error)); setUpdateOpen(true); }
    } finally {
      if (checkPending.current === request) { checkPending.current = null; setUpdatePhase("idle"); }
    }
  };
  const saveUpdatePreference = (checked: boolean) => {
    if (!updateInfo) return;
    try {
      if (checked) localStorage.setItem(skippedUpdatesKey, JSON.stringify(updateIds(updateInfo)));
      else localStorage.removeItem(skippedUpdatesKey);
      setSkipUpdates(checked); setPreferenceError(false);
    } catch { setPreferenceError(true); }
  };
  const closeUpdate = (resume = false) => {
    if (updatePhase === "applying") return;
    setUpdateOpen(false);
    if (checkPending.current) {
      checkPending.current.cancelled = true;
      void bridge.cancelGameLaunch().catch(error => setLaunchError(String(error)));
      continueAfterUpdate.current = false;
      return;
    }
    const pending = continueAfterUpdate.current;
    continueAfterUpdate.current = false;
    if (pending && resume) void startGame();
  };
  const installUpdate = async () => {
    setUpdatePhase("applying"); setUpdateError(""); setUpdateProgress(null);
    let unlisten: (() => void) | undefined;
    try {
      unlisten = await bridge.onComponentUpdateProgress(setUpdateProgress);
      await bridge.installLoginUpdate(appSettings.update_source);
      setUpdateInfo((info) => info && {...info, current_version: info.version, available: false});
      // Keep the completion visible; the user can continue launching explicitly.
    } catch (error) { setUpdateInfo(null); setUpdateError(String(error)); }
    finally { unlisten?.(); setUpdatePhase("idle"); setUpdateProgress(null); setCancelling(false); }
  };
  const configureComponent = async (download: boolean) => {
    setConfiguring(true);
    setLaunchError("");
    setUpdateOpen(true); setUpdatePhase("applying"); setUpdateError(""); setUpdateInfo(null); setUpdateProgress(null);
    let unlisten: (() => void) | undefined;
    try {
      unlisten = await bridge.onComponentUpdateProgress(setUpdateProgress);
      await bridge.configureLoginComponent(download);
    }
    catch (error) { setLaunchError(String(error)); setUpdateError(String(error)); }
    finally {
      try { setStatus(await bridge.getLauncherStatus()); }
      catch (error) { setStatusError(String(error)); }
      setConfiguring(false); unlisten?.(); setUpdatePhase("idle"); setUpdateProgress(null); setCancelling(false);
    }
  };
  const openNativeIdvLoginGui = async () => {
    setOpeningNativeGui(true);
    setLaunchError("");
    try {
      await bridge.openIdvLoginGui();
      const message = zh ? "已打开原生 IDV-LOGIN 图形界面；使用完毕并退出后再启动助手代理。" : "Opened native IDV-LOGIN GUI; close it before starting the built-in proxy.";
      setAccountNotice(message);
      onLog(message);
    } catch (error) {
      setLaunchError(String(error));
    } finally {
      setOpeningNativeGui(false);
    }
  };
  const chooseComponent = async () => {
    setChoosing(true);
    setLaunchError("");
    try {
      const selected = await bridge.chooseLoginComponent();
      if (selected) {
        await bridge.setLoginComponent(selected);
        setStatus(await bridge.getLauncherStatus());
      }
    } catch (error) { setLaunchError(String(error)); }
    finally { setChoosing(false); }
  };
  useEffect(() => {
    let active = true;
    setLocating(true);
    setGameError("");
    bridge.locateGame(executablePath).then((path) => {
      if (active) setGamePath(path);
    }).catch((error) => {
      if (active) { setGamePath(""); setGameError(String(error)); }
    }).finally(() => { if (active) setLocating(false); });
    return () => { active = false; };
  }, [executablePath]);
  const chooseGame = async () => {
    setChoosing(true);
    try {
      const selected = await bridge.chooseGameExecutable();
      if (selected) {
        const path = await bridge.locateGame(selected);
        setGamePath(path);
        setGameError("");
        onExecutableChange(path);
      }
    } catch (error) { setGameError(String(error)); }
    finally { setChoosing(false); }
  };
  const pickHero = () => heroInput.current?.click();
  const openHeroMenu = (event: MouseEvent) => {
    event.preventDefault();
    const rect = launcherSection.current?.getBoundingClientRect();
    if (!rect) return;
    setHeroMenu({
      x: Math.min(Math.max(8, event.clientX - rect.left), Math.max(8, rect.width - 164 - 8)),
      y: Math.min(Math.max(8, event.clientY - rect.top), Math.max(8, rect.height - 78 - 8)),
    });
  };
  const applyHero = async (file: File | undefined) => {
    if (!file) return;
    setHeroError("");
    if (!file.type.startsWith("image/")) { setHeroError(zh ? "请选择 PNG 或 JPG 图片。" : "Choose a PNG or JPG image."); return; }
    if (file.size > 5 * 1024 * 1024) { setHeroError(zh ? "头图不能超过 5 MB。" : "The hero image must be 5 MB or smaller."); return; }
    try {
      const dataUrl = await heroFromFile(file);
      setHero(dataUrl);
      try { localStorage.setItem(heroKey, dataUrl); } catch { setHeroError(zh ? "头图已应用，但体积过大无法记住；重启后会恢复默认。" : "Applied, but too large to remember; the default returns after restart."); }
    } catch (error) { setHeroError(String(error)); }
    finally { if (heroInput.current) heroInput.current.value = ""; }
  };
  const resetHero = () => {
    setHero(defaultHero);
    setHeroError("");
    try { localStorage.removeItem(heroKey); } catch { /* storage unavailable */ }
  };
  const accountName = accounts?.accounts.find((item) => item.uuid === automationSettings.login_account_uuid)?.name;
  const gameFileName = gamePath ? gamePath.split(/[\\/]/).pop() : "";
  const componentName = status?.component_path ? status.component_path.split(/[\\/]/).pop() : "";
  const lastLaunchLabel = lastLaunch
    ? new Date(lastLaunch).toLocaleString(language, { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })
    : (zh ? "尚未启动" : "Not launched yet");
  return <section ref={launcherSection} className="game-launcher" aria-label={zh ? "游戏启动" : "Game launch"}>
    {conflictDetail !== null && <IdvOccupancyDialog detail={conflictDetail} language={language}
      onCancel={() => setConflictDetail(null)} onConfirm={(remember) => { void cleanAndLaunch(remember); }} />}
    {updateOpen && <ComponentUpdateDialog info={updateInfo} error={updateError} phase={updatePhase} progress={updateProgress} source={appSettings.update_source} language={language} continuing={continueAfterUpdate.current}
      skipUpdates={skipUpdates} preferenceError={preferenceError} onSkipUpdates={saveUpdatePreference}
      onSource={(source) => onAppSettingsChange({...appSettings, update_source: source})} onClose={() => closeUpdate()} onContinue={() => closeUpdate(true)} onCheck={() => void checkUpdates(continueAfterUpdate.current)} onInstall={() => void installUpdate()}
      cancelling={cancelling} onCancel={() => {
        if (cancelling) return;
        setCancelling(true);
        void bridge.cancelGameLaunch().catch(error => { setUpdateError(String(error)); setCancelling(false); });
      }} />}

    <div className="launcher-tabs" role="tablist" aria-label={zh ? "游戏启动视图" : "Launcher views"}>
      <button type="button" role="tab" aria-selected={launcherTab === "launch"}
        className={`launcher-tab${launcherTab === "launch" ? " is-active" : ""}`}
        onClick={() => setLauncherTab("launch")}>{zh ? "游戏启动" : "Launch"}</button>
      <button type="button" role="tab" aria-selected={launcherTab === "accounts"}
        className={`launcher-tab${launcherTab === "accounts" ? " is-active" : ""}`}
        onClick={() => setLauncherTab("accounts")}>{zh ? "账号管理" : "Accounts"}</button>
    </div>
    {launcherTab === "accounts" ? (
      <AccountManagerTab
        language={language}
        accounts={accounts}
        selectedUuid={automationSettings.login_account_uuid ?? ""}
        busy={accountsBusy || busy}
        saving={accountSaving}
        notice={accountNotice}
        error={accountsError}
        proxyDot={proxyDot}
        proxyLabel={proxyLabel}
        onSelect={(uuid) => void chooseAccount(uuid)}
        onClearDefault={() => void clearDefaultAccount()}
        onRename={renameAccount}
        onDelete={deleteAccount}
        onSync={() => void syncAccounts()}
        onRefresh={() => void refreshAccounts()}
      />
    ) : (<>
    <section
      className="launcher-hero"
      tabIndex={0}
      onContextMenu={openHeroMenu}
      aria-label={zh ? "游戏头图，右键更换" : "Game hero; right-click to change"}
      onKeyDown={(event) => {
        if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
        event.preventDefault();
        const rect = launcherSection.current?.getBoundingClientRect();
        if (rect) setHeroMenu({ x: Math.max(8, (rect.width - 164) / 2), y: 24 });
      }}
    >
      <img src={hero} alt={zh ? "第五人格 · 庄园头图" : "Identity V hero"} draggable={false} />
      <div className="launcher-veil" aria-hidden="true" />
      <div className="launcher-hero-status" role="status" aria-live="polite" title={status?.message ? messageLanguage(status.message, language) : undefined}>
        <span className={`dot ${proxyDot}`} aria-hidden="true" />
        <span className="launcher-proxy-label" key={proxyPhase}>{proxyLabel}</span>
      </div>
      <span className="launcher-hero-tip">{zh ? "右键更换头图" : "Right-click to change hero"}</span>
      <input ref={heroInput} type="file" accept="image/png,image/jpeg" hidden onChange={(event) => void applyHero(event.target.files?.[0])} />
    </section>
    {heroMenu && <div className="launcher-context-menu" role="menu" style={{ left: heroMenu.x, top: heroMenu.y }} onPointerDown={(event) => event.stopPropagation()}>
      <button role="menuitem" onClick={() => { setHeroMenu(null); pickHero(); }}>{zh ? "更换头图…" : "Change hero…"}</button>
      <button role="menuitem" disabled={hero === defaultHero} onClick={() => { setHeroMenu(null); resetHero(); }}>{zh ? "恢复默认头图" : "Restore default hero"}</button>
    </div>}

    <section className="launcher-panel">
      <div className="launcher-cols">
        <div className="launcher-col">
          <div className="launcher-col-head"><span>{zh ? "启动配置" : "Launch setup"}</span><span className="launcher-count">4</span></div>
          <div className="launcher-row is-first">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "游戏分辨率" : "Resolution"}</span><span className="launcher-row-hint">{zh ? "开启引擎时应用" : "Applied when the engine starts"}</span></div>
            <div className="launcher-row-control">
              <select value={gameWindow.resolution} disabled={busy} onChange={(event) => onGameWindowChange({ ...gameWindow, resolution: event.target.value as Settings["game_window"]["resolution"] })}>
                {["2560x1440", "1920x1080", "1600x900", "1280x720"].map((value) => <option key={value} value={value}>{value.replace("x", " × ")}</option>)}
              </select>
            </div>
          </div>
          <div className="launcher-row">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "窗口位置" : "Window position"}</span><span className="launcher-row-hint">{zh ? "多屏时按主屏定位" : "Positioned against the main screen"}</span></div>
            <div className="launcher-row-control">
              <select value={gameWindow.position} disabled={busy} onChange={(event) => onGameWindowChange({ ...gameWindow, position: event.target.value as Settings["game_window"]["position"] })}>
                {Object.entries({
                  center: zh ? "居中" : "Center",
                  unrestricted: zh ? "不限制" : "Unrestricted",
                  top_left: zh ? "左上" : "Top left",
                  top_right: zh ? "右上" : "Top right",
                  bottom_left: zh ? "左下" : "Bottom left",
                  bottom_right: zh ? "右下" : "Bottom right",
                }).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </div>
          </div>
          <div className="launcher-row">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "无边框布局" : "Borderless layout"}</span><span className="launcher-row-hint">{zh ? "普通桌面独立启动遵循此开关；桌面分身固定无边框 1920×1080" : "Honored on normal desktop standalone launch; child sessions enforce borderless 1920×1080"}</span></div>
            <div className="launcher-row-control">
              <label className="launcher-switch"><input type="checkbox" role="switch" checked={gameWindow.borderless_layout} disabled={busy} onChange={(event) => onGameWindowChange({ ...gameWindow, borderless_layout: event.target.checked })} /></label>
            </div>
          </div>
          <div className="launcher-row">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "启动后聚焦游戏" : "Focus game after launch"}</span><span className="launcher-row-hint">{zh ? "启动完成把焦点交给游戏" : "Hand focus to the game after launch"}</span></div>
            <div className="launcher-row-control">
              <label className="launcher-switch"><input type="checkbox" role="switch" checked={gameWindow.focus_game_on_start} disabled={busy} onChange={(event) => onGameWindowChange({ ...gameWindow, focus_game_on_start: event.target.checked })} /></label>
            </div>
          </div>
        </div>
        <div className="launcher-vline" aria-hidden="true" />
        <div className="launcher-col">
          <div className="launcher-col-head"><span>{zh ? "账号配置" : "Account setup"}</span><span className="launcher-count">3</span></div>
          <div className="launcher-row is-first">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "账号档案" : "Account profile"}</span><span className="launcher-row-hint">{accountNotice || accountsError || accountName || (zh ? "跟随 IDV-LOGIN 默认账号" : "Use IDV-LOGIN default")}</span></div>
            <div className="launcher-row-control">
              <select aria-label={zh ? "启动账号" : "Launch account"} value={automationSettings.login_account_uuid ?? ""} disabled={accountsBusy || accountSaving || busy || !accounts}
                onChange={(event) => void chooseAccount(event.target.value)}>
                <option value="">{zh ? "默认账号" : "Default account"}</option>
                {(accounts?.accounts ?? []).map((account) => <option key={account.uuid} value={account.uuid}>{account.name}{account.channel ? ` · ${account.channel}` : ""}</option>)}
              </select>
              <div className="launcher-more-wrap" ref={accountMenuRef}>
                <button type="button" aria-haspopup="menu" aria-expanded={accountMenuOpen} disabled={busy}
                  onClick={() => setAccountMenuOpen((open) => !open)}>{zh ? "更多 ▾" : "More ▾"}</button>
                {accountMenuOpen && (
                  <div className="launcher-dropdown-menu" role="menu">
                    <button type="button" role="menuitem" onClick={() => { setAccountMenuOpen(false); setLauncherTab("accounts"); }}>{zh ? "统一账号管理…" : "Manage accounts…"}</button>
                    <button type="button" role="menuitem" disabled={accountsBusy || accountSaving} onClick={() => { setAccountMenuOpen(false); void syncAccounts(); }}>{zh ? "同步原生账号库" : "Sync native store"}</button>
                    <button type="button" role="menuitem" disabled={accountsBusy || accountSaving} onClick={() => { setAccountMenuOpen(false); void refreshAccounts(); }}>{zh ? "刷新账号列表" : "Refresh accounts"}</button>
                    <button type="button" role="menuitem" disabled={accountSaving || !automationSettings.login_account_uuid} onClick={() => { setAccountMenuOpen(false); void clearDefaultAccount(); }}>{zh ? "恢复跟随默认账号" : "Use default account"}</button>
                  </div>
                )}
              </div>
            </div>
          </div>
          <div className="launcher-row">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "自动清理登录工具" : "Auto-clean login tool"}</span><span className="launcher-row-hint">{zh ? "启动前清理残留的 IDV-LOGIN" : "Clear a leftover IDV-LOGIN before launch"}</span></div>
            <div className="launcher-row-control">
              <label className="launcher-switch"><input type="checkbox" role="switch" checked={appSettings.idv_login_auto_clean} disabled={busy} onChange={(event) => onAppSettingsChange({ ...appSettings, idv_login_auto_clean: event.target.checked })} /></label>
            </div>
          </div>
          <div className="launcher-row">
            <div className="launcher-row-copy"><span className="launcher-row-title">{zh ? "登录组件" : "Login component"}</span><span className="launcher-row-hint">{componentName || (zh ? "尚未配置" : "Not configured")}</span></div>
            <div className="launcher-row-control">
              <button type="button" disabled={choosing || busy || openingNativeGui || !status?.component_path}
                title={status?.phase === "ready" ? (zh ? "内置代理运行中，重启助手后可打开原生界面" : "Stop the built-in proxy first to open native GUI") : undefined}
                onClick={() => void openNativeIdvLoginGui()}>{openingNativeGui ? (zh ? "正在打开…" : "Opening…") : (zh ? "打开原生界面" : "Native GUI")}</button>
              <button ref={setupTrigger} disabled={choosing || busy} onClick={() => setSetup((open) => !open)} aria-expanded={setup}>{zh ? "配置" : "Configure"}</button>
            </div>
          </div>
        </div>
      </div>
      <div className="launcher-path-row">
        <span className="launcher-path-label">{zh ? "游戏程序" : "Game executable"}</span>
        <span className="launcher-path" title={gamePath || undefined}>{locating ? (zh ? "正在定位游戏…" : "Locating…") : gamePath || (zh ? "未找到，请选择" : "Not found; choose it")}</span>
        <button disabled={choosing || locating || busy} onClick={() => void chooseGame()}>{zh ? "选择游戏程序" : "Choose executable"}</button>
        <span className="launcher-file-name">{gameFileName}</span>
      </div>
      {(setup || setupMounted) && <section ref={setupPanel} role="dialog" className={`launcher-setup${setupVisible ? " is-visible" : ""}`} aria-labelledby="launcher-setup-title" onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); setSetup(false); } }}>
        <div className="launcher-setup-heading"><h2 id="launcher-setup-title">{zh ? "启动设置" : "Launch settings"}</h2><button onClick={() => setSetup(false)} aria-label={zh ? "关闭启动设置" : "Close launch settings"}>×</button></div>
        <p>{zh ? "第五人格游戏程序" : "Identity V executable"}</p>
        <div className="launcher-setup-path" title={gamePath}>{gamePath || (zh ? "未找到游戏" : "Game not found")}</div>
        <div className="launcher-setup-buttons"><button disabled={choosing || locating || busy} onClick={() => void chooseGame()}>{zh ? "选择游戏程序" : "Choose game executable"}</button></div>
        <p>{zh ? "官方登录组件" : "Official login component"}</p>
        <div className="launcher-setup-path" title={status?.component_path || undefined}>{status?.component_path || (zh ? "尚未设置" : "Not configured")}</div>
        <div className="launcher-setup-buttons"><button disabled={choosing || busy || status?.phase === "ready"} onClick={() => void chooseComponent()}>{zh ? "选择登录组件" : "Choose component"}</button><button disabled={choosing || busy || status?.phase === "ready"} onClick={() => void configureComponent(true)}>{zh ? "官方下载" : "Official download"}</button><button disabled={choosing || busy || status?.phase === "ready"} onClick={() => void configureComponent(false)}>{zh ? "自动配置" : "Auto configure"}</button></div>
        <p className="launcher-setup-note" title={zh ? "自动配置扫描已有组件；官方下载按所选源安装到助手目录。也可选择包含“点我启动工具.bat”的文件夹。退出助手仅关闭自有代理，保留游戏。" : "Scan an existing component or download to the assistant directory using the selected source. You can also select its startup BAT folder. Quitting closes only the owned proxy and keeps the game open."}>{zh ? "自动扫描或按所选源下载配置。组件需安装证书，首次使用需本人登录。" : "Scan or download using your selected source. Certificate installation and first sign-in are required."}</p>
        <div className="launcher-setup-buttons"><button disabled={busy || !status?.component_path} onClick={() => void checkUpdates(false)}>{zh ? "检查组件更新" : "Check component updates"}</button><button type="button" disabled={choosing || busy || openingNativeGui || !status?.component_path} onClick={() => void openNativeIdvLoginGui()}>{zh ? "打开原生 IDV-LOGIN" : "Open native IDV-LOGIN"}</button></div>
      </section>}
      <LauncherNotice message={heroError || gameError || launchError || statusError || checkWarning || (!busy && status?.message) || ""} language={language} />
      <div className="launcher-actions">
        <span className="launcher-last">{zh ? "上次启动：" : "Last launch: "}{lastLaunchLabel}</span>
        <button className="launcher-secondary" disabled={busy} onClick={() => void checkUpdates(false)}>{zh ? "检查更新" : "Check updates"}</button>
        <button className="launcher-start" disabled={cancelling || cleaning || status?.phase === "stopping" || (!starting && !installing && (choosing || locating || !gamePath || !status || !!statusError))} onClick={() => void launch()}>{cancelling ? (zh ? "正在取消…" : "Cancelling…") : cleaning ? (zh ? "正在清理登录工具…" : "Cleaning stale login tool…") : installing ? (zh ? "取消配置" : "Cancel setup") : starting ? (zh ? "取消启动" : "Cancel launch") : (zh ? "启动游戏" : "Launch game")}</button>
      </div>
    </section>
    </>)}
  </section>;
}
