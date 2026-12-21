//! Lifecycle propagation, job-object reaping and double-open detection for the
//! desktop-clone child session.
//!
//! The main UI stop previously reached only the main-side engine. A child-session
//! IVA and its engine kept running and kept sending relative mouse input after the
//! main task was stopped. This module adds:
//!
//! * a session-tagged named-pipe stop channel (main IVA -> child IVA), with a
//!   <=300 ms non-blocking client that never propagates a failure to the user;
//! * a `KILL_ON_JOB_CLOSE` job object that reaps the child IVA + engine + game
//!   tree when the host/IV A dies;
//! * a pure filter that recognizes old child IVA/engine instances for cleanup;
//! * a parent-alive probe used by watchdog paths.
//!
//! Protocol on the pipe (one NDJSON line per message):
//! * request:  `{"type":"stop","source":"ui","session":98,"pid":109816}`
//! * ack:      `{"type":"stopped_ack","pid":67176}`

use serde_json::Value;

/// Job object flag: terminate all associated processes when the last handle
/// to the job is closed (host / IVA exit reaps the whole tree).
pub const JOB_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

/// Client connect/write/read timeout. Kept short so a missing child pipe never
/// blocks the UI stop path.
pub const STOP_CHANNEL_TIMEOUT_MS: u32 = 300;

/// Win32 creation-flag / job constants used to break out of a parent job and
/// to keep the kill-on-close job whole.
pub const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
pub const CREATE_UNICODE_ENVIRONMENT: u32 = 0x0000_0400;
pub const ERROR_ACCESS_DENIED: u32 = 5;

/// Pure flag selection: only break away when the creating process sits in a
/// job it would otherwise pass down. Kept offline-testable.
pub fn choose_process_flags(in_job: bool, base: u32) -> u32 {
    base | if in_job { CREATE_BREAKAWAY_FROM_JOB } else { 0 }
}

/// Decision for self-binding the kill-on-close job. Returns
/// `(assigned, path)`. Pure so the degrade branch is testable offline.
pub fn decide_job_bind(in_job: bool) -> (bool, &'static str) {
    if in_job {
        (false, "already_in_job")
    } else {
        (true, "self_kill_job")
    }
}

