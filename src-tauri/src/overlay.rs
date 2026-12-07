// Live log overlay attached to the game window.
//
// The overlay is an undecorated, always-on-top WebView anchored to the game
// window. `sidebar` sits outside the game on the right; `corner` covers the
// bottom-left client area and ignores mouse input. Geometry comes from the
// engine `window_health`/`heartbeat` payloads and is re-checked every 250 ms so
// the overlay follows moves, resizes, minimize/restore and closure.

use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    time::{Duration, Instant},
};

use serde_json::Value;
use tauri::{
    AppHandle, Emitter, Listener, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};

const LABEL: &str = "overlay";
const SIDEBAR_GAP: i32 = 8;
const SIDEBAR_WIDTH: u32 = 380;
const CORNER_LEFT_INSET: i32 = 12;
const CORNER_BOTTOM_INSET: i32 = 244; // 232 px tall + 12 px bottom gap
const CORNER_WIDTH: u32 = 520;
const CORNER_HEIGHT: u32 = 232;
const POLL_INTERVAL: Duration = Duration::from_millis(250);
pub(crate) const DEFAULT_REASSERT_SEC: f64 = 1.0;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum OverlayMode {
    Off,
    #[default]
    Sidebar,
    Corner,
}

impl OverlayMode {
    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "off" => Some(Self::Off),
            "sidebar" => Some(Self::Sidebar),
            "corner" => Some(Self::Corner),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Sidebar => "sidebar",
            Self::Corner => "corner",
        }
    }
}

/// Shell-only overlay behaviour persisted under `overlay`. The engine ignores
/// these keys; `always_on_top` is independent from `game_window.always_on_top`
/// (that one peers the *game* window, this one only the log overlay).
#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct OverlayOptions {
    pub always_on_top: bool,
    pub reassert_sec: f64,
    pub interactive: bool,
}

impl Default for OverlayOptions {
    fn default() -> Self {
        Self {
            always_on_top: true,
            reassert_sec: DEFAULT_REASSERT_SEC,
            interactive: false,
        }
    }
}

pub(crate) fn overlay_options(settings: &Value) -> OverlayOptions {
    let overlay = &settings["overlay"];
    let reassert_sec = overlay["reassert_sec"]
        .as_f64()
        .filter(|value| value.is_finite() && *value >= 0.0)
        .unwrap_or(DEFAULT_REASSERT_SEC);
    OverlayOptions {
        always_on_top: overlay["always_on_top"].as_bool().unwrap_or(true),
        reassert_sec,
        interactive: overlay["interactive"].as_bool().unwrap_or(false),
    }
}

