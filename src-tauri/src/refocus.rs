//! Refocus the game window when the user leaves it while a task is running.
//!
//! The Python engine cannot legally call `SetForegroundWindow` after the user
//! clicks elsewhere, so the Tauri shell runs this watchdog. It never reacts
//! while no task is running, and respects the user's active window switching
//! instead of fighting for the mouse: two non-game foreground switches within
//! ten seconds pause all refocusing for a minute.
//!
//! The decision logic is pure (`RefocusPolicy::observe`); only the polling
//! thread touches Win32 and only it can really move the foreground window.

use std::{
    collections::VecDeque,
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};

use serde_json::Value;
use tauri::{AppHandle, Listener, Manager};

pub(crate) const DEFAULT_GRACE_SEC: f64 = 1.0;
pub(crate) const DEFAULT_COOLDOWN_SEC: f64 = 3.0;
pub(crate) const DEFAULT_MAX_PER_MIN: u32 = 10;
pub(crate) const DEFAULT_RESPECT_USER_SWITCH: bool = true;

const POLL_INTERVAL: Duration = Duration::from_millis(250);
const USER_SWITCH_WINDOW: Duration = Duration::from_secs(10);
const USER_SWITCH_PAUSE: Duration = Duration::from_secs(60);
const REFOCUS_WINDOW: Duration = Duration::from_secs(60);

/// `game_window.refocus_*` with the same `/window/` legacy alias used by the
/// b12a focus-on-start key. Values are clamped so a hand-edited config cannot
/// turn the watchdog into a busy loop.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct RefocusConfig {
    pub enabled: bool,
    pub grace_sec: f64,
    pub cooldown_sec: f64,
    pub max_per_min: u32,
    pub respect_user_switch: bool,
}

impl Default for RefocusConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            grace_sec: DEFAULT_GRACE_SEC,
            cooldown_sec: DEFAULT_COOLDOWN_SEC,
            max_per_min: DEFAULT_MAX_PER_MIN,
            respect_user_switch: DEFAULT_RESPECT_USER_SWITCH,
        }
    }
}

fn setting<'a>(settings: &'a Value, key: &str) -> Option<&'a Value> {
    settings
        .pointer(&format!("/game_window/{key}"))
        .or_else(|| settings.pointer(&format!("/window/{key}")))
}

fn seconds(settings: &Value, key: &str, default: f64) -> f64 {
    setting(settings, key)
        .and_then(Value::as_f64)
        .filter(|value| value.is_finite() && *value >= 0.0)
        .map(|value| value.min(60.0))
        .unwrap_or(default)
}

