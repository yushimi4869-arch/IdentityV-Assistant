pub mod env;
#[cfg(windows)]
pub mod host;
pub mod lifecycle;
#[cfg(windows)]
pub mod pointer_registry;
#[cfg(windows)]
mod rdp_com;
pub mod session_launch;
pub mod state_file;
pub mod system_launcher;
pub mod types;

use std::sync::OnceLock;
use types::{
    normalize_auto_start_mode, parse_host_cli_args, settings_from_value, ChildSessionEnvReport,
    ChildSessionHostState, ChildSessionSettings, RuntimeSessionInfo, ARG_AUTO_LAUNCH_GAME,
    ARG_AUTO_START_JOURNAL, ARG_AUTO_START_QUEUE, ARG_CHILD_SESSION_HOST,
    ARG_DEFAULT_INPUT_LOCKED, ARG_DEFAULT_INPUT_UNLOCKED, ARG_IN_CHILD_SESSION, ARG_START_MUTED,
    ARG_START_UNMUTED, AUTO_START_JOURNAL, AUTO_START_QUEUE,
};

pub use types::migrate;

static RUNTIME_INFO: OnceLock<RuntimeSessionInfo> = OnceLock::new();

pub fn runtime_info() -> RuntimeSessionInfo {
    RUNTIME_INFO
        .get_or_init(env::detect_runtime_session)
        .clone()
}

pub fn child_webview_data_dir_from(
    in_child_session: bool,
    local_app_data: Option<&std::ffi::OsStr>,
) -> Option<std::path::PathBuf> {
    if !in_child_session {
        return None;
    }
    let root = local_app_data?;
    Some(
        std::path::PathBuf::from(root)
            .join("IdentityV-Assistant")
            .join("webview-child-session"),
    )
}

pub fn child_webview_data_dir() -> Option<std::path::PathBuf> {
    child_webview_data_dir_from(
        runtime_info().in_child_session,
        std::env::var_os("LOCALAPPDATA").as_deref(),
    )
}

pub fn overlay_webview_data_dir() -> Option<std::path::PathBuf> {
    child_webview_data_dir()
}

/// Append one line to `child_session_host.log` (host + launch diagnostics).
pub fn host_log(line: &str) {
    use std::io::Write;
    let Some(root) = std::env::var_os("LOCALAPPDATA") else {
        return;
    };
    let dir = std::path::PathBuf::from(root).join("IdentityV-Assistant");
    if std::fs::create_dir_all(&dir).is_err() {
        return;
    }
    let path = dir.join("child_session_host.log");
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    {
        let _ = writeln!(file, "[{}] {}", chrono::Utc::now().to_rfc3339(), line);
    }
}

fn trace_requested() -> bool {
    runtime_info().in_child_session
        || std::env::args_os()
            .skip(1)
            .any(|arg| arg.to_string_lossy() == ARG_IN_CHILD_SESSION)
}

/// Append one line to `child_session_startup.log` when this process is (or was
/// asked to be) a child-session instance. Falls back to `%TEMP%` so a trace
/// still exists when `LOCALAPPDATA` is missing from the launched environment.
pub fn startup_trace(line: &str) {
    if !trace_requested() {
        return;
    }
    use std::io::Write;
    let text = format!(
        "[{} pid={} sid={}] {}\n",
        chrono::Utc::now().to_rfc3339(),
        std::process::id(),
        runtime_info().session_id,
        line
    );
    let mut targets = Vec::new();
    if let Some(root) = std::env::var_os("LOCALAPPDATA") {
        targets.push(
            std::path::PathBuf::from(root)
                .join("IdentityV-Assistant")
                .join("child_session_startup.log"),
        );
    }
    targets.push(std::env::temp_dir().join("iva-child-startup.log"));
    for path in targets {
        if let Some(dir) = path.parent() {
            if std::fs::create_dir_all(dir).is_err() {
                continue;
            }
        }
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
        {
            if file.write_all(text.as_bytes()).is_ok() {
                return;
            }
        }
    }
}

