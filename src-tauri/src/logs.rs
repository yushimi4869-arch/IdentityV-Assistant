use std::{
    fs,
    fs::OpenOptions,
    io::{Seek, Write},
    path::PathBuf,
    sync::{Mutex, OnceLock},
};

use chrono::{Duration, Local, NaiveDate};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter};

static WRITE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static SESSION_STARTED: OnceLock<chrono::DateTime<chrono::Utc>> = OnceLock::new();
static RETENTION_CHECK: OnceLock<Mutex<Option<std::time::Instant>>> = OnceLock::new();

#[cfg(windows)]
mod file_lock {
    use std::ffi::c_void;
    use std::fs::File;
    use std::os::windows::io::{AsRawHandle, RawHandle};

    const LOCKFILE_EXCLUSIVE_LOCK: u32 = 0x0000_0002;

    #[repr(C)]
    struct Overlapped {
        internal: usize,
        internal_high: usize,
        offset: u32,
        offset_high: u32,
        h_event: *mut c_void,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn LockFileEx(
            h_file: RawHandle,
            dw_flags: u32,
            dw_reserved: u32,
            n_bytes_low: u32,
            n_bytes_high: u32,
            lp_overlapped: *mut Overlapped,
        ) -> i32;
        fn UnlockFileEx(
            h_file: RawHandle,
            dw_reserved: u32,
            n_bytes_low: u32,
            n_bytes_high: u32,
            lp_overlapped: *mut Overlapped,
        ) -> i32;
    }

    pub(super) struct FileLockGuard {
        handle: RawHandle,
    }

    impl FileLockGuard {
        pub(super) fn acquire(file: &File) -> std::io::Result<Self> {
            let handle = file.as_raw_handle();
            let mut overlapped = Overlapped {
                internal: 0,
                internal_high: 0,
                offset: 0,
                offset_high: u32::MAX,
                h_event: std::ptr::null_mut(),
            };
            let ok = unsafe {
                LockFileEx(
                    handle,
                    LOCKFILE_EXCLUSIVE_LOCK,
                    0,
                    1,
                    0,
                    &mut overlapped,
                )
            };
            if ok == 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(Self { handle })
        }
    }

    impl Drop for FileLockGuard {
        fn drop(&mut self) {
            let mut overlapped = Overlapped {
                internal: 0,
                internal_high: 0,
                offset: 0,
                offset_high: u32::MAX,
                h_event: std::ptr::null_mut(),
            };
            unsafe {
                let _ = UnlockFileEx(self.handle, 0, 1, 0, &mut overlapped);
            }
        }
    }
}

pub(crate) fn session_started() -> chrono::DateTime<chrono::Utc> {
    *SESSION_STARTED.get_or_init(chrono::Utc::now)
}

pub(crate) fn redacted(value: &Value) -> Value {
    match value {
        Value::Object(fields) => Value::Object(
            fields
                .iter()
                .map(|(key, value)| {
                    let lower = key.to_ascii_lowercase();
                    let private = [
                        "password",
                        "token",
                        "secret",
                        "cookie",
                        "authorization",
                        "credential",
                        "private_key",
                        "account",
                        "username",
                        "email",
                        "api_key",
                        "apikey",
                        "ticket",
                        "session_id",
                        "passwd",
                    ]
                    .iter()
                    .any(|name| lower.contains(name));
                    let image = ["preview", "image_base64", "image_data", "screenshot_base64"]
                        .contains(&lower.as_str());
                    (
                        key.clone(),
                        if private || image {
                            json!("<redacted>")
                        } else {
                            redacted(value)
                        },
                    )
                })
                .collect(),
        ),
        Value::Array(items) => Value::Array(items.iter().map(redacted).collect()),
        Value::String(text) => {
            let lower: String = text
                .to_ascii_lowercase()
                .chars()
                .filter(|c| !c.is_ascii_whitespace() && *c != '\'' && *c != '"')
                .collect();
            if [
                "password=",
                "password:",
                "token=",
                "token:",
                "cookie:",
                "cookie=",
                "authorization",
                "bearer",
                "secret=",
                "secret:",
                "api_key",
                "apikey",
                "privatekey",
                "private_key",
                "private-key",
                "credential:",
                "credential=",
                "username:",
                "username=",
                "account:",
                "account=",
                "email:",
                "email=",
                "ticket=",
                "ticket:",
                "session_id=",
                "session_id:",
                "passwd=",
                "passwd:",
                "密码:",
                "密码：",
            ]
            .iter()
            .any(|marker| lower.contains(marker))
                || lower.contains("data:image/")
            {
                json!("<redacted sensitive text>")
            } else {
                value.clone()
            }
        }
        _ => value.clone(),
    }
}

