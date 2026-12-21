use serde_json::Value;
use tauri::{AppHandle, State};

use crate::child_session::{env, lifecycle, session_launch};
use crate::engine::{EngineSnapshot, EngineSupervisor};

/// Forward a main-UI stop to the child-session IVA over the session-tagged
/// stop pipe. Failure is logged, never thrown back to the user.
async fn notify_child_session_stop(app: &AppHandle, source: &str) {
    let Some(sid) = env::active_child_session_id() else {
        return;
    };
    let child_pid = session_launch::find_process_in_session(sid, "identityv-assistant.exe")
        .unwrap_or(0);
    let outcome = lifecycle::notify_child_stop(sid, child_pid, source);
    crate::logs::record(
        app,
        if outcome.delivered { "info" } else { "debug" },
        "engine.lifecycle",
        "停止已传播到子会话 IVA / Stop propagated to child IVA",
        serde_json::json!({
            "session_id": sid,
            "child_iva_pid": child_pid,
            "delivered": outcome.delivered,
            "detail": outcome.detail,
            "source": source,
        }),
    );
}

#[tauri::command]
pub async fn start_engine(
    app: AppHandle,
    supervisor: State<'_, EngineSupervisor>,
) -> Result<(), String> {
    supervisor.start(app).await
}

#[tauri::command]
pub async fn stop_engine(
    app: AppHandle,
    supervisor: State<'_, EngineSupervisor>,
) -> Result<(), String> {
    let result = supervisor.stop_and_notify(&app).await;
    notify_child_session_stop(&app, "ui").await;
    result
}

#[tauri::command]
pub async fn restart_engine(
    app: AppHandle,
    supervisor: State<'_, EngineSupervisor>,
) -> Result<(), String> {
    supervisor.stop_and_notify(&app).await?;
    supervisor.start(app).await
}

#[tauri::command]
pub async fn send_engine_command(
    app: AppHandle,
    command: Value,
    supervisor: State<'_, EngineSupervisor>,
) -> Result<(), String> {
    let details = serde_json::json!({"command":command["type"],"task_id":command["task_id"],"task_ids":command["task_ids"]});
    crate::logs::record(
        &app,
        "info",
        "engine.command",
        "提交任务命令 / Submitting task command",
        details.clone(),
    );
    let outcome = async {
        match command.get("type").and_then(Value::as_str) {
            Some("start_task" | "start_tasks") => {
                // The shell is foreground here; the engine child is not. Focus the
                // game before spawning so Windows' foreground lock cannot reject it.
                crate::window_focus::focus_game_for_task_start(&app);
                supervisor.start(app.clone()).await?
            }
            Some("resume_task") if !supervisor.has_process().await => {
                crate::window_focus::focus_game_for_task_start(&app);
                return supervisor.resume(app.clone()).await;
            }
            Some("stop_task") if !supervisor.has_process().await => {
                let result = supervisor.stop_and_notify(&app).await;
                notify_child_session_stop(&app, "ui").await;
                return result;
            }
            _ => {}
        }
        let is_stop_task = command.get("type").and_then(Value::as_str) == Some("stop_task");
        let result = supervisor.send(command).await;
        if is_stop_task {
            notify_child_session_stop(&app, "ui").await;
        }
        result
    }
    .await;
    crate::logs::record(
        &app,
        if outcome.is_ok() { "debug" } else { "error" },
        "engine.command",
        "任务命令处理结果 / Task command result",
        serde_json::json!({"request":details,"accepted":outcome.is_ok(),"error":outcome.as_ref().err()}),
    );
    outcome
}

#[tauri::command]
pub async fn get_engine_snapshot(
    supervisor: State<'_, EngineSupervisor>,
) -> Result<EngineSnapshot, String> {
    Ok(supervisor.snapshot().await)
}