/// Outcome of attempting to bind this IVA to a kill-on-close job.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobBindOutcome {
    pub in_job: bool,
    pub assigned: bool,
    pub path: String,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopRequest {
    pub source: String,
    pub session: u32,
    pub pid: u32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopOutcome {
    pub target_pid: u32,
    pub delivered: bool,
    pub detail: String,
}

/// Pipe name is scoped to the session so two clones never cross-talk.
pub fn stop_pipe_name(session_id: u32) -> String {
    format!(r"\\.\pipe\iva-child-stop-{session_id}")
}

pub fn build_stop_request(source: &str, session: u32, pid: u32) -> String {
    serde_json::json!({
        "type": "stop",
        "source": source,
        "session": session,
        "pid": pid,
    })
    .to_string()
}

pub fn parse_stop_request(line: &str) -> Result<StopRequest, String> {
    let value: Value = serde_json::from_str(line.trim())
        .map_err(|error| format!("stop 报文不是合法 JSON：{error}"))?;
    if value.get("type").and_then(Value::as_str) != Some("stop") {
        return Err("stop 报文类型不是 stop".into());
    }
    let session = value
        .get("session")
        .and_then(Value::as_u64)
        .ok_or("stop 报文缺少 session")? as u32;
    let pid = value.get("pid").and_then(Value::as_u64).unwrap_or(0) as u32;
    let source = value
        .get("source")
        .and_then(Value::as_str)
        .unwrap_or("ui")
        .to_string();
    Ok(StopRequest { source, session, pid })
}

/// Recognize an old child-session IVA/engine instance by image name and the
/// `--in-child-session` command-line flag. Pure/offline-testable.
pub fn is_child_instance(exe_name: &str, cmdline: &str) -> bool {
    let name = exe_name.to_ascii_lowercase();
    let matches_name = matches!(
        name.as_str(),
        "identityv-assistant.exe" | "identityv-engine.exe"
    );
    matches_name && cmdline.contains("--in-child-session")
}

// ── Windows FFI ────────────────────────────────────────────────────────────

#[cfg(windows)]
mod imp {
    use super::*;
    use std::ffi::c_void;
    use std::os::windows::ffi::OsStrExt;
    use std::thread;
    use std::time::Duration;

    const SYNCHRONIZE: u32 = 0x0010_0000;
    const WAIT_OBJECT_0: u32 = 0x0000;
    const WAIT_TIMEOUT: u32 = 258;
    const GENERIC_READ: u32 = 0x8000_0000;
    const GENERIC_WRITE: u32 = 0x4000_0000;
    const OPEN_EXISTING: u32 = 3;
    const PIPE_ACCESS_DUPLEX: u32 = 0x0000_0003;
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const FILE_FLAG_OVERLAPPED: u32 = 0x4000_0000;
    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: i32 = 9;

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateNamedPipeW(
            name: *const u16,
            open_mode: u32,
            pipe_mode: u32,
            max_instances: u32,
            out_buffer: u32,
            in_buffer: u32,
            default_timeout: u32,
            security: *mut c_void,
        ) -> isize;
        fn ConnectNamedPipe(handle: isize, overlap: *mut c_void) -> i32;
        fn CreateFileW(
            name: *const u16,
            access: u32,
            share: u32,
            security: *mut c_void,
            disposition: u32,
            flags: u32,
            template: isize,
        ) -> isize;
        fn WaitNamedPipeW(name: *const u16, timeout: u32) -> i32;
        fn ReadFile(
            handle: isize,
            buffer: *mut u8,
            to_read: u32,
            read: *mut u32,
            overlap: *mut c_void,
        ) -> i32;
        fn WriteFile(
            handle: isize,
            buffer: *const u8,
            to_write: u32,
            written: *mut u32,
            overlap: *mut c_void,
        ) -> i32;
        fn CloseHandle(handle: *mut c_void) -> i32;
        fn GetLastError() -> u32;
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
        fn WaitForSingleObject(handle: isize, ms: u32) -> u32;
        fn CreateJobObjectW(security: *mut c_void, name: *const u16) -> isize;
        fn SetInformationJobObject(
            job: isize,
            class: i32,
            info: *mut c_void,
            length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(job: isize, process: isize) -> i32;
        fn GetCurrentProcess() -> isize;
        fn IsProcessInJob(process: isize, job: *mut c_void, result: *mut i32) -> i32;
    }

    fn wide(text: &str) -> Vec<u16> {
        std::ffi::OsStr::new(text)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }

    pub(super) fn close(handle: isize) {
        unsafe {
            CloseHandle(handle as *mut c_void);
        }
    }

    /// Probe whether a process is still alive. Uses OpenProcess(SYNCHRONIZE) +
    /// WaitForSingleObject(0) rather than PID reuse polling.
    pub fn process_alive(pid: u32) -> bool {
        if pid == 0 || pid == u32::MAX {
            return false;
        }
        unsafe {
            let handle = OpenProcess(SYNCHRONIZE, 0, pid);
            if handle == 0 {
                return false;
            }
            let result = WaitForSingleObject(handle, 0);
            close(handle);
            result != WAIT_OBJECT_0
        }
    }

    /// Probe whether `pid` currently belongs to any Windows Job Object.
    pub fn process_in_job(pid: u32) -> bool {
        if pid == 0 || pid == u32::MAX {
            return false;
        }
        unsafe {
            let mut in_job: i32 = 0;
            if pid == std::process::id() {
                let ok = IsProcessInJob(GetCurrentProcess(), std::ptr::null_mut(), &mut in_job);
                return ok != 0 && in_job != 0;
            }
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle == 0 {
                return false;
            }
            let ok = IsProcessInJob(handle, std::ptr::null_mut(), &mut in_job);
            close(handle);
            ok != 0 && in_job != 0
        }
    }

    /// Create a `KILL_ON_JOB_CLOSE` job. Returns the job handle (owned by the
    /// caller; closing it terminates the whole bound tree).
    pub fn create_kill_on_close_job() -> Result<isize, String> {
        unsafe {
            let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
            if job == 0 {
                let err = GetLastError();
                return Err(format!("CreateJobObjectW 返回空句柄 (GetLastError={err})"));
            }
            // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE is only valid with
            // JobObjectExtendedLimitInformation (class 9; 144 bytes on x64, 112 on x86).
            // BasicLimitInformation.LimitFlags sits at byte offset 16..20.
            #[cfg(target_pointer_width = "64")]
            let mut info = [0u8; 144];
            #[cfg(not(target_pointer_width = "64"))]
            let mut info = [0u8; 112];
            let flags = JOB_KILL_ON_JOB_CLOSE;
            info[16..20].copy_from_slice(&flags.to_le_bytes());
            let ok = SetInformationJobObject(
                job,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                info.as_mut_ptr() as *mut c_void,
                info.len() as u32,
            );
            if ok == 0 {
                let err = GetLastError();
                close(job);
                return Err(format!(
                    "SetInformationJobObject(KILL_ON_JOB_CLOSE, class=9) 失败 (GetLastError={err})"
                ));
            }
            Ok(job)
        }
    }

    static mut JOB_HANDLE: isize = 0;

    /// Create a kill-on-close job and assign the current process to it. The job
    /// handle is kept for the process lifetime; when this IVA dies, the job
    /// closes and every bound descendant (engine, game) is terminated.
    pub fn bind_self_to_kill_job() -> Result<JobBindOutcome, String> {
        let in_job = process_in_job(std::process::id());
        let (should_assign, path) = decide_job_bind(in_job);
        if !should_assign {
            return Ok(JobBindOutcome {
                in_job: true,
                assigned: false,
                path: path.into(),
                detail: "当前进程已处于父 Job Object 中 / already in parent job".into(),
            });
        }
        let job = create_kill_on_close_job()?;
        unsafe {
            let current = GetCurrentProcess();
            let ok = AssignProcessToJobObject(job, current);
            if ok == 0 {
                let err = GetLastError();
                close(job);
                return Err(format!(
                    "当前进程绑定 Job Object 失败 (GetLastError={err})"
                ));
            }
            JOB_HANDLE = job;
        }
        Ok(JobBindOutcome {
            in_job: false,
            assigned: true,
            path: path.into(),
            detail: format!("job={job}"),
        })
    }

    /// Bind a process (and its descendant tree) to the job.
    pub fn assign_process_to_job(job: isize, pid: u32) -> Result<(), String> {
        unsafe {
            let process = OpenProcess(SYNCHRONIZE, 0, pid);
            if process == 0 {
                return Err(format!("OpenProcess({pid}) 失败，无法绑定 Job Object"));
            }
            let ok = AssignProcessToJobObject(job, process);
            close(process);
            if ok == 0 {
                return Err(format!("AssignProcessToJobObject({pid}) 失败"));
            }
            Ok(())
        }
    }

    /// Connect to the child IVA stop pipe and send a stop request. The whole
    /// attempt is bounded by `STOP_CHANNEL_TIMEOUT_MS`; any failure is reported
    /// in the outcome rather than propagated to the caller.
    pub fn notify_child_stop(
        session_id: u32,
        target_pid: u32,
        source: &str,
    ) -> StopOutcome {
        let name = stop_pipe_name(session_id);
        let name_w = wide(&name);
        let request = build_stop_request(source, session_id, std::process::id());

        unsafe {
            let mut handle = CreateFileW(
                name_w.as_ptr(),
                GENERIC_READ | GENERIC_WRITE,
                0,
                std::ptr::null_mut(),
                OPEN_EXISTING,
                0,
                0,
            );
            if handle == 0 {
                // Retry briefly in case the child pipe is still coming up.
                let _ = WaitNamedPipeW(name_w.as_ptr(), STOP_CHANNEL_TIMEOUT_MS);
                handle = CreateFileW(
                    name_w.as_ptr(),
                    GENERIC_READ | GENERIC_WRITE,
                    0,
                    std::ptr::null_mut(),
                    OPEN_EXISTING,
                    0,
                    0,
                );
            }
            if handle == 0 {
                return StopOutcome {
                    target_pid,
                    delivered: false,
                    detail: "子会话停止管道不存在或不可连接".into(),
                };
            }
            let bytes = request.into_bytes();
            let mut written: u32 = 0;
            let ok = WriteFile(
                handle,
                bytes.as_ptr(),
                bytes.len() as u32,
                &mut written,
                std::ptr::null_mut(),
            );
            close(handle);
            if ok == 0 || written != bytes.len() as u32 {
                return StopOutcome {
                    target_pid,
                    delivered: false,
                    detail: "停止请求写入管道不完整".into(),
                };
            }
            StopOutcome {
                target_pid,
                delivered: true,
                detail: "已发送停止请求".into(),
            }
        }
    }

    /// Run the child-side stop server on a detached thread. Only call this in
    /// the `--in-child-session` process; the main process must not listen.
    pub fn spawn_stop_server(
        session_id: u32,
        on_stop: Box<dyn Fn(StopRequest) + Send + 'static>,
    ) -> std::io::Result<()> {
        thread::Builder::new()
            .name("iva-child-stop-server".into())
            .spawn(move || {
                let name = stop_pipe_name(session_id);
                let name_w = wide(&name);
                loop {
                    unsafe {
                        let pipe = CreateNamedPipeW(
                            name_w.as_ptr(),
                            PIPE_ACCESS_DUPLEX,
                            FILE_FLAG_OVERLAPPED,
                            1,
                            4096,
                            4096,
                            0,
                            std::ptr::null_mut(),
                        );
                        if pipe == 0 {
                            thread::sleep(Duration::from_millis(500));
                            continue;
                        }
                        let connected = ConnectNamedPipe(pipe, std::ptr::null_mut());
                        if connected == 0 {
                            close(pipe);
                            thread::sleep(Duration::from_millis(200));
                            continue;
                        }
                        let mut buffer = [0u8; 4096];
                        let mut read: u32 = 0;
                        let ok = ReadFile(
                            pipe,
                            buffer.as_mut_ptr(),
                            buffer.len() as u32,
                            &mut read,
                            std::ptr::null_mut(),
                        );
                        if ok != 0 && read > 0 {
                            let line = String::from_utf8_lossy(&buffer[..read as usize]);
                            if let Ok(request) = parse_stop_request(line.trim()) {
                                on_stop(request);
                            }
                        }
                        close(pipe);
                        // One request per connection; the child exits after stop.
                        break;
                    }
                }
            })?;
        Ok(())
    }
}

#[cfg(windows)]
pub use imp::{
    assign_process_to_job, bind_self_to_kill_job, create_kill_on_close_job, notify_child_stop,
    process_alive, process_in_job, spawn_stop_server,
};

#[cfg(not(windows))]
pub fn process_alive(_pid: u32) -> bool {
    true
}
#[cfg(not(windows))]
pub fn process_in_job(_pid: u32) -> bool {
    false
}
#[cfg(not(windows))]
pub fn notify_child_stop(_session: u32, _pid: u32, _source: &str) -> StopOutcome {
    StopOutcome { target_pid: 0, delivered: false, detail: "仅 Windows 支持".into() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_request_round_trips_through_json() {
        let line = build_stop_request("ui", 98, 109816);
        let parsed = parse_stop_request(&line).expect("parse");
        assert_eq!(
            parsed,
            StopRequest { source: "ui".into(), session: 98, pid: 109816 }
        );
    }

    #[test]
    fn parse_rejects_wrong_type_and_missing_session() {
        assert!(parse_stop_request(r#"{"type":"ping","session":98}"#).is_err());
        assert!(parse_stop_request(r#"{"type":"stop"}"#).is_err());
        assert!(parse_stop_request("not json").is_err());
    }

    #[test]
    fn pipe_name_is_session_scoped() {
        assert_eq!(stop_pipe_name(98), r"\\.\pipe\iva-child-stop-98");
    }

    #[test]
    fn child_instance_filter_requires_name_and_flag() {
        assert!(is_child_instance("identityv-assistant.exe", "--in-child-session --auto-launch-game"));
        assert!(is_child_instance("identityv-engine.exe", "engine --in-child-session"));
        // Main-session IVA without the flag must not match.
        assert!(!is_child_instance("identityv-assistant.exe", "--child-session-host"));
        assert!(!is_child_instance("other.exe", "--in-child-session"));
    }

    #[test]
    fn job_flag_is_kill_on_close() {
        assert_eq!(JOB_KILL_ON_JOB_CLOSE, 0x0000_2000);
    }

    #[test]
    fn process_flags_add_breakaway_only_when_in_job() {
        let base = CREATE_UNICODE_ENVIRONMENT;
        let in_job = choose_process_flags(true, base);
        assert_ne!(in_job & CREATE_BREAKAWAY_FROM_JOB, 0);
        assert_eq!(in_job & base, base);
        let free = choose_process_flags(false, base);
        assert_eq!(free & CREATE_BREAKAWAY_FROM_JOB, 0);
        assert_eq!(free, base);
    }

    #[test]
    fn job_bind_degrades_when_already_in_job() {
        assert_eq!(decide_job_bind(true), (false, "already_in_job"));
        assert_eq!(decide_job_bind(false), (true, "self_kill_job"));
        let outcome_in = JobBindOutcome {
            in_job: true,
            assigned: false,
            path: "already_in_job".into(),
            detail: "fallback".into(),
        };
        assert!(!outcome_in.assigned);
    }

    #[cfg(windows)]
    #[test]
    fn extended_kill_on_close_job_creates_cleanly() {
        let job = create_kill_on_close_job().expect("extended kill-on-close job should create");
        assert_ne!(job, 0);
        imp::close(job);
    }
}