/// Whether the topmost assertion must run now. `elapsed` is time since the
/// previous assertion; `None` means the overlay has not been asserted yet.
pub(crate) fn should_reassert_topmost(
    options: OverlayOptions,
    visible: bool,
    elapsed: Option<Duration>,
) -> bool {
    if !visible || !options.always_on_top || options.reassert_sec <= 0.0 {
        return false;
    }
    elapsed.is_none_or(|elapsed| elapsed.as_secs_f64() >= options.reassert_sec)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OverlayReason {
    ModeOff,
    ManualOff,
    ManualOn,
    TaskActive,
    TaskInactive,
}

impl OverlayReason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::ModeOff => "mode_off",
            Self::ManualOff => "manual_off",
            Self::ManualOn => "manual_on",
            Self::TaskActive => "task_active",
            Self::TaskInactive => "task_inactive",
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Rect {
    pub left: i32,
    pub top: i32,
    pub width: u32,
    pub height: u32,
}

#[derive(Clone, Copy, Debug)]
struct GameWindow {
    hwnd: Option<isize>,
    fallback: Option<Rect>,
    minimized: bool,
}

#[derive(Default)]
pub struct OverlayState {
    started: AtomicBool,
    mode: Mutex<OverlayMode>,
    options: Mutex<OverlayOptions>,
    task_active: Mutex<bool>,
    manual: Mutex<Option<bool>>,
    shown: Mutex<bool>,
    reported: Mutex<Option<(bool, OverlayReason, OverlayMode)>>,
    game: Mutex<Option<GameWindow>>,
    last_rect: Mutex<Option<Rect>>,
    applied_mode: Mutex<Option<(OverlayMode, bool)>>,
    last_reassert: Mutex<Option<Instant>>,
    window_lock: Mutex<()>,
}

pub fn initialize(app: &AppHandle, settings: &Value) -> Result<(), String> {
    let state = app.state::<OverlayState>();
    let mode = settings["overlay"]["mode"]
        .as_str()
        .and_then(OverlayMode::parse)
        .unwrap_or_default();
    *state.mode.lock().unwrap() = mode;
    *state.options.lock().unwrap() = overlay_options(settings);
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
        .name("overlay-geometry".into())
        .spawn(move || loop {
            std::thread::sleep(POLL_INTERVAL);
            tick(&poll_app);
        })
        .map_err(|error| error.to_string())?;
    let (visible, reason) = desired_visible(&state);
    report_overlay_state(app, visible && *state.shown.lock().unwrap(), reason);
    Ok(())
}

/// Re-reads mode and overlay-only shell options after settings are saved.
pub(crate) fn apply(app: &AppHandle, settings: &Value) {
    let state = app.state::<OverlayState>();
    let mode = settings["overlay"]["mode"]
        .as_str()
        .and_then(OverlayMode::parse)
        .unwrap_or_default();
    let options = overlay_options(settings);
    let mode_changed = {
        let mut current = state.mode.lock().unwrap();
        let changed = *current != mode;
        *current = mode;
        changed
    };
    let options_changed = {
        let mut current = state.options.lock().unwrap();
        let changed = *current != options;
        *current = options;
        changed
    };
    if mode_changed {
        *state.manual.lock().unwrap() = None;
        *state.last_rect.lock().unwrap() = None;
        *state.applied_mode.lock().unwrap() = None;
    }
    if mode_changed || options_changed {
        *state.last_reassert.lock().unwrap() = None;
    }
    if mode == OverlayMode::Off {
        hide_overlay(app, OverlayReason::ModeOff);
    } else {
        if desired_visible(&state).0 {
            remember_game_window_hint(app, settings);
        }
        tick(app);
    }
}

fn remember_game_window(state: &OverlayState, payload: &Value) {
    let found = payload["found"].as_bool().unwrap_or(false);
    let hwnd = payload["hwnd"].as_i64().map(|value| value as isize);
    let fallback = rect_from_value(&payload["client_rect"]);
    let minimized = payload["is_minimized"].as_bool().unwrap_or(false)
        || payload["window_status"]
            .as_str()
            .is_some_and(|status| status != "ready");
    *state.game.lock().unwrap() = if found && (hwnd.is_some() || fallback.is_some()) {
        Some(GameWindow {
            hwnd,
            fallback,
            minimized,
        })
    } else {
        None
    };
}

fn handle_engine_event(app: &AppHandle, payload: &Value) {
    let state = app.state::<OverlayState>();
    let event_type = payload["type"].as_str().unwrap_or_default();
    match event_type {
        "window_health" | "heartbeat" => {
            remember_game_window(&state, payload);
            if event_type == "heartbeat" {
                match payload["task_status"].as_str() {
                    Some("running" | "paused") => *state.task_active.lock().unwrap() = true,
                    Some("idle") => {
                        let mut active = state.task_active.lock().unwrap();
                        if *active {
                            *active = false;
                            *state.manual.lock().unwrap() = None;
                        }
                    }
                    _ => {}
                }
            }
        }
        "task_started" | "task_resumed" => {
            *state.task_active.lock().unwrap() = true;
            *state.manual.lock().unwrap() = None;
        }
        "task_paused" => *state.task_active.lock().unwrap() = true,
        "task_finished" => {
            *state.task_active.lock().unwrap() = false;
            *state.manual.lock().unwrap() = None;
        }
        "log" if payload["engine_status"].as_str() == Some("stopped") => {
            *state.task_active.lock().unwrap() = false;
            *state.manual.lock().unwrap() = None;
        }
        _ => {}
    }
}

fn desired_visible(state: &OverlayState) -> (bool, OverlayReason) {
    if *state.mode.lock().unwrap() == OverlayMode::Off {
        return (false, OverlayReason::ModeOff);
    }
    if let Some(manual) = *state.manual.lock().unwrap() {
        return if manual {
            (true, OverlayReason::ManualOn)
        } else {
            (false, OverlayReason::ManualOff)
        };
    }
    if *state.task_active.lock().unwrap() {
        (true, OverlayReason::TaskActive)
    } else {
        (false, OverlayReason::TaskInactive)
    }
}

fn report_overlay_state(app: &AppHandle, visible: bool, reason: OverlayReason) {
    let state = app.state::<OverlayState>();
    let mode = *state.mode.lock().unwrap();
    {
        let mut reported = state.reported.lock().unwrap();
        if *reported == Some((visible, reason, mode)) {
            return;
        }
        *reported = Some((visible, reason, mode));
    }
    let _ = app.emit(
        "overlay_state",
        serde_json::json!({
            "visible": visible,
            "reason": reason.as_str(),
            "mode": mode.as_str(),
        }),
    );
}

fn rect_from_value(value: &Value) -> Option<Rect> {
    let left = value["left"].as_i64()? as i32;
    let top = value["top"].as_i64()? as i32;
    let width = value["width"].as_u64()?;
    let height = value["height"].as_u64()?;
    (width > 0 && height > 0).then_some(Rect {
        left,
        top,
        width: width as u32,
        height: height as u32,
    })
}

#[tauri::command]
pub fn overlay_status(app: AppHandle) -> Result<Value, String> {
    let state = app.state::<OverlayState>();
    let mode = *state.mode.lock().unwrap();
    let (visible, reason) = desired_visible(&state);
    Ok(serde_json::json!({
        "visible": visible && *state.shown.lock().unwrap(),
        "reason": reason.as_str(),
        "mode": mode.as_str(),
    }))
}

#[tauri::command]
pub fn overlay_set_mode(app: AppHandle, mode: String) -> Result<String, String> {
    let parsed =
        OverlayMode::parse(&mode).ok_or_else(|| format!("Unsupported overlay mode: {mode}"))?;
    let mut settings = crate::config::load()?;
    if !settings.is_object() {
        return Err("Settings must be a JSON object".into());
    }
    if !settings.get("overlay").is_some_and(Value::is_object) {
        settings["overlay"] = serde_json::json!({});
    }
    settings["overlay"]["mode"] = Value::from(parsed.as_str());
    crate::config::save(&settings)?;

    let state = app.state::<OverlayState>();
    *state.mode.lock().unwrap() = parsed;
    *state.manual.lock().unwrap() = None;
    *state.last_rect.lock().unwrap() = None;
    *state.applied_mode.lock().unwrap() = None;
    *state.last_reassert.lock().unwrap() = None;
    if parsed == OverlayMode::Off {
        hide_overlay(&app, OverlayReason::ModeOff);
    } else {
        remember_game_window_hint(&app, &settings);
        tick(&app);
    }
    Ok(parsed.as_str().to_string())
}

#[tauri::command]
pub fn overlay_toggle(app: AppHandle) -> Result<bool, String> {
    toggle_overlay(&app)
}

fn toggle_overlay(app: &AppHandle) -> Result<bool, String> {
    let state = app.state::<OverlayState>();
    if *state.mode.lock().unwrap() == OverlayMode::Off {
        return Ok(false);
    }
    let shown = *state.shown.lock().unwrap();
    let next = state
        .manual
        .lock()
        .unwrap()
        .map(|manual| !manual)
        .unwrap_or(!shown);
    *state.manual.lock().unwrap() = Some(next);
    *state.last_reassert.lock().unwrap() = None;
    if !next {
        hide_overlay(app, OverlayReason::ManualOff);
    } else {
        // Manual preview must also work when the engine is stopped and cannot
        // provide `window_health`; enumerate once at the toggle.
        if let Ok(settings) = crate::config::load() {
            remember_game_window_hint(app, &settings);
        }
        tick(app);
    }
    let visible = *state.shown.lock().unwrap();
    Ok(visible)
}

/// Cache a game-window hint without focusing it. Only used when no engine
/// heartbeat has supplied geometry yet (manual overlay preview).
fn remember_game_window_hint(app: &AppHandle, settings: &Value) {
    let state = app.state::<OverlayState>();
    if state.game.lock().unwrap().is_some() {
        return;
    }
    if let Ok(Some(candidate)) = crate::window_focus::find_game_window(settings) {
        let mut game = state.game.lock().unwrap();
        if game.is_none() {
            *game = Some(GameWindow {
                hwnd: Some(candidate.hwnd),
                fallback: None,
                minimized: false,
            });
        }
    }
}

/// Global shortcut entry point: same manual hide/show state as the Tasks-page
/// button, but it also leaves a user-visible info log.
pub(crate) fn toggle_from_hotkey(app: &AppHandle) -> Result<bool, String> {
    if *app.state::<OverlayState>().mode.lock().unwrap() == OverlayMode::Off {
        crate::logs::record(
            app,
            "info",
            "overlay",
            "閬僵妯″紡涓?off锛屽揩鎹烽敭鍒囨崲宸插拷鐣?/ Overlay mode is off; shortcut toggle ignored",
            serde_json::json!({"shortcut": true}),
        );
        return Ok(false);
    }
    let visible = toggle_overlay(app)?;
    crate::logs::record(
        app,
        "info",
        "overlay",
        if visible {
            "閬僵宸叉樉绀猴紙蹇嵎閿級 / Overlay shown (shortcut)"
        } else {
            "閬僵宸查殣钘忥紙蹇嵎閿級 / Overlay hidden (shortcut)"
        },
        serde_json::json!({"shortcut": true}),
    );
    Ok(visible)
}

fn tick(app: &AppHandle) {
    let state = app.state::<OverlayState>();
    let mode = *state.mode.lock().unwrap();
    let options = *state.options.lock().unwrap();
    let (desired, reason) = desired_visible(&state);
    if mode == OverlayMode::Off || !desired {
        hide_overlay(app, reason);
        return;
    }
    let Some(game) = *state.game.lock().unwrap() else {
        hide_overlay(app, reason);
        return;
    };
    if game.minimized || !overlay_should_show(true, game.minimized, mode) {
        hide_overlay(app, reason);
        return;
    }
    let Some(game_rect) = game_client_rect(&game) else {
        hide_overlay(app, reason);
        return;
    };
    let Some(work_area) = monitor_work_area(game_rect) else {
        hide_overlay(app, reason);
        return;
    };
    let target = overlay_rect(game_rect, mode, work_area);
    let window = match ensure_window(app) {
        Ok(window) => window,
        Err(error) => {
            eprintln!("Unable to create live log overlay: {error}");
            return;
        }
    };
    if *state.applied_mode.lock().unwrap() != Some((mode, options.interactive)) {
        apply_window_style(&window, options.interactive);
        *state.applied_mode.lock().unwrap() = Some((mode, options.interactive));
    }
    if *state.last_rect.lock().unwrap() != Some(target) {
        let _ = window.set_position(PhysicalPosition::new(target.left, target.top));
        let _ = window.set_size(PhysicalSize::new(target.width, target.height));
        *state.last_rect.lock().unwrap() = Some(target);
    }
    show_no_activate(app, &window);
    maybe_reassert_topmost(&state, &window, options);
    report_overlay_state(app, true, reason);
}

fn ensure_window(app: &AppHandle) -> Result<WebviewWindow, String> {
    let state = app.state::<OverlayState>();
    let _create_guard = state.window_lock.lock().unwrap();
    if let Some(window) = app.get_webview_window(LABEL) {
        return Ok(window);
    }
    let window =
        WebviewWindowBuilder::new(app, LABEL, WebviewUrl::App("index.html?overlay=1".into()))
            .title("Identity V Assistant 路 Live log")
            .inner_size(SIDEBAR_WIDTH as f64, 720.0)
            .transparent(true)
            .decorations(false)
            .skip_taskbar(true)
            .always_on_top(true)
            .shadow(false)
            .focused(false)
            .resizable(false)
            .visible(false)
            .build()
            .map_err(|error| error.to_string())?;
    let interactive = state.options.lock().unwrap().interactive;
    apply_window_style(&window, interactive);
    *state.last_rect.lock().unwrap() = None;
    *state.last_reassert.lock().unwrap() = None;
    Ok(window)
}

fn hide_overlay(app: &AppHandle, reason: OverlayReason) {
    if let Some(window) = app.get_webview_window(LABEL) {
        let _ = window.hide();
    }
    *app.state::<OverlayState>().shown.lock().unwrap() = false;
    report_overlay_state(app, false, reason);
}

fn show_no_activate(app: &AppHandle, window: &WebviewWindow) {
    // `WS_EX_NOACTIVATE` (applied at creation) keeps this from taking the
    // foreground; the explicit SW_SHOWNOACTIVATE below is the Windows
    // belt-and-braces path used by the b12a overlay.
    let _ = window.show();
    #[cfg(windows)]
    if let Ok(raw) = window.hwnd() {
        use windows::Win32::UI::WindowsAndMessaging::{ShowWindow, SW_SHOWNOACTIVATE};
        let hwnd = windows::Win32::Foundation::HWND(raw.0 as _);
        unsafe {
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        }
    }
    *app.state::<OverlayState>().shown.lock().unwrap() = true;
}

/// Default overlay windows are click-through and never activate. The explicit
/// `overlay.interactive` switch removes `WS_EX_TRANSPARENT` so the log can be
/// scrolled, while `WS_EX_NOACTIVATE` stays in place either way.
fn apply_window_style(window: &WebviewWindow, interactive: bool) {
    let _ = window.set_ignore_cursor_events(!interactive);
    #[cfg(windows)]
    if let Ok(raw) = window.hwnd() {
        use windows::Win32::UI::WindowsAndMessaging::{
            GetWindowLongPtrW, SetWindowLongPtrW, GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
            WS_EX_TRANSPARENT,
        };
        let hwnd = windows::Win32::Foundation::HWND(raw.0 as _);
        unsafe {
            let style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let pinned = (WS_EX_NOACTIVATE.0 | WS_EX_TOOLWINDOW.0) as isize;
            let transparent = WS_EX_TRANSPARENT.0 as isize;
            let style = if interactive {
                (style & !transparent) | pinned
            } else {
                style | pinned | transparent
            };
            let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style);
        }
    }
}