/// Earliest possible "this process exists" marker. Called from `main()` before
/// Tauri/WebView2 initialize, so a child-session launch that dies during window
/// creation still leaves evidence behind.
pub fn write_child_session_boot_log() {
    use std::io::Write;
    let runtime = env::detect_runtime_session();
    let args: Vec<String> = std::env::args_os()
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect();
    let exe = std::env::current_exe()
        .map(|path| path.to_string_lossy().into_owned())
        .unwrap_or_else(|error| format!("<unavailable: {error}>"));
    let has = |name: &str| std::env::var_os(name).is_some();
    let line = format!(
        "[{}] pid={} session_id={} in_child_session={} LOCALAPPDATA={} APPDATA={} USERPROFILE={} exe={} args={:?}",
        chrono::Utc::now().to_rfc3339(),
        std::process::id(),
        runtime.session_id,
        runtime.in_child_session,
        has("LOCALAPPDATA"),
        has("APPDATA"),
        has("USERPROFILE"),
        exe,
        args
    );
    let mut targets = Vec::new();
    if let Some(root) = std::env::var_os("LOCALAPPDATA") {
        targets.push(
            std::path::PathBuf::from(root)
                .join("IdentityV-Assistant")
                .join("child_session_boot.log"),
        );
    }
    targets.push(std::env::temp_dir().join("iva-child-boot.log"));
    for path in targets {
        if let Some(dir) = path.parent() {
            if std::fs::create_dir_all(dir).is_err() {
                continue;
            }
        }
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
        {
            if writeln!(file, "{line}").is_ok() {
                return;
            }
        }
    }
}

/// If launched with `--child-session-host`, run the lightweight native RDP host
/// window directly (bypassing Tauri single-instance and WebView2) and return exit code.
pub fn maybe_run_cli_host() -> Option<i32> {
    let defaults = crate::config::load()
        .map(|v| settings_from_value(&v))
        .unwrap_or_default();
    let opts = parse_host_cli_args(std::env::args().skip(1), &defaults)?;
    #[cfg(windows)]
    {
        Some(host::run_host_window(opts))
    }
    #[cfg(not(windows))]
    {
        let _ = opts;
        Some(1)
    }
}

#[tauri::command]
pub fn child_session_runtime_info() -> RuntimeSessionInfo {
    runtime_info()
}

