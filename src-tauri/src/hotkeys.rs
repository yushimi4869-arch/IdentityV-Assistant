//! Global start/stop shortcuts for the task selected in the webview.
//!
//! Rust owns registration and the `hotkey` event only. The webview keeps the
//! selected task and turns the event into the existing `start_task` /
//! `resume_task` / `stop_task` commands, so task selection keeps a single
//! source of truth.

use serde_json::{json, Value};
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut};

pub(crate) const DEFAULT_START: &str = "Ctrl+Alt+J";
pub(crate) const DEFAULT_STOP: &str = "Ctrl+Alt+K";
pub(crate) const DEFAULT_OVERLAY: &str = "Ctrl+Alt+O";

#[derive(Clone, PartialEq)]
pub(crate) struct Hotkeys {
    start: String,
    stop: String,
    /// `None` when `hotkeys.overlay_toggle_enabled` is false.
    overlay: Option<String>,
}

#[derive(Clone)]
struct Registered {
    keys: Hotkeys,
    start: Shortcut,
    stop: Shortcut,
    overlay: Option<Shortcut>,
    overlay_error: Option<String>,
    overlay_conflict: bool,
}

#[derive(Default)]
pub(crate) struct HotkeyState {
    registered: Mutex<Option<Registered>>,
    operation: Mutex<()>,
}

fn configured_text<'a>(settings: &'a Value, key: &str, default: &'a str) -> &'a str {
    settings
        .get("hotkeys")
        .and_then(Value::as_object)
        .and_then(|section| section.get(key))
        .and_then(Value::as_str)
        .unwrap_or(default)
}

fn shortcut(value: &str) -> Result<Shortcut, String> {
    value.trim().parse::<Shortcut>().map_err(|_| {
        format!(
            "快捷键格式无效：“{value}”，例如 Ctrl+Alt+J / Invalid shortcut “{value}”; use e.g. Ctrl+Alt+J"
        )
    })
}

pub(crate) fn configured(settings: &Value) -> Result<Hotkeys, String> {
    let start = configured_text(settings, "start", DEFAULT_START)
        .trim()
        .to_string();
    let stop = configured_text(settings, "stop", DEFAULT_STOP)
        .trim()
        .to_string();
    let start_key = shortcut(&start)?;
    let stop_key = shortcut(&stop)?;
    if start_key == stop_key {
        return Err("启动与停止快捷键不能相同 / Start and stop shortcuts must differ".into());
    }
    if let Some(engine) = settings["app"]["engine_hotkey"]
        .as_str()
        .and_then(|value| value.trim().parse::<Shortcut>().ok())
    {
        if engine == start_key || engine == stop_key {
            return Err(
                "全局启动/停止快捷键不能与引擎快捷键相同 / Global start/stop shortcuts must differ from the engine shortcut"
                    .into(),
            );
        }
    }
    // A duplicate overlay shortcut is a warning in the settings page, not a
    // save-blocking error. Registration skips it and keeps start/stop usable.
    let overlay_enabled = settings["hotkeys"]["overlay_toggle_enabled"]
        .as_bool()
        .unwrap_or(true);
    let overlay = if overlay_enabled {
        let overlay = configured_text(settings, "overlay_toggle", DEFAULT_OVERLAY)
            .trim()
            .to_string();
        shortcut(&overlay)?;
        Some(overlay)
    } else {
        None
    };
    Ok(Hotkeys {
        start,
        stop,
        overlay,
    })
}

pub(crate) fn validate(settings: &Value) -> Result<(), String> {
    configured(settings).map(|_| ())
}

pub(crate) fn migrate(settings: &mut Value) {
    let Some(root) = settings.as_object_mut() else {
        return;
    };
    if !root.get("hotkeys").is_some_and(Value::is_object) {
        root.insert("hotkeys".into(), json!({}));
    }
    let section = root.get_mut("hotkeys").expect("inserted above");
    for (key, default) in [
        ("start", DEFAULT_START),
        ("stop", DEFAULT_STOP),
        ("overlay_toggle", DEFAULT_OVERLAY),
    ] {
        if !section
            .get(key)
            .and_then(Value::as_str)
            .is_some_and(|value| !value.trim().is_empty())
        {
            section[key] = Value::from(default);
        }
    }
    if !section
        .get("overlay_toggle_enabled")
        .is_some_and(Value::is_boolean)
    {
        section["overlay_toggle_enabled"] = Value::Bool(true);
    }
}

