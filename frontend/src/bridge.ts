import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import type { UpdateInfo, UpdateStatus } from "./UpdatePanel";

import type {
  ChildSessionEnvReport,
  ChildSessionHostState,
  ChildSessionSettings,
  DiagnosticRequest,
  EngineEvent,
  EngineSnapshot,
  JournalHistoryRow,
  OverlayRuntimeState,
  RuntimeSessionInfo,
  Settings,
} from "./types";

export interface Announcement {
  title: string;
  url: string;
  release_time: number;
}

export interface LauncherStatus {
  phase: "idle" | "starting" | "configuring" | "ready" | "error" | "stopping";
  proxy_phase?: "idle" | "starting" | "configuring" | "initializing" | "updating" | "restarting" | "checking" | "ready" | "stopping" | "error";
  component_path: string | null;
  message: string | null;
}

export interface ComponentUpdateInfo {
  current_version: string;
  version: string;
  notes: string;
  available: boolean;
}

export interface IdvLoginConflict {
  running: boolean;
  detail: string;
}

export interface LoginAccount {
  uuid: string;
  name: string;
  channel: string;
  lastLoginTime?: string | null;
  included: boolean;
}

export interface LoginAccountList {
  accounts: LoginAccount[];
  selectedUuid: string;
  source: string;
  warning?: string | null;
}

export interface LoginAccountSyncResult {
  imported: number;
  localTotal: number;
  nativeTotal: number;
}

export interface ComponentUpdateProgress {
  phase: "preparing" | "downloading" | "extracting" | "verifying" | "applying" | "restoring";
  downloaded: number;
  total: number | null;
  file?: string;
  cancellable: boolean;
}

