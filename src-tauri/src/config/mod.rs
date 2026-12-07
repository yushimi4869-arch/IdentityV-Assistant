use std::{env, fs, io::Write, path::PathBuf};

use serde_json::{json, Value};

const DEFAULT_SETTINGS: &str = include_str!("../../../config/default.json");
const APP_DIRECTORY: &str = "IdentityV-Assistant";
const SETTINGS_FILE: &str = "config.json";

fn local_data_root() -> Result<PathBuf, String> {
    if let Some(path) = env::var_os("LOCALAPPDATA") {
        return Ok(PathBuf::from(path));
    }
    if let Some(path) = env::var_os("XDG_DATA_HOME") {
        return Ok(PathBuf::from(path));
    }
    env::var_os("HOME")
        .map(|path| PathBuf::from(path).join(".local/share"))
        .ok_or_else(|| "Unable to locate the local application data directory".into())
}

fn user_path_from(root: PathBuf) -> PathBuf {
    root.join(APP_DIRECTORY).join(SETTINGS_FILE)
}

pub fn user_path() -> Result<PathBuf, String> {
    local_data_root().map(user_path_from)
}

fn ensure_user_config() -> Result<PathBuf, String> {
    let path = user_path()?;
    if path.is_file() {
        return Ok(path);
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    fs::write(&path, format!("{}\n", DEFAULT_SETTINGS.trim_end()))
        .map_err(|error| format!("Unable to write {}: {error}", path.display()))?;
    Ok(path)
}

pub fn load() -> Result<Value, String> {
    let path = ensure_user_config()?;
    let text = fs::read_to_string(&path)
        .map_err(|error| format!("Unable to read {}: {error}", path.display()))?;
    let mut settings: Value = serde_json::from_str(&text)
        .map_err(|error| format!("Invalid configuration in {}: {error}", path.display()))?;
    if migrate(&mut settings) {
        save(&settings)?;
    }
    Ok(settings)
}

fn migrate(settings: &mut Value) -> bool {
    let before = settings.clone();
    crate::hotkeys::migrate(settings);
    crate::journal_shortcut::migrate(settings);
    if let Some(app) = settings.get_mut("app").and_then(Value::as_object_mut) {
        app.remove("check_component_updates_on_launch");
        if !app
            .get("check_updates_on_start")
            .is_some_and(Value::is_boolean)
        {
            app.insert("check_updates_on_start".into(), Value::Bool(true));
        }
        if !app
            .get("update_source")
            .and_then(Value::as_str)
            .is_some_and(|value| ["direct", "proxy", "ghfast", "ghproxy_net"].contains(&value))
        {
            app.insert("update_source".into(), json!("direct"));
        }
        if !app.get("update_prereleases").is_some_and(Value::is_boolean) {
            app.insert("update_prereleases".into(), Value::Bool(false));
        }
    }
    if let Some(engine) = settings.get_mut("engine").and_then(Value::as_object_mut) {
        engine.remove("dry_run");
        engine.remove("mock_step_delay_seconds");
    }
    if let Some(window) = settings
        .get_mut("game_window")
        .and_then(Value::as_object_mut)
    {
        for key in ["background_mode", "restore_after_task"] {
            window.remove(key);
        }
        for (key, allowed, default) in [
            (
                "resolution",
                &["2560x1440", "1920x1080", "1600x900", "1280x720"][..],
                "1600x900",
            ),
            (
                "position",
                &[
                    "center",
                    "unrestricted",
                    "top_left",
                    "top_right",
                    "bottom_left",
                    "bottom_right",
                ][..],
                "top_right",
            ),
        ] {
            if !window
                .get(key)
                .and_then(Value::as_str)
                .is_some_and(|value| allowed.contains(&value))
            {
                window.insert(key.to_owned(), Value::from(default));
            }
        }
        // Shell-only refocus keys; the engine ignores them.
        if !window
            .get("refocus_game_when_running")
            .is_some_and(Value::is_boolean)
        {
            window.insert("refocus_game_when_running".into(), Value::Bool(true));
        }
        if !window
            .get("refocus_grace_sec")
            .and_then(Value::as_f64)
            .is_some_and(|value| value.is_finite() && value >= 0.0)
        {
            window.insert("refocus_grace_sec".into(), json!(1.0));
        }
        if !window
            .get("refocus_cooldown_sec")
            .and_then(Value::as_f64)
            .is_some_and(|value| value.is_finite() && value >= 0.0)
        {
            window.insert("refocus_cooldown_sec".into(), json!(3.0));
        }
        if !window
            .get("refocus_max_per_min")
            .and_then(Value::as_u64)
            .is_some()
        {
            window.insert("refocus_max_per_min".into(), json!(10));
        }
        if !window
            .get("refocus_respect_user_switch")
            .is_some_and(Value::is_boolean)
        {
            window.insert("refocus_respect_user_switch".into(), Value::Bool(true));
        }
    }
    if let Some(root) = settings.as_object_mut() {
        let overlay = root
            .entry("overlay")
            .or_insert_with(|| json!({"mode": "sidebar"}));
        let valid = overlay
            .get("mode")
            .and_then(Value::as_str)
            .is_some_and(|value| ["off", "sidebar", "corner"].contains(&value));
        if !valid {
            if !overlay.is_object() {
                *overlay = json!({});
            }
            overlay["mode"] = Value::from("sidebar");
        }
        if !overlay.get("always_on_top").is_some_and(Value::is_boolean) {
            overlay["always_on_top"] = Value::Bool(true);
        }
        if !overlay
            .get("reassert_sec")
            .and_then(Value::as_f64)
            .is_some_and(|value| value.is_finite() && value >= 0.0)
        {
            overlay["reassert_sec"] = json!(1.0);
        }
        if !overlay.get("interactive").is_some_and(Value::is_boolean) {
            overlay["interactive"] = Value::Bool(false);
        }
        let tasks = root
            .entry("tasks")
            .or_insert_with(|| json!({"enabled": ["login_lobby"]}));
        if let Some(enabled) = tasks.get_mut("enabled").and_then(Value::as_array_mut) {
            for id in enabled {
                if id.as_str() == Some("home_book") {
                    *id = Value::from("blackjack");
                }
            }
        }
    }
    *settings != before
}

pub fn active_path() -> Result<PathBuf, String> {
    ensure_user_config()
}

pub fn save(settings: &Value) -> Result<(), String> {
    if !settings.is_object() {
        return Err("Settings must be a JSON object".into());
    }
    let path = user_path()?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
    }
    let text = serde_json::to_string_pretty(settings).map_err(|error| error.to_string())?;
    let parent = path.parent().ok_or("Configuration parent is missing")?;
    let mut temporary = tempfile::NamedTempFile::new_in(parent).map_err(|e| e.to_string())?;
    writeln!(temporary, "{text}").map_err(|e| e.to_string())?;
    temporary.as_file().sync_all().map_err(|e| e.to_string())?;
    temporary
        .persist(&path)
        .map_err(|e| format!("Unable to replace {}: {e}", path.display()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn migrates_update_preferences_and_preserves_disabled_startup_check() {
        let mut settings = json!({"app": {"check_updates_on_start": false, "check_component_updates_on_launch": false, "update_source": "ghfast"}});
        migrate(&mut settings);
        assert_eq!(settings["app"]["check_updates_on_start"], false);
        assert_eq!(settings["app"]["update_source"], "ghfast");
        settings["app"]["update_source"] = json!("auto");
        migrate(&mut settings);
        assert_eq!(settings["app"]["update_source"], "direct");
        assert!(settings["app"]
            .get("check_component_updates_on_launch")
            .is_none());
        settings["app"] = json!({"update_source": "unknown"});
        migrate(&mut settings);
        assert_eq!(settings["app"]["check_updates_on_start"], true);
        assert_eq!(settings["app"]["update_source"], "direct");
    }

    #[test]
    fn bundled_default_configuration_is_valid_json() {
        let settings: Value = serde_json::from_str(DEFAULT_SETTINGS).expect("default config");
        assert!(settings.get("engine").is_some());
    }

    #[test]
    fn missing_floor_shortcut_preserves_occupied_user_keys() {
        for (engine, recognition, floor) in [
            ("F3", "P", "F6"),
            ("F6", "P", "L"),
            ("F6", "L", "F7"),
            ("F3", "F6", "L"),
            ("Ctrl+F6", "P", "F6"),
        ] {
            let mut settings =
                json!({"app":{"engine_hotkey":engine,"recognition_hotkey":recognition}});
            migrate(&mut settings);
            assert_eq!(settings["app"]["engine_hotkey"], engine);
            assert_eq!(settings["app"]["recognition_hotkey"], recognition);
            assert_eq!(settings["app"]["floor_hotkey"], floor);
            assert!(crate::journal_shortcut::validate(&settings).is_ok());
            assert!(!migrate(&mut settings));
        }
        let mut explicit =
            json!({"app":{"engine_hotkey":"F6","recognition_hotkey":"P","floor_hotkey":"L"}});
        migrate(&mut explicit);
        assert_eq!(explicit["app"]["floor_hotkey"], "L");
        explicit["app"]["floor_hotkey"] = json!("F6");
        migrate(&mut explicit);
        assert_eq!(explicit["app"]["floor_hotkey"], "F6");
        assert!(crate::journal_shortcut::validate(&explicit).is_err());
    }

    #[test]
    fn preview_updates_default_off_and_preserve_explicit_choice() {
        let mut settings = json!({"app": {}});
        migrate(&mut settings);
        assert_eq!(settings["app"]["update_prereleases"], false);
        settings["app"]["update_prereleases"] = json!(true);
        migrate(&mut settings);
        assert_eq!(settings["app"]["update_prereleases"], true);
        settings["app"]["update_prereleases"] = json!("yes");
        migrate(&mut settings);
        assert_eq!(settings["app"]["update_prereleases"], false);
    }

    #[test]
    fn settings_path_uses_named_local_application_directory() {
        let path = user_path_from(PathBuf::from("local-data"));
        assert_eq!(
            path,
            PathBuf::from("local-data/IdentityV-Assistant/config.json")
        );
    }

    #[test]
    fn migrates_old_task_and_window_settings() {
        let mut settings = json!({"engine": {"dry_run": true}, "game_window": {"resolution": "1600x900"}, "tasks": {"enabled": ["home_book"]}});
        assert!(migrate(&mut settings));
        assert_eq!(settings["tasks"]["enabled"], json!(["blackjack"]));
        assert!(settings["engine"].get("dry_run").is_none());
        assert_eq!(settings["game_window"]["resolution"], "1600x900");
        assert_eq!(settings["game_window"]["position"], "top_right");
        assert!(!migrate(&mut settings));
    }

    #[test]
    fn migrates_global_hotkey_defaults_without_touching_explicit_values() {
        let mut settings = json!({});
        assert!(migrate(&mut settings));
        assert_eq!(
            settings["hotkeys"],
            json!({
                "start": crate::hotkeys::DEFAULT_START,
                "stop": crate::hotkeys::DEFAULT_STOP,
                "overlay_toggle": crate::hotkeys::DEFAULT_OVERLAY,
                "overlay_toggle_enabled": true
            })
        );
        assert!(!migrate(&mut settings));
        settings["hotkeys"]["start"] = json!("Ctrl+Shift+J");
        migrate(&mut settings);
        assert_eq!(settings["hotkeys"]["start"], "Ctrl+Shift+J");
        settings["hotkeys"]["stop"] = json!("");
        migrate(&mut settings);
        assert_eq!(settings["hotkeys"]["stop"], crate::hotkeys::DEFAULT_STOP);
        settings["hotkeys"]["overlay_toggle"] = json!("");
        migrate(&mut settings);
        assert_eq!(
            settings["hotkeys"]["overlay_toggle"],
            crate::hotkeys::DEFAULT_OVERLAY
        );
    }

    #[test]
    fn migrates_overlay_mode_with_sidebar_default() {
        let mut settings = json!({});
        assert!(migrate(&mut settings));
        assert_eq!(settings["overlay"]["mode"], json!("sidebar"));
        assert_eq!(settings["overlay"]["always_on_top"], json!(true));
        assert_eq!(settings["overlay"]["reassert_sec"], json!(1.0));
        assert_eq!(settings["overlay"]["interactive"], json!(false));
        assert!(!migrate(&mut settings));
        let mut invalid = json!({"overlay": {"mode": "floating"}});
        assert!(migrate(&mut invalid));
        assert_eq!(invalid["overlay"]["mode"], json!("sidebar"));
        let mut corner = json!({"overlay": {"mode": "corner", "always_on_top": false, "reassert_sec": 0.0, "interactive": true}});
        migrate(&mut corner);
        assert_eq!(corner["overlay"]["mode"], json!("corner"));
        assert_eq!(corner["overlay"]["always_on_top"], json!(false));
        assert_eq!(corner["overlay"]["reassert_sec"], json!(0.0));
        assert_eq!(corner["overlay"]["interactive"], json!(true));
    }

    #[test]
    fn migrates_refocus_defaults_and_preserves_explicit_values() {
        let mut settings = json!({"game_window": {}});
        assert!(migrate(&mut settings));
        assert_eq!(settings["game_window"]["refocus_game_when_running"], json!(true));
        assert_eq!(settings["game_window"]["refocus_grace_sec"], json!(1.0));
        assert_eq!(settings["game_window"]["refocus_cooldown_sec"], json!(3.0));
        assert_eq!(settings["game_window"]["refocus_max_per_min"], json!(10));
        assert_eq!(settings["game_window"]["refocus_respect_user_switch"], json!(true));
        assert!(!migrate(&mut settings));
        settings["game_window"]["refocus_game_when_running"] = json!(false);
        settings["game_window"]["refocus_grace_sec"] = json!(2.5);
        settings["game_window"]["refocus_max_per_min"] = json!(4);
        migrate(&mut settings);
        assert_eq!(settings["game_window"]["refocus_game_when_running"], json!(false));
        assert_eq!(settings["game_window"]["refocus_grace_sec"], json!(2.5));
        assert_eq!(settings["game_window"]["refocus_max_per_min"], json!(4));
        settings["game_window"]["refocus_grace_sec"] = json!("slow");
        migrate(&mut settings);
        assert_eq!(settings["game_window"]["refocus_grace_sec"], json!(1.0));
    }

    #[test]
    fn preserves_valid_window_preferences_and_replaces_obsolete_values() {
        let mut settings =
            json!({"game_window": {"resolution": "2560x1440", "position": "unrestricted"}});
        migrate(&mut settings);
        assert_eq!(settings["game_window"]["resolution"], "2560x1440");
        assert_eq!(settings["game_window"]["position"], "unrestricted");
        settings["game_window"]["resolution"] = json!("old");
        settings["game_window"]["position"] = json!(null);
        migrate(&mut settings);
        assert_eq!(settings["game_window"]["resolution"], "1600x900");
        assert_eq!(settings["game_window"]["position"], "top_right");
    }
}
