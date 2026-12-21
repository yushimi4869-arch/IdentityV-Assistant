use serde_json::{json, Value};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Listener, Manager};

pub(crate) const DEFAULT_ENABLED: bool = true;
pub(crate) const DEFAULT_GRACE_SEC: f64 = 1.0;
pub(crate) const DEFAULT_COOLDOWN_SEC: f64 = 3.0;
pub(crate) const DEFAULT_MAX_PER_MIN: u32 = 10;
pub(crate) const DEFAULT_RESPECT_USER_SWITCH: bool = true;

const POLL_INTERVAL: Duration = Duration::from_millis(250);
const USER_SWITCH_WINDOW_SEC: f64 = 10.0;
const USER_SWITCH_THRESHOLD: usize = 2;
const USER_SWITCH_PAUSE_SEC: f64 = 60.0;

#[derive(Debug, Clone, PartialEq)]
pub struct RefocusConfig {
    pub enabled: bool,
    pub grace_sec: f64,
    pub cooldown_sec: f64,
    pub max_per_min: u32,
    pub respect_user_switch: bool,
}

impl Default for RefocusConfig {
    fn default() -> Self {
        Self {
            enabled: DEFAULT_ENABLED,
            grace_sec: DEFAULT_GRACE_SEC,
            cooldown_sec: DEFAULT_COOLDOWN_SEC,
            max_per_min: DEFAULT_MAX_PER_MIN,
            respect_user_switch: DEFAULT_RESPECT_USER_SWITCH,
        }
    }
}

fn read_value<'a>(settings: &'a Value, pointers: &[&str]) -> Option<&'a Value> {
    pointers.iter().find_map(|ptr| settings.pointer(ptr))
}

fn read_bool(settings: &Value, pointers: &[&str], default: bool) -> bool {
    read_value(settings, pointers)
        .and_then(Value::as_bool)
        .unwrap_or(default)
}

fn read_f64(settings: &Value, pointers: &[&str], default: f64, min: f64, max: f64) -> f64 {
    read_value(settings, pointers)
        .and_then(Value::as_f64)
        .filter(|value| value.is_finite())
        .map(|value| value.clamp(min, max))
        .unwrap_or(default)
}

fn read_u32(settings: &Value, pointers: &[&str], default: u32, min: u32, max: u32) -> u32 {
    if let Some(raw) = read_value(settings, pointers).and_then(Value::as_u64) {
        return raw.clamp(min as u64, max as u64) as u32;
    }
    if let Some(raw) = read_value(settings, pointers).and_then(Value::as_i64) {
        return raw.clamp(min as i64, max as i64) as u32;
    }
    default
}