export const bridge = {
  minimizeToTaskbar: () => invoke<void>("minimize_to_taskbar"),
  checkLoginUpdates: (source: Settings["app"]["update_source"]) => invoke<ComponentUpdateInfo>("check_login_updates", {source}),
  installLoginUpdate: (source: Settings["app"]["update_source"]) => invoke<void>("install_login_update", {source}),
  onComponentUpdateProgress: (handler: (progress: ComponentUpdateProgress) => void): Promise<UnlistenFn> =>
    listen<ComponentUpdateProgress>("component-update-progress", ({ payload }) => handler(payload)),
  onHostLaunchGame: (handler: () => void): Promise<UnlistenFn> =>
    listen("host-launch-game", () => handler()),
  resetWindowSize: () => invoke<void>("reset_window_size"),
  chooseGameExecutable: () => invoke<string | null>("choose_game_executable"),
  chooseLoginComponent: () => invoke<string | null>("choose_login_component"),
  openLogsDirectory: () => invoke<void>("open_logs_directory"),
  openScreenshotsDirectory: () => invoke<void>("open_screenshots_directory"),
  launchGame: (executablePath: string) => invoke<void>("launch_game", { executablePath }),
  checkIdvLoginConflict: () => invoke<IdvLoginConflict>("check_idv_login_conflict"),
  clearIdvLoginOccupancy: () => invoke<string>("clear_idv_login_occupancy"),
  openIdvLoginGui: () => invoke<void>("open_idv_login_gui"),
  listLoginAccounts: () => invoke<LoginAccountList>("list_login_accounts"),
  selectLoginAccount: (uuid: string, name: string) => invoke<void>("select_login_account", { uuid, name }),
  clearLoginAccountDefault: () => invoke<void>("clear_login_account_default"),
  renameLoginAccount: (uuid: string, newName: string) => invoke<void>("rename_login_account", { uuid, newName }),
  deleteLoginAccount: (uuid: string) => invoke<void>("delete_login_account", { uuid }),
  syncLoginAccounts: () => invoke<LoginAccountSyncResult>("sync_login_accounts"),
  locateGame: (executablePath = "") => invoke<string>("locate_game", { executablePath }),
  getLauncherStatus: () => invoke<LauncherStatus>("get_launcher_status"),
  setLoginComponent: (executablePath: string) => invoke<void>("set_login_component", { executablePath }),
  configureLoginComponent: (download: boolean) => invoke<void>("configure_login_component", { download }),
  cancelGameLaunch: () => invoke<void>("cancel_game_launch"),
  getGameAnnouncements: () => invoke<Announcement[]>("get_game_announcements"),
  openGameAnnouncement: (url: string) => invoke<void>("open_game_announcement", { url }),
  checkUpdate: (source: Settings["app"]["update_source"], prereleases = false) => invoke<UpdateInfo | null>("check_update", { source, prereleases }),
  downloadUpdate: (source: Settings["app"]["update_source"]) => invoke<void>("download_update", { source }),
  cancelUpdate: () => invoke<void>("cancel_update"),
  installUpdate: () => invoke<void>("install_update"),
  getUpdateStatus: () => invoke<UpdateStatus>("get_update_status"),
  onUpdateStatus: (handler: (status: UpdateStatus) => void): Promise<UnlistenFn> =>
    listen<UpdateStatus>("update-status", ({ payload }) => handler(payload)),
  openRepository: () => invoke<void>("open_project_repository"),
  openReleaseLink: (url: string) => invoke<void>("open_release_link", { url }),
  startEngine: () => invoke<void>("start_engine"),
  stopEngine: () => invoke<void>("stop_engine"),
  restartEngine: () => invoke<void>("restart_engine"),
  sendEngineCommand: (command: Record<string, unknown>) =>
    invoke<void>("send_engine_command", { command }),
  getEngineSnapshot: () => invoke<EngineSnapshot>("get_engine_snapshot"),
  loadSettings: () => invoke<Settings>("load_settings"),
  saveSettings: (settings: Settings) => invoke<void>("save_settings", { settings }),
  reloadHotkeys: () => invoke<void>("hotkeys_reload"),
  onHotkey: (handler: (event: { action?: string }) => void): Promise<UnlistenFn> =>
    listen<{ action?: string }>("hotkey", ({ payload }) => handler(payload)),
  setPowerPrevention: (systemSleep: boolean, displaySleep: boolean) =>
    invoke<void>("set_power_prevention", { systemSleep, displaySleep }),
  appendUiLog: (entry: Record<string, unknown>) => invoke<void>("append_ui_log", { entry }),
  detectWindow: () => invoke<DiagnosticRequest>("detect_window"),
  taskPreflight: () => invoke<DiagnosticRequest>("task_preflight"),
  captureFrame: () => invoke<DiagnosticRequest>("capture_frame"),
  readDebugFrame: (path: string) => invoke<string>("read_debug_frame", { path }),
  testTemplate: (template: string) =>
    invoke<DiagnosticRequest>("test_template", { template }),
  inputTest: (action: Record<string, unknown>) =>
    invoke<DiagnosticRequest>("input_test", { action }),
  setOverlayMode: (mode: Settings["overlay"]["mode"]) =>
    invoke<string>("overlay_set_mode", { mode }),
  getOverlayState: () => invoke<OverlayRuntimeState>("overlay_status"),
  toggleOverlay: () => invoke<boolean>("overlay_toggle"),
  onOverlayState: (handler: (state: OverlayRuntimeState) => void): Promise<UnlistenFn> =>
    listen<OverlayRuntimeState>("overlay_state", ({ payload }) => handler(payload)),
  onEngineEvent: (handler: (event: EngineEvent) => void): Promise<UnlistenFn> =>
    listen<EngineEvent>("engine-event", ({ payload }) => handler(payload)),
  journalHistory: () => invoke<JournalHistoryRow[]>("journal_history"),
  journalClearHistory: () => invoke<void>("journal_clear_history"),
  journalExportHistory: () => invoke<string>("journal_export_history"),
  childSessionRuntimeInfo: () => invoke<RuntimeSessionInfo>("child_session_runtime_info"),
  childSessionCheckEnv: () => invoke<ChildSessionEnvReport>("child_session_check_env"),
  childSessionPrepareEnv: () => invoke<ChildSessionEnvReport>("child_session_prepare_env"),
  childSessionStatus: () => invoke<ChildSessionHostState>("child_session_status"),
  childSessionStart: (options?: ChildSessionSettings) =>
    invoke<ChildSessionHostState>("child_session_start", { options }),
  childSessionShow: () => invoke<void>("child_session_show"),
  childSessionHide: () => invoke<void>("child_session_hide"),
  childSessionToggleMute: () => invoke<void>("child_session_toggle_mute"),
  childSessionSetRelativeMouse: (enabled: boolean) =>
    invoke<void>("child_session_set_relative_mouse", { enabled }),
  childSessionLaunchIva: () => invoke<void>("child_session_launch_iva"),
  childSessionStop: () => invoke<void>("child_session_stop"),
  childSessionCreateShortcut: () => invoke<string>("child_session_create_shortcut"),
};