fn maybe_reassert_topmost(
    state: &OverlayState,
    window: &WebviewWindow,
    options: OverlayOptions,
) {
    let now = Instant::now();
    let elapsed = state
        .last_reassert
        .lock()
        .unwrap()
        .map(|last| now.duration_since(last));
    if !should_reassert_topmost(options, true, elapsed) {
        return;
    }
    assert_topmost(window);
    *state.last_reassert.lock().unwrap() = Some(now);
}

/// Assert `HWND_TOPMOST` without activating the overlay. Called by the geometry
/// tick and again immediately after the refocus watchdog pulls the game back.
pub(crate) fn reassert_topmost(app: &AppHandle) {
    let state = app.state::<OverlayState>();
    let options = *state.options.lock().unwrap();
    if !options.always_on_top || !*state.shown.lock().unwrap() {
        return;
    }
    let Some(window) = app.get_webview_window(LABEL) else {
        return;
    };
    assert_topmost(&window);
    *state.last_reassert.lock().unwrap() = Some(Instant::now());
}

#[cfg(windows)]
fn assert_topmost(window: &WebviewWindow) {
    if let Ok(raw) = window.hwnd() {
        use windows::Win32::UI::WindowsAndMessaging::{
            SetWindowPos, HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOOWNERZORDER,
            SWP_NOSIZE,
        };
        let hwnd = windows::Win32::Foundation::HWND(raw.0 as _);
        unsafe {
            // Only the overlay's own z-order changes; the game window is never
            // passed to SetWindowPos.
            let _ = SetWindowPos(
                hwnd,
                Some(HWND_TOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER,
            );
        }
    }
}

#[cfg(not(windows))]
fn assert_topmost(_window: &WebviewWindow) {}

fn game_client_rect(game: &GameWindow) -> Option<Rect> {
    #[cfg(windows)]
    if let Some(hwnd) = game.hwnd {
        use windows::Win32::Foundation::HWND;
        let hwnd = HWND(hwnd as _);
        unsafe {
            use windows::Win32::UI::WindowsAndMessaging::IsWindow;
            if !IsWindow(Some(hwnd)).as_bool() {
                return None;
            }
            if let Some(rect) = client_rect(hwnd) {
                return Some(rect);
            }
            // Missing payload/client rect: fall back to the outer window rect.
            return window_rect(hwnd);
        }
    }
    game.fallback
}

#[cfg(windows)]
unsafe fn client_rect(hwnd: windows::Win32::Foundation::HWND) -> Option<Rect> {
    use windows::Win32::Foundation::{POINT, RECT};
    use windows::Win32::Graphics::Gdi::ClientToScreen;
    use windows::Win32::UI::WindowsAndMessaging::{GetClientRect, IsIconic};

    if IsIconic(hwnd).as_bool() {
        return None;
    }
    let mut client = RECT::default();
    GetClientRect(hwnd, &mut client).ok()?;
    let width = client.right - client.left;
    let height = client.bottom - client.top;
    if width <= 0 || height <= 0 {
        return None;
    }
    let mut origin = POINT { x: 0, y: 0 };
    if !ClientToScreen(hwnd, &mut origin).as_bool() {
        return None;
    }
    Some(Rect {
        left: origin.x,
        top: origin.y,
        width: width as u32,
        height: height as u32,
    })
}

#[cfg(windows)]
unsafe fn window_rect(hwnd: windows::Win32::Foundation::HWND) -> Option<Rect> {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::UI::WindowsAndMessaging::GetWindowRect;

    let mut rect = RECT::default();
    GetWindowRect(hwnd, &mut rect).ok()?;
    let width = rect.right - rect.left;
    let height = rect.bottom - rect.top;
    (width > 0 && height > 0).then_some(Rect {
        left: rect.left,
        top: rect.top,
        width: width as u32,
        height: height as u32,
    })
}

#[cfg(windows)]
fn monitor_work_area(rect: Rect) -> Option<Rect> {
    use windows::Win32::Foundation::POINT;
    use windows::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromPoint, MONITORINFO, MONITOR_DEFAULTTONEAREST,
    };

    let point = POINT {
        x: rect.left + rect.width as i32 / 2,
        y: rect.top + rect.height as i32 / 2,
    };
    let monitor = unsafe { MonitorFromPoint(point, MONITOR_DEFAULTTONEAREST) };
    let mut info = MONITORINFO {
        cbSize: std::mem::size_of::<MONITORINFO>() as u32,
        ..Default::default()
    };
    if !unsafe { GetMonitorInfoW(monitor, &mut info) }.as_bool() {
        return None;
    }
    let work = info.rcWork;
    let width = work.right - work.left;
    let height = work.bottom - work.top;
    (width > 0 && height > 0).then_some(Rect {
        left: work.left,
        top: work.top,
        width: width as u32,
        height: height as u32,
    })
}

