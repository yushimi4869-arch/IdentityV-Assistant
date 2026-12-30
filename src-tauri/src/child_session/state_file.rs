//! Persists the active desktop-clone host state for cross-process status polling.

use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
};

use super::types::ChildSessionHostState;

const STATE_FILE_NAME: &str = "child_session_state.json";

fn state_file_path() -> Result<PathBuf, String> {
    let config_path = crate::config::user_path()?;
    let dir = config_path
        .parent()
        .ok_or_else(|| "无法定位应用数据目录".to_string())?;
    Ok(dir.join(STATE_FILE_NAME))
}

pub fn write_state_to(path: &Path, state: &ChildSessionHostState) -> Result<(), String> {
    let Some(parent) = path.parent() else {
        return Err("状态文件缺少父目录".into());
    };
    fs::create_dir_all(parent).map_err(|e| format!("创建状态目录失败：{e}"))?;
    let json =
        serde_json::to_string_pretty(state).map_err(|e| format!("序列化状态失败：{e}"))?;
    let tmp = path.with_extension("json.tmp");
    {
        let mut f = fs::File::create(&tmp).map_err(|e| format!("写入临时状态失败：{e}"))?;
        f.write_all(json.as_bytes())
            .map_err(|e| format!("写入状态内容失败：{e}"))?;
        let _ = f.sync_all();
    }
    if fs::rename(&tmp, path).is_err() {
        let _ = fs::remove_file(path);
        fs::rename(&tmp, path).map_err(|e| format!("替换状态文件失败：{e}"))?;
    }
    Ok(())
}

pub fn read_state_from(path: &Path) -> ChildSessionHostState {
    let Ok(text) = fs::read_to_string(path) else {
        return ChildSessionHostState::default();
    };
    serde_json::from_str::<ChildSessionHostState>(&text).unwrap_or_default()
}

pub fn write_state(state: &ChildSessionHostState) -> Result<(), String> {
    let path = state_file_path()?;
    write_state_to(&path, state)
}

pub fn clear_state() {
    if let Ok(path) = state_file_path() {
        let _ = fs::remove_file(path);
    }
}

pub fn read_live_state() -> ChildSessionHostState {
    let Ok(path) = state_file_path() else {
        return ChildSessionHostState::default();
    };
    let state = read_state_from(&path);
    #[cfg(windows)]
    if state.phase != "idle" {
        if let Some(pid) = state.host_pid {
            if !super::lifecycle::process_alive(pid) {
                return ChildSessionHostState::default();
            }
        }
    }
    state
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trips_state_and_handles_missing_file() {
        let dir = tempfile::tempdir().expect("tempdir");
        let file = dir.path().join(STATE_FILE_NAME);
        assert_eq!(read_state_from(&file).phase, "idle");
        let sample = ChildSessionHostState {
            phase: "connected".into(),
            host_pid: Some(12345),
            host_hwnd: Some(67890),
            session_id: Some(4),
            hidden: false,
            muted: true,
            input_locked: false,
            auto_launch_game: true,
            auto_start_journal: false,
            auto_start_mode: "off".into(),
            started_at: Some("2026-12-17T00:00:00Z".into()),
            last_error: None,
        };
        write_state_to(&file, &sample).expect("write");
        assert_eq!(read_state_from(&file), sample);
    }
}
