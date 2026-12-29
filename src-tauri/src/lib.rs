mod child_session;
mod commands;
mod config;
mod account_center;
mod desktop;
mod diagnostic_files;
mod engine;
mod hotkeys;
mod journal;
mod journal_dialog;
mod journal_recognition;
mod journal_shortcut;
mod launcher;
mod launcher_news;
mod logs;
mod overlay;
mod power;
mod refocus;
mod support;
mod support_bundle;
mod update_source;
mod updates;
mod window_focus;
mod window_size;

use engine::EngineSupervisor;
use serde_json::json;
use tauri::{Emitter, Manager};
use tauri_plugin_global_shortcut::ShortcutState;

pub fn maybe_run_child_session_host() -> Option<i32> {
    child_session::maybe_run_cli_host()
}

/// SYSTEM-side launcher used by the desktop-clone host: must run before any
/// Tauri/WebView2 initialisation and before the boot-log marker.
pub fn maybe_run_child_session_launcher() -> Option<i32> {
    child_session::system_launcher::maybe_run_cli_launcher()
}

/// Called as the very first statement of `main()`: writes a process-start marker
/// before any Tauri/WebView2 initialization can fail silently.
pub fn write_child_session_boot_log() {
    child_session::write_child_session_boot_log();
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    child_session::startup_trace("run(): entering");
    let child_webview_dir = child_session::child_webview_data_dir();
    if child_webview_dir.is_none()
        && std::env::args_os()
            .skip(1)
            .any(|arg| arg.to_string_lossy() == child_session::types::ARG_IN_CHILD_SESSION)
    {
        child_session::startup_trace(
            "run(): --in-child-session present but LOCALAPPDATA is unavailable; WebView2 data_directory isolation disabled",
        );
    }
    if let Some(ref dir) = child_webview_dir {
        child_session::startup_trace(&format!(
            "starting in child session; isolated webview dir = {}",
            dir.display()
        ));
        let prev = std::panic::take_hook();
        std::panic::set_hook(Box::new(move |info| {
            child_session::startup_trace(&format!("PANIC: {info}"));
            prev(info);
        }));
    }
    let mut context = tauri::generate_context!();
    let mut window_config_error: Option<String> = None;
    let deferred_main_window = if child_webview_dir.is_some() {
        let cfg = context.config().app.windows.first().cloned();
        if cfg.is_none() {
            let message = "子会话启动失败：tauri 配置中 app.windows 为空，无法创建主窗口";
            child_session::startup_trace(&format!("run(): {message}"));
            window_config_error = Some(message.into());
        }
        for win in &mut context.config_mut().app.windows {
            win.create = false;
        }
        cfg
    } else {
        None
    };
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            // 桌面分身的「窗口管理 → 拉起第五人格本体」会以
            // `--in-child-session --auto-launch-game` 再启动一次本进程；
            // 单实例转发到这里后，让已运行的 IVA 直接走自己的启动链。
            if args
                .iter()
                .any(|arg| arg == child_session::types::ARG_AUTO_LAUNCH_GAME)
            {
                let _ = app.emit("host-launch-game", ());
                logs::record(
                    app,
                    "info",
                    "launcher",
                    "桌面分身请求拉起第五人格 / Clone requested a game launch",
                    json!({}),
                );
            }
            desktop::show_main_window(app);
            logs::record(app, "info", "app.lifecycle", "重复启动，显示已有窗口 / Restoring existing instance", json!({}));
        }))
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    if hotkeys::dispatch(app, shortcut) {
                        return;
                    }
                    let app = app.clone();
                    let supervisor = app.state::<EngineSupervisor>().inner().clone();
                    tauri::async_runtime::spawn(async move {
                        if let Err(error) = supervisor.toggle_engine(app.clone()).await {
                            logs::emit(
                                &app,
                                json!({
                                    "version": 1,
                                    "type": "error",
                                    "timestamp": chrono::Utc::now().to_rfc3339(),
                                    "code": "HOTKEY_FAILED",
                                    "message": error,
                                    "recoverable": true,
                                    "details": {}
                                }),
                            );
                        }
                    });
                })
                .build(),
        )
        .manage(EngineSupervisor::default())
        .manage(hotkeys::HotkeyState::default())
        .manage(journal_recognition::RecognitionState::default())
        .manage(launcher::Launcher::default())
        .manage(power::PowerManager::default())
        .manage(updates::UpdateManager::default())
        .manage(desktop::DesktopSettings::default())
        .manage(window_size::WindowSizeState::default())
        .manage(overlay::OverlayState::default())
        .manage(refocus::RefocusState::default())
        .manage(support::SupportState::default())
        .manage(support_bundle::BundleState::default())
        .invoke_handler(tauri::generate_handler![
            commands::open_project_repository,
            commands::open_release_link,
            launcher::manager::launch_game,
            launcher::manager::check_idv_login_conflict,
            launcher::manager::clear_idv_login_occupancy,
            launcher::manager::open_idv_login_gui,
            account_center::list_login_accounts,
            account_center::select_login_account,
            account_center::clear_login_account_default,
            account_center::rename_login_account,
            account_center::delete_login_account,
            account_center::sync_login_accounts,
            launcher::locate_game,
            launcher::manager::get_launcher_status,
            launcher::manager::set_login_component,
            launcher::manager::configure_login_component,
            launcher::manager::cancel_game_launch,
            launcher::manager::check_login_updates,
            launcher::manager::install_login_update,
            launcher_news::get_game_announcements,
            launcher_news::open_game_announcement,
            desktop::open_logs_directory,
            desktop::open_screenshots_directory,
            desktop::minimize_to_taskbar,
            window_size::reset_window_size,
            journal_dialog::choose_game_executable,
            journal_dialog::support_choose_path,
            journal_dialog::choose_login_component,
            updates::get_update_status,
            updates::check_update,
            updates::download_update,
            updates::cancel_update,
            updates::install_update,
            commands::engine::start_engine,
            commands::engine::stop_engine,
            commands::engine::restart_engine,
            commands::engine::send_engine_command,
            commands::engine::get_engine_snapshot,
            commands::settings::load_settings,
            commands::settings::save_settings,
            support::export_settings,
            support::preview_settings_restore,
            support::restore_settings,
            support_bundle::preview_diagnostics,
            support_bundle::list_diagnostic_sessions,
            support_bundle::discard_diagnostics,
            support_bundle::export_diagnostics,
            commands::settings::append_ui_log,
            commands::settings::set_power_prevention,
            journal::journal_list_packs,
            journal::journal_import_pack,
            journal::journal_read_image,
            journal::journal_open_directory,
            journal::journal_history,
            journal::journal_clear_history,
            journal::journal_export_history,
            journal_recognition::journal_recognize,
            journal_recognition::journal_cancel_recognition,
            journal_recognition::journal_save_feedback,
            journal_dialog::journal_choose_pack_source,
            commands::diagnostics::detect_window,
            commands::diagnostics::task_preflight,
            commands::diagnostics::capture_frame,
            commands::diagnostics::test_template,
            commands::diagnostics::input_test,
            commands::diagnostics::read_debug_frame,
            overlay::overlay_status,
            overlay::overlay_set_mode,
            overlay::overlay_toggle,
            hotkeys::hotkeys_reload,
            child_session::child_session_runtime_info,
            child_session::child_session_check_env,
            child_session::child_session_prepare_env,
            child_session::child_session_status,
            child_session::child_session_start,
            child_session::child_session_show,
            child_session::child_session_hide,
            child_session::child_session_toggle_mute,
            child_session::child_session_set_relative_mouse,
            child_session::child_session_launch_iva,
            child_session::child_session_stop,
            child_session::child_session_create_shortcut,
        ])
        .setup(move |app| {
            if let Some(message) = window_config_error {
                return Err(std::io::Error::other(message).into());
            }
            if let (Some(win_cfg), Some(dir)) = (deferred_main_window, child_webview_dir) {
                child_session::startup_trace(&format!(
                    "setup(): building main WebviewWindow with explicit data_directory={}",
                    dir.display()
                ));
                if let Err(error) = std::fs::create_dir_all(&dir) {
                    let message = format!(
                        "setup(): create_dir_all({}) failed: {error}",
                        dir.display()
                    );
                    child_session::startup_trace(&message);
                    emit_child_webview_failure(app.handle(), &message);
                    return Err(std::io::Error::other(error).into());
                }
                let builder =
                    match tauri::WebviewWindowBuilder::from_config(app.handle(), &win_cfg) {
                        Ok(builder) => builder,
                        Err(error) => {
                            let message = format!(
                                "setup(): WebviewWindowBuilder::from_config failed: {error}"
                            );
                            child_session::startup_trace(&message);
                            emit_child_webview_failure(app.handle(), &message);
                            return Err(std::io::Error::other(error).into());
                        }
                    };
                if let Err(error) = builder.data_directory(dir.clone()).build() {
                    let message = format!(
                        "setup(): main WebviewWindow build failed (data_directory={}): {error}",
                        dir.display()
                    );
                    child_session::startup_trace(&message);
                    emit_child_webview_failure(app.handle(), &message);
                    return Err(std::io::Error::other(error).into());
                }
                child_session::startup_trace("setup(): main WebviewWindow created cleanly");
            }
            logs::prune().map_err(std::io::Error::other)?;
            logs::record(app.handle(), "info", "app.lifecycle", "助手启动 / Assistant starting", json!({"version":env!("CARGO_PKG_VERSION")}));
            // Child-session IVA only: listen on the session-tagged stop pipe.
            // A main-UI stop is forwarded here; on receipt we stop our own
            // engine and exit, so no orphaned child engine keeps sending input.
            if child_session::runtime_info().in_child_session {
                // Bind this IVA to a kill-on-close job so an IVA/host death
                // terminates the whole child tree. If we are already in another
                // job the bind degrades to a stop-pipe + watchdog fallback.
                match child_session::lifecycle::bind_self_to_kill_job() {
                    Ok(outcome) => child_session::startup_trace(&format!(
                        "job bind: in_job={} assigned={} path={} detail={}",
                        outcome.in_job, outcome.assigned, outcome.path, outcome.detail
                    )),
                    Err(error) => {
                        child_session::startup_trace(&format!("bind_self_to_kill_job failed: {error}"));
                    }
                }
                let app_handle = app.handle().clone();
                let supervisor = app.state::<EngineSupervisor>().inner().clone();
                let sid = child_session::runtime_info().session_id;
                let _ = child_session::lifecycle::spawn_stop_server(
                    sid,
                    Box::new(move |request| {
                        let app_handle = app_handle.clone();
                        let supervisor = supervisor.clone();
                        child_session::startup_trace(&format!(
                            "child stop server received request source={} pid={}",
                            request.source, request.pid
                        ));
                        tauri::async_runtime::spawn(async move {
                            let _ = supervisor.stop_and_notify(&app_handle).await;
                            app_handle.exit(0);
                        });
                    }),
                );
            }
            let settings = config::load().map_err(std::io::Error::other)?;
            window_size::restore(app.handle()).map_err(std::io::Error::other)?;
            launcher::manager::start_monitor(app.handle().clone());
            let maps_app = app.handle().clone();
            tauri::async_runtime::spawn_blocking(move || { let _ = journal::ensure_builtins(&maps_app); });
            journal_recognition::prewarm(app.handle().clone());
            if let Err(error) = desktop::initialize(app.handle(), &settings) {
                logs::emit(app.handle(), json!({"version":1,"type":"error","timestamp":chrono::Utc::now().to_rfc3339(),"code":"DESKTOP_SETTINGS_FAILED","message":error,"recoverable":true,"details":{}}));
            }
            if let Err(error) = journal_shortcut::start(app.handle().clone(), &settings) {
                logs::emit(app.handle(), json!({"version":1,"type":"error","timestamp":chrono::Utc::now().to_rfc3339(),"code":"RECOGNITION_SHORTCUT_FAILED","message":error,"recoverable":true,"details":{}}));
            }
            if let Err(error) = overlay::initialize(app.handle(), &settings) {
                logs::emit(app.handle(), json!({"version":1,"type":"error","timestamp":chrono::Utc::now().to_rfc3339(),"code":"OVERLAY_INIT_FAILED","message":error,"recoverable":true,"details":{}}));
            }
            if let Err(error) = refocus::initialize(app.handle(), &settings) {
                logs::emit(app.handle(), json!({"version":1,"type":"error","timestamp":chrono::Utc::now().to_rfc3339(),"code":"REFOCUS_INIT_FAILED","message":error,"recoverable":true,"details":{}}));
            }
            // Registration failures are reported by the module with the
            // shortcuts that remain active; startup continues without them.
            let _ = hotkeys::initialize(app.handle(), &settings);
            let system = settings["app"]["prevent_system_sleep"]
                .as_bool()
                .unwrap_or(false);
            let display = settings["app"]["prevent_display_sleep"]
                .as_bool()
                .unwrap_or(false);
            app.state::<power::PowerManager>()
                .apply(system, display)
                .map_err(std::io::Error::other)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::Resized(_)) {
                window_size::resized(window);
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                if !window.app_handle().state::<launcher::Launcher>().update_busy() {
                    desktop::quit(window.app_handle());
                }
            }
        })
        .run(context)
        .expect("error while running Identity V Assistant");
}

/// Surface child-session WebView2 failures in the normal app log, so the host
/// state / diagnostics can show why the child window never appeared.
fn emit_child_webview_failure(app: &tauri::AppHandle, message: &str) {
    logs::emit(
        app,
        json!({
            "version": 1,
            "type": "error",
            "timestamp": chrono::Utc::now().to_rfc3339(),
            "code": "CHILD_SESSION_WEBVIEW_FAILED",
            "message": message,
            "recoverable": true,
            "details": {}
        }),
    );
}