pub fn refocus_config(settings: &Value) -> RefocusConfig {
    RefocusConfig {
        enabled: read_bool(
            settings,
            &[
                "/game_window/refocus_game_when_running",
                "/window/refocus_game_when_running",
            ],
            DEFAULT_ENABLED,
        ),
        grace_sec: read_f64(
            settings,
            &["/game_window/refocus_grace_sec", "/window/refocus_grace_sec"],
            DEFAULT_GRACE_SEC,
            0.0,
            300.0,
        ),
        cooldown_sec: read_f64(
            settings,
            &[
                "/game_window/refocus_cooldown_sec",
                "/window/refocus_cooldown_sec",
            ],
            DEFAULT_COOLDOWN_SEC,
            0.0,
            300.0,
        ),
        max_per_min: read_u32(
            settings,
            &[
                "/game_window/refocus_max_per_min",
                "/window/refocus_max_per_min",
            ],
            DEFAULT_MAX_PER_MIN,
            0,
            600,
        ),
        respect_user_switch: read_bool(
            settings,
            &[
                "/game_window/refocus_respect_user_switch",
                "/window/refocus_respect_user_switch",
            ],
            DEFAULT_RESPECT_USER_SWITCH,
        ),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RefocusDecision {
    None,
    Refocus,
    PauseUserSwitch,
}

#[derive(Debug, Default)]
pub struct RefocusPolicy {
    config: RefocusConfig,
    lost_focus_since: Option<f64>,
    last_refocus_at: Option<f64>,
    last_foreground_hwnd: Option<isize>,
    user_switch_times: VecDeque<f64>,
    paused_until: Option<f64>,
    recent_refocuses: VecDeque<f64>,
}

impl RefocusPolicy {
    pub fn new(config: RefocusConfig) -> Self {
        Self {
            config,
            ..Self::default()
        }
    }

    pub fn config(&self) -> &RefocusConfig {
        &self.config
    }

    pub fn set_config(&mut self, config: RefocusConfig) {
        let was_enabled = self.config.enabled;
        self.config = config;
        if was_enabled && !self.config.enabled {
            self.reset();
        }
    }

    pub fn reset(&mut self) {
        self.lost_focus_since = None;
        self.last_refocus_at = None;
        self.last_foreground_hwnd = None;
        self.user_switch_times.clear();
        self.paused_until = None;
        self.recent_refocuses.clear();
    }

    pub fn observe(
        &mut self,
        now_sec: f64,
        task_running: bool,
        foreground_hwnd: Option<isize>,
        game_hwnd: Option<isize>,
        game_minimized: bool,
    ) -> RefocusDecision {
        if !self.config.enabled || !task_running {
            self.reset();
            return RefocusDecision::None;
        }
        let Some(game) = game_hwnd else {
            self.lost_focus_since = None;
            self.last_foreground_hwnd = None;
            self.user_switch_times.clear();
            return RefocusDecision::None;
        };
        if game_minimized {
            self.lost_focus_since = None;
            self.last_foreground_hwnd = None;
            self.user_switch_times.clear();
            return RefocusDecision::None;
        }
        if foreground_hwnd == Some(game) {
            self.lost_focus_since = None;
            self.last_foreground_hwnd = foreground_hwnd;
            return RefocusDecision::None;
        }
        if let Some(until) = self.paused_until {
            if now_sec < until {
                self.last_foreground_hwnd = foreground_hwnd;
                return RefocusDecision::None;
            }
            self.paused_until = None;
            self.user_switch_times.clear();
        }
        if self.config.respect_user_switch {
            if foreground_hwnd.is_some() && foreground_hwnd != self.last_foreground_hwnd {
                self.user_switch_times.push_back(now_sec);
                while let Some(&front) = self.user_switch_times.front() {
                    if now_sec - front > USER_SWITCH_WINDOW_SEC {
                        self.user_switch_times.pop_front();
                    } else {
                        break;
                    }
                }
                if self.user_switch_times.len() >= USER_SWITCH_THRESHOLD {
                    self.paused_until = Some(now_sec + USER_SWITCH_PAUSE_SEC);
                    self.user_switch_times.clear();
                    self.last_foreground_hwnd = foreground_hwnd;
                    self.lost_focus_since.get_or_insert(now_sec);
                    return RefocusDecision::PauseUserSwitch;
                }
            }
        }
        self.last_foreground_hwnd = foreground_hwnd;
        let lost_at = *self.lost_focus_since.get_or_insert(now_sec);
        if now_sec - lost_at < self.config.grace_sec {
            return RefocusDecision::None;
        }
        if let Some(last) = self.last_refocus_at {
            if now_sec - last < self.config.cooldown_sec {
                return RefocusDecision::None;
            }
        }
        while let Some(&front) = self.recent_refocuses.front() {
            if now_sec - front >= 60.0 {
                self.recent_refocuses.pop_front();
            } else {
                break;
            }
        }
        if self.recent_refocuses.len() >= self.config.max_per_min as usize {
            return RefocusDecision::None;
        }
        self.last_refocus_at = Some(now_sec);
        self.recent_refocuses.push_back(now_sec);
        RefocusDecision::Refocus
    }
}

struct Inner {
    policy: RefocusPolicy,
    task_running: bool,
    started_at: Instant,
}

pub struct RefocusState {
    inner: Mutex<Inner>,
    started: AtomicBool,
}

impl Default for RefocusState {
    fn default() -> Self {
        Self {
            inner: Mutex::new(Inner {
                policy: RefocusPolicy::default(),
                task_running: false,
                started_at: Instant::now(),
            }),
            started: AtomicBool::new(false),
        }
    }
}
pub(crate) fn apply(app: &AppHandle, settings: &Value) {
    let config = refocus_config(settings);
    let state = app.state::<RefocusState>();
    if let Ok(mut guard) = state.inner.lock() {
        guard.policy.set_config(config);
    };
}

pub(crate) fn initialize(app: &AppHandle, settings: &Value) -> Result<(), String> {
    apply(app, settings);
    let state = app.state::<RefocusState>();
    if state.started.swap(true, Ordering::SeqCst) {
        return Ok(());
    }
    let listener_app = app.clone();
    app.listen("engine-event", move |event| {
        if let Ok(payload) = serde_json::from_str::<Value>(event.payload()) {
            let state = listener_app.state::<RefocusState>();
            let Ok(mut guard) = state.inner.lock() else {
                return;
            };
            match payload.get("type").and_then(Value::as_str) {
                Some("task_started" | "task_resumed") => guard.task_running = true,
                Some("task_paused" | "task_finished") => guard.task_running = false,
                Some("heartbeat") => {
                    guard.task_running =
                        payload.get("task_status").and_then(Value::as_str) == Some("running");
                }
                Some("log")
                    if payload.get("engine_status").and_then(Value::as_str) == Some("stopped") =>
                {
                    guard.task_running = false;
                }
                _ => {}
            }
        }
    });
    let worker_app = app.clone();
    let _ = std::thread::Builder::new()
        .name("window-refocus".into())
        .spawn(move || loop {
            std::thread::sleep(POLL_INTERVAL);
            let active = {
                let state = worker_app.state::<RefocusState>();
                let Ok(mut guard) = state.inner.lock() else {
                    continue;
                };
                if !guard.policy.config().enabled || !guard.task_running {
                    let now_sec = guard.started_at.elapsed().as_secs_f64();
                    guard.policy.observe(now_sec, false, None, None, false);
                    false
                } else {
                    true
                }
            };
            if !active {
                continue;
            }
            let Ok(settings) = crate::config::load() else {
                continue;
            };
            let game = crate::window_focus::find_game_window(&settings)
                .ok()
                .flatten();
            let fg = crate::window_focus::foreground_hwnd();
            let decision = {
                let state = worker_app.state::<RefocusState>();
                let Ok(mut guard) = state.inner.lock() else {
                    continue;
                };
                let now_sec = guard.started_at.elapsed().as_secs_f64();
                let task_running = guard.task_running;
                guard.policy.set_config(refocus_config(&settings));
                guard.policy.observe(
                    now_sec,
                    task_running,
                    fg,
                    game.as_ref().map(|c| c.hwnd),
                    game.as_ref().is_some_and(|c| c.minimized),
                )
            };
            match decision {
                RefocusDecision::None => {}
                RefocusDecision::PauseUserSwitch => crate::logs::record(
                    &worker_app,
                    "info",
                    "window.refocus",
                    "检测到用户在切换窗口，暂停自动拉回 60s / User is switching windows; auto-refocus paused for 60s",
                    json!({}),
                ),
                RefocusDecision::Refocus => refocus_now(&worker_app),
            }
        });
    Ok(())
}

fn refocus_now(app: &AppHandle) {
    let settings = match crate::config::load() {
        Ok(value) => value,
        Err(error) => {
            crate::logs::record(
                app,
                "warning",
                "window.refocus",
                "失焦拉回读取设置失败 / Could not read settings for auto-refocus",
                json!({"error": error}),
            );
            return;
        }
    };
    match crate::window_focus::focus_game_window(&settings) {
        Ok(Some(hwnd)) => {
            crate::overlay::reassert_topmost(app, &settings);
            crate::logs::record(
                app,
                "info",
                "window.refocus",
                "运行中失焦，已拉回游戏窗口 / Refocused the game window while the task is running",
                json!({"hwnd": hwnd}),
            );
        }
        Ok(None) => {
            crate::logs::record(
                app,
                "info",
                "window.refocus",
                "运行中失焦，但没有找到可拉回的游戏窗口 / No game window available to refocus",
                json!({}),
            );
        }
        Err(error) => {
            crate::logs::record(
                app,
                "warning",
                "window.refocus",
                "运行中失焦拉回失败 / Auto-refocus failed",
                json!({"error": error}),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refocus_config_reads_defaults_custom_legacy_and_clamped_values() {
        assert_eq!(refocus_config(&json!({})), RefocusConfig::default());
        let custom = refocus_config(&json!({
            "game_window": {
                "refocus_game_when_running": false,
                "refocus_grace_sec": 2.5,
                "refocus_cooldown_sec": 4.0,
                "refocus_max_per_min": 20,
                "refocus_respect_user_switch": false
            }
        }));
        assert_eq!(
            custom,
            RefocusConfig {
                enabled: false,
                grace_sec: 2.5,
                cooldown_sec: 4.0,
                max_per_min: 20,
                respect_user_switch: false,
            }
        );
        let legacy_clamped = refocus_config(&json!({
            "window": {
                "refocus_game_when_running": true,
                "refocus_grace_sec": 999.0,
                "refocus_cooldown_sec": -5.0,
                "refocus_max_per_min": 9999
            }
        }));
        assert_eq!(legacy_clamped.grace_sec, 300.0);
        assert_eq!(legacy_clamped.cooldown_sec, 0.0);
        assert_eq!(legacy_clamped.max_per_min, 600);
    }

    #[test]
    fn grace_and_cooldown_gate_refocus() {
        let mut policy = RefocusPolicy::new(RefocusConfig::default());
        assert_eq!(policy.observe(1.0, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(1.5, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(2.0, true, Some(200), Some(100), false), RefocusDecision::Refocus);
        assert_eq!(policy.observe(3.5, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(5.0, true, Some(200), Some(100), false), RefocusDecision::Refocus);
    }

    #[test]
    fn minimized_or_missing_game_window_stops_refocus() {
        let mut policy = RefocusPolicy::new(RefocusConfig::default());
        assert_eq!(policy.observe(1.0, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(2.5, true, Some(200), Some(100), true), RefocusDecision::None);
        assert_eq!(policy.observe(2.6, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(3.6, true, Some(200), Some(100), false), RefocusDecision::Refocus);
        assert_eq!(policy.observe(7.0, true, Some(200), None, false), RefocusDecision::None);
    }

    #[test]
    fn two_user_switches_within_ten_seconds_pause_for_sixty_seconds() {
        let mut policy = RefocusPolicy::new(RefocusConfig::default());
        assert_eq!(policy.observe(1.0, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(
            policy.observe(3.0, true, Some(300), Some(100), false),
            RefocusDecision::PauseUserSwitch
        );
        assert_eq!(policy.observe(10.0, true, Some(300), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(62.5, true, Some(300), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(63.0, true, Some(300), Some(100), false), RefocusDecision::Refocus);
    }

    #[test]
    fn respect_user_switch_false_does_not_pause() {
        let mut policy = RefocusPolicy::new(RefocusConfig {
            grace_sec: 0.0,
            cooldown_sec: 0.0,
            respect_user_switch: false,
            ..RefocusConfig::default()
        });
        assert_eq!(policy.observe(1.0, true, Some(200), Some(100), false), RefocusDecision::Refocus);
        assert_eq!(policy.observe(2.0, true, Some(300), Some(100), false), RefocusDecision::Refocus);
        assert_eq!(policy.observe(3.0, true, Some(400), Some(100), false), RefocusDecision::Refocus);
    }

    #[test]
    fn max_per_min_caps_at_ten_and_disabled_resets_state() {
        let mut cfg = RefocusConfig {
            grace_sec: 0.0,
            cooldown_sec: 0.0,
            max_per_min: 10,
            respect_user_switch: false,
            enabled: true,
        };
        let mut policy = RefocusPolicy::new(cfg.clone());
        for i in 0..10 {
            assert_eq!(
                policy.observe(i as f64, true, Some(200), Some(100), false),
                RefocusDecision::Refocus
            );
        }
        assert_eq!(policy.observe(10.0, true, Some(200), Some(100), false), RefocusDecision::None);
        assert_eq!(policy.observe(60.0, true, Some(200), Some(100), false), RefocusDecision::Refocus);
        cfg.enabled = false;
        policy.set_config(cfg.clone());
        assert_eq!(policy.observe(61.0, true, Some(200), Some(100), false), RefocusDecision::None);
        cfg.enabled = true;
        policy.set_config(cfg);
        assert_eq!(policy.observe(61.5, true, Some(200), Some(100), false), RefocusDecision::Refocus);
    }
}