pub fn record(app: &AppHandle, level: &str, source: &str, message: &str, details: Value) {
    emit(
        app,
        json!({"version":1,"type":"log","timestamp":chrono::Utc::now().to_rfc3339(),
        "level":level,"source":source,"message":message,"details":details,
        "data":{"important":level != "debug"}}),
    );
}

/// Severity for a non-NDJSON stderr line.
///
/// The Python engine's FSM prints reach stderr as plain text
/// (`[14:57:22] [GlobalRoute] …`) without a level tag, so they must stay
/// neutral instead of being surfaced as errors. Only real failures are red.
pub(crate) fn classify_stderr_line(line: &str) -> &'static str {
    if line.contains("Traceback (most recent call last)")
        || line.contains("ENGINE_ALREADY_RUNNING")
        || line.contains("CONFIG_INVALID")
        || line.contains("[ERROR]")
        || line.contains("[FATAL]")
    {
        "error"
    } else if line.contains("Warning") || line.contains("[WARN]") || line.contains("[WARNING]") {
        "warning"
    } else {
        "info"
    }
}

pub fn stderr_record(line: &str, source: &str) -> Value {
    if let Ok(value) = serde_json::from_str::<Value>(line) {
        if value["type"] == "log"
            && value["version"] == 1
            && value["timestamp"].is_string()
            && value["message"].is_string()
            && matches!(
                value["level"].as_str(),
                Some("debug" | "info" | "warning" | "error")
            )
        {
            return value;
        }
    }
    json!({"version":1,"type":"log","timestamp":chrono::Utc::now().to_rfc3339(),
        "level":classify_stderr_line(line),"source":source,"message":line,"data":{"important":true}})
}

pub(crate) fn stderr_crash_line(line: &str) -> Option<String> {
    let record = stderr_record(line, "engine.stderr");
    if record["level"].as_str() != Some("error") {
        return None;
    }
    record["message"]
        .as_str()
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .map(str::to_owned)
}

fn root() -> Result<PathBuf, String> {
    crate::config::user_path()?
        .parent()
        .map(|path| path.join("logs"))
        .ok_or_else(|| "Unable to locate application data".into())
}

fn prune_at(directory: &std::path::Path, today: NaiveDate) -> Result<(), String> {
    if directory.ancestors().any(crate::diagnostic_files::is_link) {
        return Err("Log directory cannot be a link".into());
    }
    let cutoff = today - Duration::days(7);
    for entry in fs::read_dir(directory).map_err(|error| error.to_string())? {
        let entry = entry.map_err(|error| error.to_string())?;
        let path = entry.path();
        if !path.is_file()
            || crate::diagnostic_files::is_link(&path)
            || path.extension().and_then(|value| value.to_str()) != Some("jsonl")
        {
            continue;
        }
        let Some(stem) = path.file_stem().and_then(|value| value.to_str()) else {
            continue;
        };
        let Ok(date) = NaiveDate::parse_from_str(stem, "%Y-%m-%d") else {
            continue;
        };
        if date < cutoff {
            fs::remove_file(path).map_err(|error| error.to_string())?;
        }
    }
    Ok(())
}

pub fn prune() -> Result<(), String> {
    let directory = root()?;
    fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    prune_at(&directory, Local::now().date_naive())
}