#[tauri::command]
pub async fn child_session_check_env() -> Result<ChildSessionEnvReport, String> {
    let in_child = runtime_info().in_child_session;
    tauri::async_runtime::spawn_blocking(move || env::check_environment(in_child))
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn child_session_prepare_env() -> Result<ChildSessionEnvReport, String> {
    let in_child = runtime_info().in_child_session;
    tauri::async_runtime::spawn_blocking(move || {
        env::prepare_environment()?;
        Ok(env::check_environment(in_child))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn child_session_status() -> Result<ChildSessionHostState, String> {
    tauri::async_runtime::spawn_blocking(state_file::read_live_state)
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn child_session_start(
    app: tauri::AppHandle,
    options: Option<ChildSessionSettings>,
) -> Result<ChildSessionHostState, String> {
    if runtime_info().in_child_session {
        return Err("当前已运行在桌面分身会话内，不支持嵌套再开分身".into());
    }
    let cfg = match options {
        Some(o) => o,
        None => crate::config::load()
            .map(|v| settings_from_value(&v))
            .unwrap_or_default(),
    };
    let report = tauri::async_runtime::spawn_blocking(|| {
        let report = env::check_environment(false);
        if report.items.iter().any(|i| i.status == "error") {
            let reason = report
                .items
                .iter()
                .find(|i| i.status == "error")
                .map(|i| i.detail_zh.clone())
                .unwrap_or_else(|| "环境检查未通过".into());
            return Err(reason);
        }
        if report.can_auto_fix {
            env::prepare_environment()?;
        }
        Ok(env::check_environment(false))
    })
    .await
    .map_err(|e| e.to_string())??;
    if !report.ready {
        return Err("系统分身环境未就绪，请先查看环境体检结果".into());
    }

    #[cfg(windows)]
    {
        if host::find_host_window().is_some() {
            host::post_host_command(host::WM_APP_CMD_SHOW)?;
            return Ok(state_file::read_live_state());
        }
        let exe = std::env::current_exe().map_err(|e| format!("无法获取助手路径：{e}"))?;
        let mut cmd = std::process::Command::new(&exe);
        cmd.arg(ARG_CHILD_SESSION_HOST);
        if cfg.auto_launch_game {
            cmd.arg(ARG_AUTO_LAUNCH_GAME);
        }
        let auto_mode =
            normalize_auto_start_mode(Some(cfg.auto_start_mode.as_str()), cfg.auto_start_journal);
        match auto_mode.as_str() {
            AUTO_START_QUEUE => {
                cmd.arg(ARG_AUTO_START_QUEUE);
            }
            AUTO_START_JOURNAL => {
                cmd.arg(ARG_AUTO_START_JOURNAL);
            }
            _ => {}
        }
        cmd.arg(if cfg.start_muted {
            ARG_START_MUTED
        } else {
            ARG_START_UNMUTED
        });
        cmd.arg(if cfg.default_input_locked {
            ARG_DEFAULT_INPUT_LOCKED
        } else {
            ARG_DEFAULT_INPUT_UNLOCKED
        });
        cmd.spawn()
            .map_err(|e| format!("启动桌面分身窗口进程失败：{e}"))?;
        crate::logs::record(
            &app,
            "info",
            "child_session",
            "已启动桌面分身预览窗 / Started child session host",
            serde_json::json!({
                "auto_launch_game": cfg.auto_launch_game,
                "auto_start_journal": auto_mode != "off",
                "auto_start_mode": auto_mode,
                "start_muted": cfg.start_muted,
                "default_input_locked": cfg.default_input_locked,
            }),
        );
        std::thread::sleep(std::time::Duration::from_millis(200));
        Ok(state_file::read_live_state())
    }
    #[cfg(not(windows))]
    {
        let _ = (app, cfg);
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub fn child_session_show() -> Result<(), String> {
    #[cfg(windows)]
    {
        host::post_host_command(host::WM_APP_CMD_SHOW)
    }
    #[cfg(not(windows))]
    {
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub fn child_session_hide() -> Result<(), String> {
    #[cfg(windows)]
    {
        host::post_host_command(host::WM_APP_CMD_HIDE)
    }
    #[cfg(not(windows))]
    {
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub fn child_session_set_relative_mouse(enabled: bool) -> Result<(), String> {
    #[cfg(windows)]
    {
        host::post_host_relative_mouse(enabled)
    }
    #[cfg(not(windows))]
    {
        let _ = enabled;
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub fn child_session_toggle_mute() -> Result<(), String> {
    #[cfg(windows)]
    {
        host::post_host_command(host::WM_APP_CMD_TOGGLE_MUTE)
    }
    #[cfg(not(windows))]
    {
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub async fn child_session_launch_iva() -> Result<(), String> {
    #[cfg(windows)]
    {
        if host::find_host_window().is_some() {
            return host::post_host_command(host::WM_APP_CMD_LAUNCH_IVA);
        }
        tauri::async_runtime::spawn_blocking(|| {
            let sid = env::active_child_session_id().ok_or("当前没有运行中的桌面分身会话")?;
            let exe = std::env::current_exe().map_err(|e| e.to_string())?;
            session_launch::launch_in_session(sid, &exe, types::ARG_IN_CHILD_SESSION)
        })
        .await
        .map_err(|e| e.to_string())?
    }
    #[cfg(not(windows))]
    {
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub async fn child_session_stop(app: tauri::AppHandle) -> Result<(), String> {
    #[cfg(windows)]
    {
        if host::find_host_window().is_some() {
            host::post_host_command(host::WM_APP_CMD_LOGOFF)?;
            crate::logs::record(
                &app,
                "info",
                "child_session",
                "已请求注销桌面分身 / Requested child session logoff",
                serde_json::json!({}),
            );
            return Ok(());
        }
        tauri::async_runtime::spawn_blocking(|| {
            if let Some(sid) = env::active_child_session_id() {
                session_launch::logoff_child_session(sid)?;
            }
            state_file::clear_state();
            Ok(())
        })
        .await
        .map_err(|e| e.to_string())?
    }
    #[cfg(not(windows))]
    {
        let _ = app;
        Err("桌面分身仅支持 Windows".into())
    }
}

#[tauri::command]
pub async fn child_session_create_shortcut() -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let exe = std::env::current_exe().map_err(|e| format!("无法获取助手路径：{e}"))?;
        session_launch::create_desktop_shortcut(&exe, ARG_CHILD_SESSION_HOST)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[cfg(test)]
mod tests {
    use super::types::*;
    use serde_json::json;

    #[test]
    fn migrate_sets_safe_child_session_defaults_and_preserves_explicit() {
        let mut settings = json!({});
        migrate(&mut settings);
        assert_eq!(
            settings["child_session"],
            json!({
                "auto_launch_game": false,
                "auto_start_journal": false,
                "auto_start_mode": "off",
                "start_muted": true,
                "default_input_locked": true,
                "suppress_gameviewer": true,
                "launch_via_wts": false,
            })
        );
        let mut legacy = json!({"child_session": {"auto_start_journal": true}});
        migrate(&mut legacy);
        assert_eq!(legacy["child_session"]["auto_start_mode"], json!("journal"));
        assert_eq!(legacy["child_session"]["auto_start_journal"], json!(true));
        let mut queue_cfg = json!({"child_session": {"auto_start_mode": "queue", "auto_start_journal": false}});
        migrate(&mut queue_cfg);
        assert_eq!(queue_cfg["child_session"]["auto_start_mode"], json!("queue"));
        assert_eq!(queue_cfg["child_session"]["auto_start_journal"], json!(true));
        settings["child_session"]["auto_launch_game"] = json!(true);
        settings["child_session"]["start_muted"] = json!(false);
        migrate(&mut settings);
        assert_eq!(settings["child_session"]["auto_launch_game"], json!(true));
        assert_eq!(settings["child_session"]["start_muted"], json!(false));

        settings["child_session"]["start_muted"] = json!("yes");
        migrate(&mut settings);
        assert_eq!(settings["child_session"]["start_muted"], json!(true));
    }

    #[test]
    fn parse_host_cli_args_inherits_defaults_and_respects_overrides() {
        let defaults = ChildSessionSettings {
            auto_launch_game: true,
            auto_start_journal: false,
            auto_start_mode: AUTO_START_OFF.into(),
            start_muted: true,
            default_input_locked: true,
            suppress_gameviewer: false,
            launch_via_wts: false,
        };
        assert_eq!(parse_host_cli_args(["--in-child-session"], &defaults), None);
        let opts = parse_host_cli_args(
            [
                ARG_CHILD_SESSION_HOST,
                ARG_AUTO_START_JOURNAL,
                ARG_START_UNMUTED,
                ARG_DEFAULT_INPUT_UNLOCKED,
            ],
            &defaults,
        )
        .unwrap();
        assert!(opts.auto_launch_game);
        assert!(opts.auto_start_journal);
        assert_eq!(opts.auto_start_mode, AUTO_START_JOURNAL);
        assert!(!opts.start_muted);
        assert!(!opts.default_input_locked);
        assert!(!opts.suppress_gameviewer);
        let opts_q = parse_host_cli_args(
            [ARG_CHILD_SESSION_HOST, ARG_AUTO_START_QUEUE],
            &defaults,
        )
        .unwrap();
        assert!(opts_q.auto_start_journal);
        assert_eq!(opts_q.auto_start_mode, AUTO_START_QUEUE);
    }

    #[test]
    fn child_iva_args_round_trip_cleanly() {
        let raw = build_child_iva_args(true, false);
        let parsed = parse_child_cli_flags(raw.split_whitespace());
        assert_eq!(parsed, (true, true, false));
        let raw_both = build_child_iva_args(true, true);
        assert_eq!(
            parse_child_cli_flags(raw_both.split_whitespace()),
            (true, true, true)
        );
        let raw_queue = build_child_iva_args_for_mode(true, AUTO_START_QUEUE);
        assert_eq!(
            parse_child_cli_flags_with_mode(raw_queue.split_whitespace()),
            (true, true, true, AUTO_START_QUEUE.into())
        );
    }

    #[test]
    fn child_session_uses_isolated_webview_data_dir() {
        let base = std::ffi::OsStr::new(r"C:\Users\Test\AppData\Local");
        assert_eq!(super::child_webview_data_dir_from(false, Some(base)), None);
        let dir = super::child_webview_data_dir_from(true, Some(base)).expect("child dir");
        assert!(dir
            .ends_with(std::path::Path::new("IdentityV-Assistant").join("webview-child-session")));
    }
}