#[cfg(not(windows))]
fn monitor_work_area(_rect: Rect) -> Option<Rect> {
    None
}

pub fn overlay_rect(game: Rect, mode: OverlayMode, work: Rect) -> Rect {
    if mode == OverlayMode::Off {
        return Rect {
            left: game.left,
            top: game.top,
            width: 0,
            height: 0,
        };
    }
    let work_right = work.left + work.width as i32;
    let work_bottom = work.top + work.height as i32;
    if mode == OverlayMode::Corner {
        let width = CORNER_WIDTH.min(work.width);
        let height = CORNER_HEIGHT.min(work.height);
        let left = clamp(
            game.left + CORNER_LEFT_INSET,
            work.left,
            work_right - width as i32,
        );
        let top = clamp(
            game.top + game.height as i32 - CORNER_BOTTOM_INSET,
            work.top,
            work_bottom - height as i32,
        );
        return Rect {
            left,
            top,
            width,
            height,
        };
    }
    let width = SIDEBAR_WIDTH.min(work.width);
    let height = game.height.min(work.height);
    let mut left = game.left + game.width as i32 + SIDEBAR_GAP;
    if left + width as i32 > work_right {
        // Prefer the left side before overlapping the game on a narrow screen.
        left = game.left - width as i32 - SIDEBAR_GAP;
    }
    Rect {
        left: clamp(left, work.left, work_right - width as i32),
        top: clamp(game.top, work.top, work_bottom - height as i32),
        width,
        height,
    }
}