pub fn append(value: &Value) -> Result<(), String> {
    let _guard = WRITE_LOCK
        .get_or_init(|| Mutex::new(()))
        .lock()
        .map_err(|error| error.to_string())?;
    let directory = root()?;
    fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    let today = Local::now().date_naive();
    // Opportunistic retention while the app stays open; no background schedule.
    let mut last = RETENTION_CHECK
        .get_or_init(|| Mutex::new(None))
        .lock()
        .map_err(|e| e.to_string())?;
    if last.is_none_or(|at| at.elapsed().as_secs() >= 3600) {
        prune_at(&directory, today)?;
        if let Err(error) = crate::diagnostic_files::root()
            .and_then(|root| crate::diagnostic_files::prune(&root, chrono::Utc::now()))
        {
            eprintln!("Unable to prune diagnostic images: {error}");
        }
        *last = Some(std::time::Instant::now());
    }
    drop(last);
    let path = directory.join(format!("{today}.jsonl"));
    let mut file = OpenOptions::new()
        .create(true)
        .read(true)
        .append(true)
        .open(path)
        .map_err(|error| error.to_string())?;
    #[cfg(windows)]
    let _file_lock = file_lock::FileLockGuard::acquire(&file).map_err(|error| error.to_string())?;
    file.seek(std::io::SeekFrom::End(0))
        .map_err(|error| error.to_string())?;
    let mut value = redacted(value);
    if let Some(object) = value.as_object_mut() {
        object.insert("app_session".into(), json!(session_started()));
    }
    // Explicit per-session ownership, including two concurrently running assistants.
    let category = match value["type"].as_str() {
        Some("debug_frame") => Some("captures"),
        Some("failure_capture") if value["saved"] == true => Some("failures"),
        _ => None,
    };
    if let (Some(category), Some(path)) = (category, value["path"].as_str()) {
        let path = std::path::Path::new(path);
        if crate::diagnostic_files::capture_time(path).is_some() {
            let name = path.file_name().unwrap().to_string_lossy().to_string();
            value["diagnostic_image"] = json!({"category":category,"file":name});
        }
    }
    let line = serde_json::to_string(&value).map_err(|error| error.to_string())?;
    writeln!(file, "{line}").map_err(|error| error.to_string())?;
    file.flush().map_err(|error| error.to_string())
}