fn register(app: &AppHandle, keys: &Hotkeys) -> Result<Registered, String> {
    let start = shortcut(&keys.start)?;
    let stop = shortcut(&keys.stop)?;
    let overlay_key = keys.overlay.as_deref().map(shortcut).transpose()?;
    if let Err(error) = app.global_shortcut().register(start) {
        return Err(format!(
            "无法注册启动快捷键 {}：{error} / Cannot register start shortcut {}: {error}",
            keys.start, keys.start
        ));
    }
    if let Err(error) = app.global_shortcut().register(stop) {
        let _ = app.global_shortcut().unregister(start);
        return Err(format!(
            "无法注册停止快捷键 {}：{error} / Cannot register stop shortcut {}: {error}",
            keys.stop, keys.stop
        ));
    }
    let mut overlay = None;
    let mut overlay_error = None;
    let mut overlay_conflict = false;
    if let (Some(text), Some(key)) = (keys.overlay.as_deref(), overlay_key) {
        if key == start || key == stop {
            overlay_conflict = true;
            overlay_error = Some(format!(
                "遮罩快捷键 {text} 与启动/停止快捷键重复，已跳过注册 / Overlay shortcut {text} duplicates start/stop and was not registered"
            ));
        } else if let Err(error) = app.global_shortcut().register(key) {
            overlay_error = Some(format!(
                "无法注册遮罩快捷键 {text}：{error} / Cannot register overlay shortcut {text}: {error}"
            ));
        } else {
            overlay = Some(key);
        }
        if let Some(error) = overlay_error.as_deref() {
            crate::logs::record(
                app,
                "warning",
                "hotkeys",
                error,
                serde_json::json!({"overlay_toggle": text}),
            );
        }
    }
    Ok(Registered {
        keys: keys.clone(),
        start,
        stop,
        overlay,
        overlay_error,
        overlay_conflict,
    })
}

pub(crate) fn apply(app: &AppHandle, settings: &Value) -> Result<(), String> {
    let keys = configured(settings)?;
    let state = app.state::<HotkeyState>();
    let _operation = state.operation.lock().map_err(|error| error.to_string())?;
    let previous = state
        .registered
        .lock()
        .map_err(|error| error.to_string())?
        .clone();
    if let Some(previous) = previous.as_ref() {
        let overlay_settled = keys.overlay.is_none()
            || previous.overlay.is_some()
            || previous.overlay_error.is_some();
        if previous.keys == keys
            && overlay_settled
            && app.global_shortcut().is_registered(previous.start)
            && app.global_shortcut().is_registered(previous.stop)
        {
            return Ok(());
        }
    }
    // Release only the combinations owned here. `unregister_all` would also
    // drop the engine shortcut registered by `desktop`.
    if let Some(previous) = previous.as_ref() {
        let _ = app.global_shortcut().unregister(previous.start);
        let _ = app.global_shortcut().unregister(previous.stop);
        if let Some(overlay) = previous.overlay {
            let _ = app.global_shortcut().unregister(overlay);
        }
    }
    *state.registered.lock().map_err(|error| error.to_string())? = None;
    match register(app, &keys) {
        Ok(registered) => {
            let overlay_error = registered.overlay_error.clone();
            let overlay_conflict = registered.overlay_conflict;
            *state.registered.lock().map_err(|error| error.to_string())? = Some(registered);
            // A duplicate with start/stop only warns (settings page shows it);
            // an occupied third-party combination is a real registration error.
            match overlay_error {
                Some(error) if !overlay_conflict => Err(error),
                _ => Ok(()),
            }
        }
        Err(error) => {
            let mut message = error;
            // A failed edit must leave the previous shortcuts usable.
            if let Some(previous) = previous.as_ref() {
                match register(app, &previous.keys) {
                    Ok(registered) => {
                        *state.registered.lock().map_err(|error| error.to_string())? =
                            Some(registered);
                    }
                    Err(restore) => {
                        message.push_str(&format!(
                            "；旧快捷键恢复失败：{restore} / Could not restore previous shortcuts: {restore}"
                        ));
                    }
                }
            }
            Err(message)
        }
    }
}