pub(crate) fn refocus_config(settings: &Value) -> RefocusConfig {
    RefocusConfig {
        enabled: setting(settings, "refocus_game_when_running")
            .and_then(Value::as_bool)
            .unwrap_or(true),
        grace_sec: seconds(settings, "refocus_grace_sec", DEFAULT_GRACE_SEC),
        cooldown_sec: seconds(settings, "refocus_cooldown_sec", DEFAULT_COOLDOWN_SEC),
        max_per_min: setting(settings, "refocus_max_per_min")
            .and_then(Value::as_u64)
            .map(|value| value.min(600) as u32)
            .unwrap_or(DEFAULT_MAX_PER_MIN),
        respect_user_switch: setting(settings, "refocus_respect_user_switch")
            .and_then(Value::as_bool)
            .unwrap_or(DEFAULT_RESPECT_USER_SWITCH),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct GameWindow {
    pub hwnd: isize,
    pub minimized: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum RefocusDecision {
    None,
    Refocus,
    /// The user switched away twice inside ten seconds; refocusing is paused.
    PauseUserSwitch,
}

pub(crate) struct RefocusPolicy {
    config: RefocusConfig,
    away_since: Option<Instant>,
    last_attempt: Option<Instant>,
    attempts: VecDeque<Instant>,
    switches: VecDeque<Instant>,
    last_foreground: Option<isize>,
    pause_until: Option<Instant>,
}

impl Default for RefocusPolicy {
    fn default() -> Self {
        Self::new(RefocusConfig::default())
    }
}

impl RefocusPolicy {
    pub(crate) fn new(config: RefocusConfig) -> Self {
        Self {
            config,
            away_since: None,
            last_attempt: None,
            attempts: VecDeque::new(),
            switches: VecDeque::new(),
            last_foreground: None,
            pause_until: None,
        }
    }

    pub(crate) fn config(&self) -> RefocusConfig {
        self.config
    }

    pub(crate) fn set_config(&mut self, config: RefocusConfig) {
        if self.config != config {
            self.config = config;
            self.reset();
        }
    }

    pub(crate) fn reset(&mut self) {
        self.away_since = None;
        self.last_attempt = None;
        self.attempts.clear();
        self.switches.clear();
        self.last_foreground = None;
        self.pause_until = None;
    }

    /// Pure decision. `foreground` is the current foreground HWND; `game` is
    /// the tracked game window, or `None` when it is missing/minimized.
    pub(crate) fn observe(
        &mut self,
        now: Instant,
        foreground: Option<isize>,
        game: Option<GameWindow>,
    ) -> RefocusDecision {
        if !self.config.enabled {
            self.reset();
            return RefocusDecision::None;
        }
        let Some(game) = game.filter(|game| !game.minimized) else {
            self.reset();
            return RefocusDecision::None;
        };
        let is_game = foreground == Some(game.hwnd);

        if foreground != self.last_foreground {
            self.last_foreground = foreground;
            if let Some(hwnd) = foreground {
                if hwnd != game.hwnd {
                    self.switches.push_back(now);
                    while self
                        .switches
                        .front()
                        .is_some_and(|switch| now.duration_since(*switch) > USER_SWITCH_WINDOW)
                    {
                        self.switches.pop_front();
                    }
                    let paused = self.pause_until.is_some_and(|until| now < until);
                    if self.config.respect_user_switch && !paused && self.switches.len() >= 2 {
                        self.pause_until = Some(now + USER_SWITCH_PAUSE);
                        self.switches.clear();
                        self.away_since = None;
                        return RefocusDecision::PauseUserSwitch;
                    }
                }
            }
        }

        if is_game {
            self.away_since = None;
            return RefocusDecision::None;
        }
        if self.pause_until.is_some_and(|until| now < until) {
            self.away_since = None;
            return RefocusDecision::None;
        }

        let away_since = *self.away_since.get_or_insert(now);
        if now.duration_since(away_since).as_secs_f64() < self.config.grace_sec {
            return RefocusDecision::None;
        }
        if self
            .last_attempt
            .is_some_and(|last| now.duration_since(last) < self.config.cooldown())
        {
            return RefocusDecision::None;
        }
        while self.attempts.front().is_some_and(|attempt| {
            now.duration_since(*attempt) >= REFOCUS_WINDOW
        }) {
            self.attempts.pop_front();
        }
        if self.config.max_per_min == 0
            || self.attempts.len() >= self.config.max_per_min as usize
        {
            return RefocusDecision::None;
        }

        self.attempts.push_back(now);
        self.last_attempt = Some(now);
        self.away_since = None;
        RefocusDecision::Refocus
    }
}

impl RefocusConfig {
    fn cooldown(&self) -> Duration {
        Duration::from_secs_f64(self.cooldown_sec)
    }
}

#[derive(Default)]
pub struct RefocusState {
    started: AtomicBool,
    running: AtomicBool,
    game: Mutex<Option<GameWindow>>,
    policy: Mutex<RefocusPolicy>,
}

pub(crate) fn initialize(app: &AppHandle, settings: &Value) -> Result<(), String> {
    let state = app.state::<RefocusState>();
    *state.policy.lock().unwrap() = RefocusPolicy::new(refocus_config(settings));
    if state.started.swap(true, Ordering::SeqCst) {
        return Ok(());
    }
    let event_app = app.clone();
    app.listen("engine-event", move |event| {
        if let Ok(payload) = serde_json::from_str::<Value>(event.payload()) {
            handle_engine_event(&event_app, &payload);
        }
    });
    let poll_app = app.clone();
    std::thread::Builder::new()
        .name("window-refocus".into())
        .spawn(move || watchdog_loop(poll_app))
        .map_err(|error| error.to_string())?;
    Ok(())
}

pub(crate) fn apply(app: &AppHandle, settings: &Value) {
    let state = app.state::<RefocusState>();
    let config = refocus_config(settings);
    state.policy.lock().unwrap().set_config(config);
}

fn set_running(app: &AppHandle, running: bool) {
    let state = app.state::<RefocusState>();
    state.running.store(running, Ordering::SeqCst);
    if !running {
        state.policy.lock().unwrap().reset();
    }
}

fn update_game(app: &AppHandle, payload: &Value) {
    let state = app.state::<RefocusState>();
    let found = payload["found"].as_bool().unwrap_or(false);
    let hwnd = payload["hwnd"].as_i64().map(|value| value as isize);
    let minimized = payload["is_minimized"].as_bool().unwrap_or(false)
        || payload["window_status"]
            .as_str()
            .is_some_and(|status| status != "ready");
    *state.game.lock().unwrap() = found
        .then_some(hwnd)
        .flatten()
        .filter(|_| !minimized)
        .map(|hwnd| GameWindow {
            hwnd,
            minimized: false,
        });
}

fn handle_engine_event(app: &AppHandle, payload: &Value) {
    match payload["type"].as_str() {
        Some("heartbeat") => {
            update_game(app, payload);
            set_running(app, payload["task_status"].as_str() == Some("running"));
        }
        Some("window_health") => update_game(app, payload),
        Some("task_started" | "task_resumed") => set_running(app, true),
        Some("task_paused" | "task_finished") => set_running(app, false),
        Some("log") if payload["engine_status"].as_str() == Some("stopped") => {
            set_running(app, false)
        }
        _ => {}
    }
}

fn watchdog_loop(app: AppHandle) {
    loop {
        std::thread::sleep(POLL_INTERVAL);
        let state = app.state::<RefocusState>();
        if !state.running.load(Ordering::SeqCst) {
            continue;
        }
        if !state.policy.lock().unwrap().config().enabled {
            continue;
        }
        let game = live_game(*state.game.lock().unwrap());
        let foreground = foreground_window();
        let decision = state
            .policy
            .lock()
            .unwrap()
            .observe(Instant::now(), foreground, game);
        match decision {
            RefocusDecision::None => {}
            RefocusDecision::PauseUserSwitch => crate::logs::record(
                &app,
                "info",
                "window.refocus",
                "检测到主人在切窗口，暂停自动拉回 60s / User is switching windows; auto-refocus paused for 60s",
                serde_json::json!({"pause_sec": 60}),
            ),
            RefocusDecision::Refocus => refocus_now(&app),
        }
    }
}

fn refocus_now(app: &AppHandle) {
    let settings = match crate::config::load() {
        Ok(settings) => settings,
        Err(error) => {
            crate::logs::record(
                app,
                "warning",
                "window.refocus",
                "失焦拉回读取设置失败 / Could not read settings for auto-refocus",
                serde_json::json!({"error": error}),
            );
            return;
        }
    };
    match crate::window_focus::focus_game_window(&settings) {
        Ok(Some(hwnd)) => {
            crate::logs::record(
                app,
                "debug",
                "window.refocus",
                "运行中失焦，已拉回游戏窗口 / Refocused the game window while the task is running",
                serde_json::json!({"hwnd": hwnd}),
            );
            // The overlay may have lost the topmost slot to the window that
            // just had focus; re-assert it immediately after the pull-back.
            crate::overlay::reassert_topmost(app);
        }
        Ok(None) => crate::logs::record(
            app,
            "debug",
            "window.refocus",
            "运行中失焦，但没有找到可拉回的游戏窗口 / No game window available to refocus",
            serde_json::json!({}),
        ),
        Err(error) => crate::logs::record(
            app,
            "warning",
            "window.refocus",
            "运行中失焦拉回失败 / Auto-refocus failed",
            serde_json::json!({"error": error}),
        ),
    }
}

#[cfg(windows)]
fn foreground_window() -> Option<isize> {
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    let hwnd = unsafe { GetForegroundWindow() };
    (hwnd.0 as isize != 0).then_some(hwnd.0 as isize)
}

#[cfg(not(windows))]
fn foreground_window() -> Option<isize> {
    None
}

#[cfg(windows)]
fn live_game(game: Option<GameWindow>) -> Option<GameWindow> {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{IsIconic, IsWindow};

    let game = game?;
    let hwnd = HWND(game.hwnd as *mut _);
    if !unsafe { IsWindow(Some(hwnd)) }.as_bool() {
        return None;
    }
    Some(GameWindow {
        hwnd: game.hwnd,
        minimized: unsafe { IsIconic(hwnd) }.as_bool(),
    })
}

#[cfg(not(windows))]
fn live_game(game: Option<GameWindow>) -> Option<GameWindow> {
    game
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn config() -> RefocusConfig {
        RefocusConfig::default()
    }

    fn game() -> GameWindow {
        GameWindow {
            hwnd: 100,
            minimized: false,
        }
    }

    fn at(base: Instant, millis: u64) -> Instant {
        base + Duration::from_millis(millis)
    }

    #[test]
    fn configuration_defaults_and_aliases_match_the_contract() {
        let defaults = refocus_config(&json!({}));
        assert_eq!(defaults, RefocusConfig::default());
        assert!(defaults.enabled);
        assert_eq!(defaults.grace_sec, 1.0);
        assert_eq!(defaults.cooldown_sec, 3.0);
        assert_eq!(defaults.max_per_min, 10);
        assert!(defaults.respect_user_switch);

        let custom = refocus_config(&json!({"game_window": {
            "refocus_game_when_running": false,
            "refocus_grace_sec": 0.5,
            "refocus_cooldown_sec": 5.0,
            "refocus_max_per_min": 3,
            "refocus_respect_user_switch": false,
        }}));
        assert_eq!(
            custom,
            RefocusConfig {
                enabled: false,
                grace_sec: 0.5,
                cooldown_sec: 5.0,
                max_per_min: 3,
                respect_user_switch: false,
            }
        );
        let legacy = refocus_config(&json!({"window": {
            "refocus_game_when_running": true,
            "refocus_grace_sec": 2.0,
        }}));
        assert_eq!(legacy.grace_sec, 2.0);
        assert!(legacy.enabled);
        let clamped = refocus_config(&json!({"game_window": {
            "refocus_grace_sec": -1.0,
            "refocus_cooldown_sec": 500.0,
            "refocus_max_per_min": 700,
        }}));
        assert_eq!(clamped.grace_sec, 1.0);
        assert_eq!(clamped.cooldown_sec, 60.0);
        assert_eq!(clamped.max_per_min, 600);
    }

    #[test]
    fn refocus_waits_for_the_grace_period_then_honours_cooldown() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(config());
        assert_eq!(
            policy.observe(at(base, 10), Some(100), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 100), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 600), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 1100), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
        // Still away, but the three-second cooldown has not elapsed.
        assert_eq!(
            policy.observe(at(base, 2000), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 4200), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
    }

    #[test]
    fn refocus_stops_when_the_game_is_minimized_or_missing() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(config());
        assert_eq!(
            policy.observe(at(base, 100), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(
                at(base, 500),
                Some(200),
                Some(GameWindow {
                    hwnd: 100,
                    minimized: true
                })
            ),
            RefocusDecision::None
        );
        // The away timer was cleared by the minimized frame.
        assert_eq!(
            policy.observe(at(base, 1200), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 2200), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
        assert_eq!(
            policy.observe(at(base, 2300), Some(200), None),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 3200), Some(200), Some(game())),
            RefocusDecision::None
        );
    }

    #[test]
    fn two_user_switches_within_ten_seconds_pause_refocus_for_a_minute() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(config());
        assert_eq!(
            policy.observe(at(base, 100), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 1200), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
        // The successful pull made the game foreground again.
        assert_eq!(
            policy.observe(at(base, 1300), Some(100), Some(game())),
            RefocusDecision::None
        );
        // The user switches away a second time: pause instead of fighting.
        assert_eq!(
            policy.observe(at(base, 2000), Some(200), Some(game())),
            RefocusDecision::PauseUserSwitch
        );
        assert_eq!(
            policy.observe(at(base, 40_000), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 61_000), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 62_100), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 63_100), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
    }

    #[test]
    fn user_switch_pause_can_be_disabled() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(RefocusConfig {
            respect_user_switch: false,
            ..config()
        });
        policy.observe(at(base, 100), Some(200), Some(game()));
        assert_eq!(
            policy.observe(at(base, 1200), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
        policy.observe(at(base, 1300), Some(100), Some(game()));
        assert_eq!(
            policy.observe(at(base, 2000), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 4300), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
    }

    #[test]
    fn per_minute_cap_slides_after_sixty_seconds() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(RefocusConfig {
            respect_user_switch: false,
            ..config()
        });
        let mut refocuses = 0;
        for index in 0..12 {
            let start = 4000 * index;
            policy.observe(at(base, start + 100), Some(100), Some(game()));
            policy.observe(at(base, start + 200), Some(200), Some(game()));
            let decision = policy.observe(at(base, start + 1300), Some(200), Some(game()));
            if decision == RefocusDecision::Refocus {
                refocuses += 1;
            }
            if index >= 10 {
                assert_eq!(decision, RefocusDecision::None, "index {index}");
            }
        }
        assert_eq!(refocuses, 10);
        // The oldest attempt is now outside the one-minute window.
        policy.observe(at(base, 61_100), Some(100), Some(game()));
        policy.observe(at(base, 61_200), Some(200), Some(game()));
        assert_eq!(
            policy.observe(at(base, 62_300), Some(200), Some(game())),
            RefocusDecision::Refocus
        );
    }

    #[test]
    fn disabled_watchdog_never_refocuses_and_resets_state() {
        let base = Instant::now();
        let mut policy = RefocusPolicy::new(RefocusConfig {
            enabled: false,
            ..config()
        });
        assert_eq!(
            policy.observe(at(base, 100), Some(200), Some(game())),
            RefocusDecision::None
        );
        assert_eq!(
            policy.observe(at(base, 5000), Some(200), Some(game())),
            RefocusDecision::None
        );
    }
}
