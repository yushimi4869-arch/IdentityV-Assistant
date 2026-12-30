export type EngineState = "stopped" | "starting" | "idle" | "running" | "paused" | "stopping" | "error";

export interface EngineSnapshot {
  status?: EngineState | string;
  pid?: number | null;
  engineVersion?: string | null;
  taskStatus?: string;
  lastHeartbeat?: string | null;
  heartbeatAgeSeconds?: number | null;
  lastError?: string | null;
  [key: string]: unknown;
}

export interface EngineEvent {
  type?: string;
  level?: "debug" | "info" | "warning" | "error";
  message?: string;
  timestamp?: string;
  task_id?: string;
  stage?: string;
  role?: "hunter" | "survivor" | "bad_child" | null;
  completed_cycles?: number;
  infinite_loop?: boolean;
  engine_status?: string;
  task_status?: string;
  source?: string;
  state?: string;
  previous_state?: string;
  confidence?: number;
  found?: boolean;
  hwnd?: number | null;
  title?: string | null;
  process_id?: number | null;
  client_rect?: { left?: number; top?: number; width?: number; height?: number } | null;
  dpi_scale?: number | null;
  capture_backend?: string | null;
  capture_backend_configured?: string | null;
  process_name?: string | null;
  class_name?: string | null;
  is_minimized?: boolean | null;
  is_foreground?: boolean | null;
  is_responding?: boolean | null;
  window_status?: string;
  match_reasons?: string[] | null;
  path?: string;
  width?: number;
  height?: number;
  captured_at?: string | null;
  capture_ms?: number | null;
  file_size?: number | null;
  region?: { left?: number; top?: number; width?: number; height?: number } | null;
  template?: string;
  bbox?: [number, number, number, number] | null;
  threshold?: number;
  action?: string;
  input?: string;
  target?: Record<string, unknown> | null;
  enabled?: boolean;
  from?: string;
  to?: string;
  reason?: string;
  code?: string;
  recoverable?: boolean;
  request_id?: string | null;
  capture_last_error?: string | null;
  details?: Record<string, unknown>;
  data?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface WindowInfo {
  found?: boolean;
  hwnd?: number | null;
  title?: string | null;
  process_id?: number | null;
  client_rect?: { left?: number; top?: number; width?: number; height?: number } | null;
  dpi_scale?: number | null;
  capture_backend?: string | null;
  capture_backend_configured?: string | null;
  process_name?: string | null;
  class_name?: string | null;
  is_minimized?: boolean | null;
  is_foreground?: boolean | null;
  is_responding?: boolean | null;
  window_status?: string;
  match_reasons?: string[] | null;
  request_id?: string | null;
  capture_last_error?: string | null;
  [key: string]: unknown;
}

export interface CaptureFrame {
  path?: string;
  imageUrl?: string;
  width?: number;
  height?: number;
  state?: string;
  source?: string;
  captured_at?: string | null;
  capture_ms?: number | null;
  file_size?: number | null;
  region?: { left?: number; top?: number; width?: number; height?: number } | null;
  hwnd?: number | null;
  request_id?: string | null;
  [key: string]: unknown;
}

export interface TemplateTestResult {
  found?: boolean;
  confidence?: number;
  bbox?: [number, number, number, number] | null;
  template?: string;
  threshold?: number;
  [key: string]: unknown;
}

export interface InputTestResult {
  accepted?: boolean;
  message?: string;
  [key: string]: unknown;
}

export interface DiagnosticRequest {
  requested: boolean;
  request_id: string;
}

export type TaskName = "login_lobby" | "battle_claim" | "blackjack" | "hunter_match" | "hunter_rank" | "hide_seek" | "journal";

export interface JournalHistoryRow {
  started_at?: string;
  duration_sec?: number;
  outcome?: "success" | "fail" | string;
  value?: number;
  bag_peak?: number;
  purple_confirmed?: number;
  purple_max?: number;
  muse_done?: boolean;
  difficulty?: string;
  [key: string]: unknown;
}

export type ChildSessionAutoStartMode = "off" | "journal" | "queue";

export interface ChildSessionSettings {
  auto_launch_game: boolean;
  auto_start_journal: boolean;
  auto_start_mode?: ChildSessionAutoStartMode;
  start_muted: boolean;
  default_input_locked?: boolean;
  suppress_gameviewer?: boolean;
  launch_via_wts?: boolean;
}

export interface EnvCheckItem {
  id: string;
  label_zh: string;
  label_en: string;
  status: string;
  detail_zh: string;
  detail_en: string;
  fixable: boolean;
}

export interface ChildSessionEnvReport {
  ready: boolean;
  can_auto_fix: boolean;
  in_child_session: boolean;
  current_session_id: number;
  items: EnvCheckItem[];
}

export interface ChildSessionHostState {
  phase: string;
  host_pid: number | null;
  host_hwnd: number | null;
  session_id: number | null;
  hidden: boolean;
  muted: boolean;
  auto_launch_game: boolean;
  auto_start_journal: boolean;
  auto_start_mode?: ChildSessionAutoStartMode;
  started_at: string | null;
  last_error: string | null;
}

export interface RuntimeSessionInfo {
  in_child_session: boolean;
  session_id: number;
  auto_launch_game: boolean;
  auto_start_journal: boolean;
  auto_start_mode?: ChildSessionAutoStartMode;
}

export type OverlayMode = "off" | "sidebar" | "corner";

export type OverlayReason = "mode_off" | "manual_off" | "manual_on" | "task_active" | "task_inactive";

/** Runtime overlay state emitted by Rust as `overlay_state`; never persisted. */
export interface OverlayRuntimeState {
  visible: boolean;
  reason?: OverlayReason;
  mode?: OverlayMode;
}

export type JournalStage = "observe" | "dry_run" | "short" | "limited" | "normal";

export interface JournalRunConfig {
  sec: number;
  loop: number;
  live_snap: boolean;
  stage: JournalStage;
  map?: string;
  map_difficulty?: string;
  role?: string;
  run_key?: string;
  loadout_items?: string[];
  difficulty?: string;
  view_difficulty?: string;
  foreground_wait_sec?: number;
  foreground_wait_poll_sec?: number;
  chapter_sell_enabled?: boolean;
  chapter_sell_interval?: "every" | "every_n";
  chapter_sell_every_n?: number;
  chapter_sell_qualities?: string[];
  chapter_sell_confirm_dialog_probe_enabled?: boolean;
  chapter_sell_move_empty_guard_enabled?: boolean;
  disconnect_guard_enabled?: boolean;
  disconnect_max_reconnects?: number;
  journal_checkin?: boolean;
  journal_rewards?: boolean;
  weekly_cap_stop_enabled?: boolean;
  lobby_preset_check_enabled?: boolean;
  nightingale_emergency_enabled?: boolean;
}

/** task_progress payload for the journal task. Metric keys are reserved by the UI
 *  before the engine emits them; a missing key renders as its empty state. */
export interface JournalTaskProgress {
  task_id?: string;
  stage?: string;
  fsm_state?: string;
  difficulty?: string;
  loop?: number;
  completed_cycles?: number;
  sec_budget?: number;
  active_seconds?: number;
  live_snap?: boolean;
  bag_value?: number;
  purple_confirmed?: number;
  purple_max?: number;
  muse_done?: boolean;
  evac_remain_sec?: number;
  final?: boolean;
  [key: string]: unknown;
}

export interface Settings {
  /** Desktop-clone child-session settings; shell-only, stripped before engine reload. */
  child_session?: ChildSessionSettings;
  /** Engine config.journal: only the keys JournalSettings.from_config reads. */
  journal?: JournalRunConfig;
  /** Map-recognition preferences; never sent across the engine boundary. */
  journal_view?: import("./journalData").JournalSettings;
  tasks: { enabled: string[] };
  app: {
    language: "zh-CN" | "en-US";
    theme: "system" | "light" | "dark";
    launch_engine_on_start: boolean;
    launch_on_login: boolean;
    minimize_to_tray: boolean;
    ui_scale_percent: number;
    engine_hotkey: string;
    recognition_hotkey: string;
    floor_hotkey: string;
    diagnostic_images: boolean;
    developer_mode: boolean;
    prevent_system_sleep: boolean;
    prevent_display_sleep: boolean;
    check_updates_on_start: boolean;
    update_prereleases: boolean;
    update_source: "direct" | "proxy" | "ghfast" | "ghproxy_net";
    /** Launch gate: clean a leftover official IDV-LOGIN instance without asking. */
    idv_login_auto_clean: boolean;
  };
  /** Global start/stop/overlay shortcuts; registered by the Rust shell. */
  hotkeys: {
    start: string;
    stop: string;
    overlay_toggle?: string;
    overlay_toggle_enabled?: boolean;
  };
  engine: {
    memory_protection: boolean;
    heartbeat_interval_seconds: number;
  };
  game_window: {
    executable_path: string;
    resolution: "2560x1440" | "1920x1080" | "1600x900" | "1280x720";
    position: "center" | "unrestricted" | "top_left" | "top_right" | "bottom_left" | "bottom_right";
    borderless_layout: boolean;
    always_on_top: boolean;
    focus_game_on_start?: boolean;
    refocus_game_when_running?: boolean;
    refocus_grace_sec?: number;
    refocus_cooldown_sec?: number;
    refocus_max_per_min?: number;
    refocus_respect_user_switch?: boolean;
    process_names: string[];
    title_contains: string[];
    class_names: string[];
  };
  capture: { backend: string; idle_fps: number; active_fps: number };
  /** Live log window attached to the game; persisted with the Rust settings. */
  overlay: {
    mode: OverlayMode;
    always_on_top?: boolean;
    reassert_sec?: number;
    interactive?: boolean;
  };
  vision: { template_threshold: number; state_confirmation_count: number };
  automation: {
    login_platform: "android" | "ios";
    login_timeout_seconds: number;
    /** Selected IDV-LOGIN account UUID and display name; applied before launch. */
    login_account_uuid?: string;
    login_account_name?: string;
    login_routine: {
      enabled: boolean;
      share_reward: boolean;
      share_use_makeup_card: boolean;
      daily_reward: boolean;
      guild_checkin: boolean;
      store_special: boolean;
      store_allow_purchase: boolean;
      battle_stats?: boolean;
      battle_stats_after_matches?: boolean;
      battle_stats_min_matches?: number;
      step_timeout_sec: number;
    };
    screenshot_after_click_ms: number;
    click_after_detection_ms: number;
    click_position_jitter_px: number;
    click_interval_jitter_ms: number;
    click_duration_jitter_ms: number;
    blackjack_infinite_loop: boolean;
    hunter_match_infinite_loop: boolean;
    hunter_rank_infinite_loop: boolean;
    hide_seek_infinite_loop: boolean;
    camera_turn_scale_percent: number;
  };
  debug: { save_debug_screenshots: boolean; save_failure_screenshots: boolean; verbose_logs: boolean };
}

export interface TaskItem {
  id: TaskName;
  name: string;
  description: string;
  enabled: boolean;
  status: "idle" | "queued" | "running" | "paused";
}