pub fn overlay_should_show(found: bool, minimized: bool, mode: OverlayMode) -> bool {
    found && !minimized && mode != OverlayMode::Off
}

fn clamp(value: i32, min: i32, max: i32) -> i32 {
    if max < min {
        min
    } else {
        value.clamp(min, max)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WORK: Rect = Rect {
        left: 0,
        top: 0,
        width: 1920,
        height: 1080,
    };

    #[test]
    fn sidebar_sits_right_of_the_game_and_clamps_to_the_work_area() {
        let game = Rect {
            left: 1000,
            top: 100,
            width: 800,
            height: 900,
        };
        let rect = overlay_rect(game, OverlayMode::Sidebar, WORK);
        // No room on the right: use the left side without leaving the monitor.
        assert_eq!(
            rect,
            Rect {
                left: 612,
                top: 100,
                width: 380,
                height: 900,
            }
        );
        let roomy = Rect {
            left: 100,
            top: 40,
            width: 600,
            height: 700,
        };
        let rect = overlay_rect(roomy, OverlayMode::Sidebar, WORK);
        assert_eq!(rect.left, 708);
        let edge = Rect {
            left: 0,
            top: 40,
            width: 1920,
            height: 700,
        };
        let rect = overlay_rect(edge, OverlayMode::Sidebar, WORK);
        assert_eq!(rect.left, 0);
        assert_eq!(rect.top, 40);
        assert_eq!(rect.height, 700);
    }

    #[test]
    fn corner_is_embedded_in_the_client_area_bottom_left() {
        let game = Rect {
            left: 100,
            top: 50,
            width: 1600,
            height: 900,
        };
        assert_eq!(
            overlay_rect(game, OverlayMode::Corner, WORK),
            Rect {
                left: 112,
                top: 706,
                width: 520,
                height: 232,
            }
        );
    }

    #[test]
    fn minimized_or_missing_game_window_hides_the_overlay() {
        assert!(!overlay_should_show(false, false, OverlayMode::Sidebar));
        assert!(!overlay_should_show(true, true, OverlayMode::Sidebar));
        assert!(!overlay_should_show(true, false, OverlayMode::Off));
        assert!(overlay_should_show(true, false, OverlayMode::Sidebar));
        assert!(overlay_should_show(true, false, OverlayMode::Corner));
    }

    #[test]
    fn sidebar_uses_the_work_area_of_the_games_monitor() {
        let second = Rect {
            left: -1920,
            top: 0,
            width: 1920,
            height: 1080,
        };
        let game = Rect {
            left: -1600,
            top: 200,
            width: 1600,
            height: 900,
        };
        let rect = overlay_rect(game, OverlayMode::Sidebar, second);
        assert_eq!(rect.left, -1920);
        assert_eq!(rect.top, 180);
        assert_eq!(rect.width, 380);
        assert_eq!(rect.height, 900);
    }

    #[test]
    fn visibility_reasons_cover_mode_manual_and_task_states() {
        let state = |mode, task_active, manual| {
            let state = OverlayState::default();
            *state.mode.lock().unwrap() = mode;
            *state.task_active.lock().unwrap() = task_active;
            *state.manual.lock().unwrap() = manual;
            state
        };
        assert_eq!(
            desired_visible(&state(OverlayMode::Off, true, Some(true))),
            (false, OverlayReason::ModeOff)
        );
        assert_eq!(
            desired_visible(&state(OverlayMode::Sidebar, true, Some(false))),
            (false, OverlayReason::ManualOff)
        );
        assert_eq!(
            desired_visible(&state(OverlayMode::Sidebar, false, Some(true))),
            (true, OverlayReason::ManualOn)
        );
        assert_eq!(
            desired_visible(&state(OverlayMode::Corner, true, None)),
            (true, OverlayReason::TaskActive)
        );
        assert_eq!(
            desired_visible(&state(OverlayMode::Sidebar, false, None)),
            (false, OverlayReason::TaskInactive)
        );
    }

    #[test]
    fn reason_names_are_stable_for_the_frontend_contract() {
        assert_eq!(OverlayReason::ModeOff.as_str(), "mode_off");
        assert_eq!(OverlayReason::ManualOff.as_str(), "manual_off");
        assert_eq!(OverlayReason::ManualOn.as_str(), "manual_on");
        assert_eq!(OverlayReason::TaskActive.as_str(), "task_active");
        assert_eq!(OverlayReason::TaskInactive.as_str(), "task_inactive");
    }

    #[test]
    fn mode_parsing_and_default_match_the_saved_setting() {
        assert_eq!(OverlayMode::parse("sidebar"), Some(OverlayMode::Sidebar));
        assert_eq!(OverlayMode::parse("CORNER"), Some(OverlayMode::Corner));
        assert_eq!(OverlayMode::parse("off"), Some(OverlayMode::Off));
        assert_eq!(OverlayMode::parse("overlay"), None);
        assert_eq!(OverlayMode::default(), OverlayMode::Sidebar);
    }

    #[test]
    fn overlay_options_default_to_topmost_with_a_one_second_reassert() {
        assert_eq!(
            overlay_options(&serde_json::json!({})),
            OverlayOptions {
                always_on_top: true,
                reassert_sec: 1.0,
                interactive: false,
            }
        );
        let custom = overlay_options(&serde_json::json!({"overlay": {
            "always_on_top": false,
            "reassert_sec": 0.0,
            "interactive": true,
        }}));
        assert!(!custom.always_on_top);
        assert_eq!(custom.reassert_sec, 0.0);
        assert!(custom.interactive);
        let malformed = overlay_options(&serde_json::json!({"overlay": {
            "always_on_top": "yes",
            "reassert_sec": -3.0,
            "interactive": 1,
        }}));
        assert_eq!(malformed, OverlayOptions::default());
    }

    #[test]
    fn topmost_reassert_decision_honours_visibility_interval_and_the_disable_switch() {
        let options = OverlayOptions::default();
        assert!(should_reassert_topmost(options, true, None));
        assert!(!should_reassert_topmost(options, false, None));
        assert!(!should_reassert_topmost(
            options,
            true,
            Some(Duration::from_millis(600))
        ));
        assert!(should_reassert_topmost(
            options,
            true,
            Some(Duration::from_millis(1000))
        ));
        assert!(!should_reassert_topmost(
            OverlayOptions {
                always_on_top: false,
                ..options
            },
            true,
            Some(Duration::from_secs(5))
        ));
        assert!(!should_reassert_topmost(
            OverlayOptions {
                reassert_sec: 0.0,
                ..options
            },
            true,
            None
        ));
    }
}