pub fn emit(app: &AppHandle, value: Value) {
    let value = redacted(&value);
    if let Err(error) = append(&value) {
        eprintln!("Unable to save application log: {error}");
    }
    let _ = app.emit("engine-event", value);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_records_preserve_diagnostics_without_credentials_or_images() {
        let details = "trace line\n".repeat(400);
        let record = redacted(
            &json!({"type":"log","source":"journal","message":"识图已完成",
            "details":{"request_id":"request-1","trace":details,"count":29,"password":"private", "nested":{"access_token":"secret"}},
            "preview":"data:image/jpeg;base64,private", "error":"Authorization: Bearer private"}),
        );
        assert_eq!(record["details"]["request_id"], "request-1");
        assert_eq!(record["details"]["trace"], details);
        assert_eq!(record["details"]["count"], 29);
        let text = record.to_string();
        assert!(!text.contains("Bearer private"));
        assert!(!text.contains("base64,private"));
        assert_eq!(record["details"]["nested"]["access_token"], "<redacted>");
    }

    #[test]
    fn stderr_preserves_structured_severity_and_unstructured_errors() {
        let event = stderr_record(
            r#"{"version":1,"type":"log","timestamp":"now","level":"debug","source":"window.automation","message":"details"}"#,
            "engine.stderr",
        );
        assert_eq!(event["level"], "debug");
        assert_eq!(event["source"], "window.automation");
        assert_eq!(
            stderr_record(
                "Traceback (most recent call last): fixture",
                "journal.stderr"
            )["level"],
            "error"
        );
    }

    #[test]
    fn fsm_plain_line_is_info() {
        let line = "[14:57:22] [GlobalRoute] Entering match, waiting for statue";
        assert_eq!(classify_stderr_line(line), "info");
        let event = stderr_record(line, "engine.stderr");
        assert_eq!(event["level"], "info");
        assert_eq!(event["message"], line);
    }

    #[test]
    fn python_user_warning_is_warning() {
        let line = r"C:\engine\tasks\journal_task.py:81: UserWarning: template cache is cold";
        assert_eq!(classify_stderr_line(line), "warning");
        assert_eq!(
            stderr_record("[WARNING] task feedback dropped", "engine.stderr")["level"],
            "warning"
        );
    }

    #[test]
    fn tracebacks_and_failure_markers_are_errors() {
        assert_eq!(
            classify_stderr_line("Traceback (most recent call last):"),
            "error"
        );
        assert_eq!(
            classify_stderr_line("engine error: ENGINE_ALREADY_RUNNING"),
            "error"
        );
        assert_eq!(classify_stderr_line("CONFIG_INVALID overlay mode"), "error");
        assert_eq!(
            classify_stderr_line("[14:57:22] [ERROR] capture backend failed"),
            "error"
        );
        assert_eq!(classify_stderr_line("[FATAL] engine aborted"), "error");
        assert!(stderr_crash_line("[14:57:22] [GlobalRoute] 转向通道预热").is_none());
        assert!(stderr_crash_line("[WARNING] cache cold").is_none());
        assert_eq!(
            stderr_crash_line("[FATAL] engine aborted").as_deref(),
            Some("[FATAL] engine aborted")
        );
    }

    #[test]
    fn structured_stderr_line_keeps_its_own_level() {
        let event = stderr_record(
            r#"{"version":1,"type":"log","timestamp":"now","level":"warning","source":"window.automation","message":"structured warning"}"#,
            "engine.stderr",
        );
        assert_eq!(event["level"], "warning");
        assert_eq!(event["message"], "structured warning");
    }

    #[test]
    fn removes_only_expired_dated_logs() {
        let directory =
            std::env::temp_dir().join(format!("identityv-log-test-{}", std::process::id()));
        fs::create_dir_all(&directory).unwrap();
        fs::write(directory.join("2026-08-30.jsonl"), "old").unwrap();
        fs::write(directory.join("2026-09-23.jsonl"), "new").unwrap();
        fs::write(directory.join("notes.txt"), "keep").unwrap();
        prune_at(&directory, NaiveDate::from_ymd_opt(2026, 9, 30).unwrap()).unwrap();
        assert!(!directory.join("2026-08-30.jsonl").exists());
        assert!(directory.join("2026-09-23.jsonl").exists());
        assert!(directory.join("notes.txt").exists());
        fs::remove_file(directory.join("2026-09-23.jsonl")).unwrap();
        fs::remove_file(directory.join("notes.txt")).unwrap();
        fs::remove_dir(directory).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn concurrent_locked_appends_produce_valid_jsonl() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("concurrent.jsonl");
        let handles: Vec<_> = (0..8)
            .map(|tid| {
                let path = path.clone();
                std::thread::spawn(move || {
                    for idx in 0..25 {
                        let mut file = OpenOptions::new()
                            .create(true)
                            .read(true)
                            .append(true)
                            .open(&path)
                            .unwrap();
                        let _guard = file_lock::FileLockGuard::acquire(&file).unwrap();
                        file.seek(std::io::SeekFrom::End(0)).unwrap();
                        let line = json!({"thread": tid, "idx": idx, "pad": "x".repeat(120)});
                        writeln!(file, "{line}").unwrap();
                        file.flush().unwrap();
                    }
                })
            })
            .collect();
        for h in handles {
            h.join().unwrap();
        }
        let content = fs::read_to_string(&path).unwrap();
        let lines: Vec<_> = content.lines().collect();
        assert_eq!(lines.len(), 200);
        for line in lines {
            assert!(!line.trim().is_empty());
            let parsed: Value = serde_json::from_str(line).unwrap();
            assert!(parsed["thread"].is_number());
        }
    }
}