fn previous_keys(app: &AppHandle) -> Value {
    app.state::<HotkeyState>()
        .registered
        .lock()
        .ok()
        .and_then(|guard| {
            guard.as_ref().map(|registered| {
                json!({
                    "start": registered.keys.start,
                    "stop": registered.keys.stop,
                    "overlay_toggle": registered.keys.overlay,
                })
            })
        })
        .unwrap_or(Value::Null)
}

fn report(app: &AppHandle, error: &str) {
    crate::logs::emit(
        app,
        json!({
            "version": 1,
            "type": "error",
            "timestamp": chrono::Utc::now().to_rfc3339(),
            "code": "HOTKEY_REGISTRATION_FAILED",
            "message": error,
            "recoverable": true,
            "details": {"previous": previous_keys(app)}
        }),
    );
}

pub(crate) fn initialize(app: &AppHandle, settings: &Value) -> Result<(), String> {
    apply(app, settings).inspect_err(|error| report(app, error))
}

#[tauri::command]
pub fn hotkeys_reload(app: AppHandle) -> Result<(), String> {
    let settings = crate::config::load().inspect_err(|error| report(&app, error))?;
    apply(&app, &settings).inspect_err(|error| report(&app, error))
}

pub(crate) fn dispatch(app: &AppHandle, shortcut: &Shortcut) -> bool {
    let action = app
        .state::<HotkeyState>()
        .registered
        .lock()
        .ok()
        .and_then(|registered| {
            let registered = registered.as_ref()?;
            if registered.start == *shortcut {
                Some("start")
            } else if registered.stop == *shortcut {
                Some("stop")
            } else if registered.overlay.as_ref() == Some(shortcut) {
                Some("overlay")
            } else {
                None
            }
        });
    match action {
        Some("overlay") => {
            if let Err(error) = crate::overlay::toggle_from_hotkey(app) {
                crate::logs::record(
                    app,
                    "warning",
                    "overlay",
                    "快捷键切换遮罩失败 / Could not toggle the overlay from the shortcut",
                    serde_json::json!({"error": error}),
                );
            }
            true
        }
        Some(action) => {
            let _ = app.emit("hotkey", json!({"action": action}));
            true
        }
        None => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_and_modifier_combinations_parse() {
        let defaults = configured(&json!({})).unwrap();
        assert_eq!(defaults.start, DEFAULT_START);
        assert_eq!(defaults.stop, DEFAULT_STOP);
        assert_eq!(defaults.overlay.as_deref(), Some(DEFAULT_OVERLAY));
        assert_ne!(
            shortcut(&defaults.start).unwrap(),
            shortcut(&defaults.stop).unwrap()
        );

        let custom = configured(
            &json!({"hotkeys":{"start":"Ctrl+Shift+J","stop":"Alt+F12","overlay_toggle":"Ctrl+Alt+O"}}),
        )
        .unwrap();
        assert_eq!(custom.start, "Ctrl+Shift+J");
        assert_eq!(custom.stop, "Alt+F12");
        assert_eq!(custom.overlay.as_deref(), Some("Ctrl+Alt+O"));
        assert_eq!(
            shortcut(" control + alt + keyj ").unwrap(),
            shortcut("Ctrl+Alt+J").unwrap()
        );
        for combination in [
            "Ctrl+Alt+Shift+J",
            "Alt+F6",
            "Control+Alt+KeyK",
            "CmdOrCtrl+Alt+J",
        ] {
            assert!(shortcut(combination).is_ok(), "{combination}");
        }
    }

    #[test]
    fn invalid_shortcut_strings_are_rejected() {
        for bad in [
            "",
            "Ctrl+",
            "Ctrl",
            "Ctrl+Alt+J+K",
            "J+K",
            "F25",
            "Ctrl+Alt+Unknown",
        ] {
            assert!(
                validate(&json!({"hotkeys":{"start":bad,"stop":"Ctrl+Alt+K"}})).is_err(),
                "start {bad}"
            );
            assert!(
                validate(&json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":bad}})).is_err(),
                "stop {bad}"
            );
            assert!(
                validate(&json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":"Ctrl+Alt+K","overlay_toggle":bad}})).is_err(),
                "overlay {bad}"
            );
        }
        assert!(validate(&json!({"hotkeys":{"start":"Ctrl+Alt+J"}})).is_ok());
        assert!(validate(
            &json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":"Ctrl+Alt+K","overlay_toggle":"Ctrl+Alt+O"}})
        )
        .is_ok());
    }

    #[test]
    fn duplicate_shortcuts_and_the_engine_key_are_rejected() {
        assert!(validate(&json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":"ctrl+alt+j"}})).is_err());
        for (start, stop) in [("F3", "Ctrl+Alt+K"), ("Ctrl+Alt+J", "F3")] {
            assert!(
                validate(
                    &json!({"app":{"engine_hotkey":"F3"},"hotkeys":{"start":start,"stop":stop}})
                )
                .is_err(),
                "{start} / {stop}"
            );
        }
        assert!(validate(
            &json!({"app":{"engine_hotkey":"F3"},"hotkeys":{"start":"Ctrl+Alt+J","stop":"Ctrl+Alt+K"}})
        )
        .is_ok());
    }

    #[test]
    fn duplicate_overlay_shortcut_is_allowed_and_disabled_toggle_is_not_registered() {
        assert!(validate(
            &json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":"Ctrl+Alt+K","overlay_toggle":"ctrl+alt+j"}})
        )
        .is_ok());
        assert!(validate(
            &json!({"hotkeys":{"start":"Ctrl+Alt+J","stop":"Ctrl+Alt+K","overlay_toggle":"Ctrl+Alt+K"}})
        )
        .is_ok());
        let disabled = configured(&json!({"hotkeys":{
            "start":"Ctrl+Alt+J",
            "stop":"Ctrl+Alt+K",
            "overlay_toggle":"Ctrl+Alt+Invented",
            "overlay_toggle_enabled":false
        }}))
        .unwrap();
        assert_eq!(disabled.overlay, None);
        let enabled = configured(&json!({"hotkeys":{
            "start":"Ctrl+Alt+J",
            "stop":"Ctrl+Alt+K",
            "overlay_toggle":"Ctrl+Alt+O"
        }}))
        .unwrap();
        assert_eq!(enabled.overlay.as_deref(), Some("Ctrl+Alt+O"));
    }

    #[test]
    fn migration_fills_missing_or_blank_defaults() {
        let mut settings = json!({});
        migrate(&mut settings);
        assert_eq!(
            settings["hotkeys"],
            json!({
                "start": DEFAULT_START,
                "stop": DEFAULT_STOP,
                "overlay_toggle": DEFAULT_OVERLAY,
                "overlay_toggle_enabled": true
            })
        );
        settings["hotkeys"]["start"] = json!("");
        settings["hotkeys"]["overlay_toggle"] = json!(" ");
        settings["hotkeys"]["overlay_toggle_enabled"] = json!("yes");
        migrate(&mut settings);
        assert_eq!(settings["hotkeys"]["start"], DEFAULT_START);
        assert_eq!(settings["hotkeys"]["overlay_toggle"], DEFAULT_OVERLAY);
        assert_eq!(settings["hotkeys"]["overlay_toggle_enabled"], true);
        let mut malformed = json!({"hotkeys": "Ctrl+Alt+J"});
        migrate(&mut malformed);
        assert!(malformed["hotkeys"].is_object());
        assert_eq!(malformed["hotkeys"]["start"], DEFAULT_START);
        assert_eq!(malformed["hotkeys"]["overlay_toggle"], DEFAULT_OVERLAY);
    }
}
