use std::path::Path;

pub(crate) fn is_stale_stage_entry(name: &str, active_exe_name: &str) -> bool {
    if name.eq_ignore_ascii_case(active_exe_name) {
        return false;
    }
    let lower = name.to_ascii_lowercase();
    if lower.contains(".old-") || (lower.starts_with("engine-") && lower.contains("-202")) {
        return true;
    }
    if let Some(stem) = lower.strip_suffix(".exe") {
        if let Some((_, suffix)) = stem.rsplit_once("-r") {
            if !suffix.is_empty() && suffix.bytes().all(|b| b.is_ascii_digit()) {
                return true;
            }
        }
    }
    false
}

#[cfg(windows)]
mod platform {
    use super::super::host_log;
    use super::*;
    use std::ffi::c_void;
    use std::path::PathBuf;
    use windows::{
        core::{Interface, BSTR, PCWSTR, PWSTR},
        Win32::{
            Foundation::{
                CloseHandle, GetLastError, HANDLE, LUID, RPC_E_CHANGED_MODE, VARIANT_FALSE,
                VARIANT_TRUE,
            },
            Security::{
                AdjustTokenPrivileges, DuplicateTokenEx, GetTokenInformation,
                LookupPrivilegeValueW, SecurityAnonymous, SecurityImpersonation, TokenLinkedToken,
                TokenPrimary, LUID_AND_ATTRIBUTES, SE_ASSIGNPRIMARYTOKEN_NAME, SE_DEBUG_NAME,
                SE_INCREASE_QUOTA_NAME, SE_PRIVILEGE_ENABLED, TOKEN_ADJUST_PRIVILEGES,
                TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_LINKED_TOKEN, TOKEN_PRIVILEGES,
                TOKEN_QUERY,
            },
            System::{
                Com::{
                    CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, IPersistFile,
                    CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED,
                },
                RemoteDesktop::{
                    WTSEnumerateProcessesW, WTSFreeMemory, WTSLogoffSession, WTSQueryUserToken,
                    WTS_CURRENT_SERVER_HANDLE, WTS_PROCESS_INFOW,
                },
                TaskScheduler::{
                    IExecAction, ITaskService, TaskScheduler, TASK_ACTION_EXEC,
                    TASK_CREATE_OR_UPDATE, TASK_INSTANCES_PARALLEL, TASK_LOGON_SERVICE_ACCOUNT,
                    TASK_RUNLEVEL_HIGHEST,
                },
                Threading::{
                    CreateProcessAsUserW, GetCurrentProcess, OpenProcess, OpenProcessToken,
                    TerminateProcess, CREATE_UNICODE_ENVIRONMENT, PROCESS_CREATION_FLAGS,
                    PROCESS_INFORMATION,
                    PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE, STARTF_USESHOWWINDOW,
                    STARTUPINFOW,
                },
                Variant::VARIANT,
            },
            UI::{
                Shell::{
                    FOLDERID_Desktop, IShellLinkW, SHGetKnownFolderPath, ShellLink, KF_FLAG_DEFAULT,
                },
                WindowsAndMessaging::SW_SHOWNORMAL,
            },
        },
    };

    const LAUNCH_TASK_NAME: &str = "IdentityVAssistantChildLaunch";

    struct ComGuard(bool);
    impl ComGuard {
        fn enter() -> Result<Self, String> {
            let hr = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
            if hr.is_ok() {
                Ok(Self(true))
            } else if hr == RPC_E_CHANGED_MODE {
                Ok(Self(false))
            } else {
                Err(format!("初始化 COM 失败：{hr:?}"))
            }
        }
    }
    impl Drop for ComGuard {
        fn drop(&mut self) {
            if self.0 {
                unsafe { CoUninitialize() };
            }
        }
    }

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    const POLL_DELAYS_MS: [u64; 4] = [0, 300, 1000, 3000];
    const PROCESS_PROBE_DELAYS_MS: [u64; 4] = [0, 500, 1500, 3000];
    /// The SYSTEM launcher task needs a moment to start in session 0, run the token
    /// dance and write its result file.
    const LAUNCHER_POLL_DELAYS_MS: [u64; 9] = [0, 500, 1000, 2000, 3000, 4000, 5000, 5000, 5000];

    fn ole_date_text(value: f64) -> String {
        if !value.is_finite() || value <= 0.0 {
            return "never(0)".into();
        }
        let base = chrono::NaiveDate::from_ymd_opt(1899, 12, 30)
            .and_then(|date| date.and_hms_opt(0, 0, 0));
        if let Some(base) = base {
            let millis = (value * 86_400_000.0).round();
            if millis.is_finite() && millis.abs() < i64::MAX as f64 {
                if let Some(dt) =
                    base.checked_add_signed(chrono::Duration::milliseconds(millis as i64))
                {
                    return format!("{} (ole={value:.6})", dt.format("%Y-%m-%dT%H:%M:%S%.3f"));
                }
            }
        }
        format!("ole={value:.6}")
    }

    fn last_result_text(result: i32) -> String {
        format!("{} (0x{:08X})", result, result as u32)
    }

    // Task Scheduler status codes that are NOT failures:
    // 0x00041303 = SCHED_S_TASK_HAS_NOT_RUN (a freshly registered task reports this)
    // 0x00041301 = SCHED_S_TASK_RUNNING
    const TASK_RESULT_NOT_RUN: i32 = 267011;
    const TASK_RESULT_RUNNING: i32 = 267009;

    fn is_task_failure(result: i32) -> bool {
        result != 0 && result != TASK_RESULT_NOT_RUN && result != TASK_RESULT_RUNNING
    }

    /// `TASK_LOGON_INTERACTIVE_TOKEN` requires the principal's `UserId` to be set,
    /// otherwise the scheduler cannot resolve an interactive token for the target
    /// session and the task instance never starts.
    fn current_user_id() -> String {
        let user = std::env::var("USERNAME").unwrap_or_default();
        if user.trim().is_empty() {
            return String::new();
        }
        let domain = std::env::var("USERDOMAIN").unwrap_or_default();
        if domain.trim().is_empty() {
            user
        } else {
            format!("{domain}\\{user}")
        }
    }

    /// Locate a process by image name inside `session_id`. Used as the ground
    /// truth for "did IVA really start in the child session" — the scheduled
    /// task's own `LastTaskResult`/`State` proved unreliable.
    pub fn find_process_in_session(session_id: u32, exe_name: &str) -> Option<u32> {
        if exe_name.trim().is_empty() {
            return None;
        }
        let mut info: *mut WTS_PROCESS_INFOW = std::ptr::null_mut();
        let mut count: u32 = 0;
        let enumerated = unsafe {
            WTSEnumerateProcessesW(Some(WTS_CURRENT_SERVER_HANDLE), 0, 1, &mut info, &mut count)
        };
        if enumerated.is_err() || info.is_null() {
            return None;
        }
        let mut found = None;
        unsafe {
            let entries = std::slice::from_raw_parts(info, count as usize);
            for entry in entries {
                if entry.SessionId != session_id {
                    continue;
                }
                let name = entry.pProcessName.to_string().unwrap_or_default();
                if name.eq_ignore_ascii_case(exe_name) {
                    found = Some(entry.ProcessId);
                    break;
                }
            }
            WTSFreeMemory(info as *mut c_void);
        }
        found
    }

    fn launch_via_wts_enabled() -> bool {
        crate::config::load()
            .ok()
            .map(|value| super::super::types::settings_from_value(&value).launch_via_wts)
            .unwrap_or(false)
    }

    /// Enable privileges on the host's own token. Failures are only logged —
    /// `CreateProcessAsUserW` may still succeed if the privilege was already on.
    fn enable_privileges(names: &[PCWSTR]) -> Vec<String> {
        let mut notes = Vec::new();
        unsafe {
            let mut token = HANDLE::default();
            if let Err(error) = OpenProcessToken(
                GetCurrentProcess(),
                TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                &mut token,
            ) {
                notes.push(format!("OpenProcessToken(自身) 失败：{error}"));
                return notes;
            }
            for name in names {
                let mut luid = LUID::default();
                if let Err(error) = LookupPrivilegeValueW(PCWSTR::null(), *name, &mut luid) {
                    notes.push(format!("LookupPrivilegeValue 失败：{error}"));
                    continue;
                }
                let privileges = TOKEN_PRIVILEGES {
                    PrivilegeCount: 1,
                    Privileges: [LUID_AND_ATTRIBUTES {
                        Luid: luid,
                        Attributes: SE_PRIVILEGE_ENABLED,
                    }],
                };
                if let Err(error) = AdjustTokenPrivileges(
                    token,
                    false,
                    Some(&privileges as *const TOKEN_PRIVILEGES),
                    0,
                    None,
                    None,
                ) {
                    notes.push(format!("AdjustTokenPrivileges 失败：{error}"));
                } else {
                    // AdjustTokenPrivileges reports success even when it silently
                    // skipped privileges; only GetLastError reveals ERROR_NOT_ALL_ASSIGNED.
                    let last = GetLastError();
                    if last.0 == 1300 {
                        notes.push(format!(
                            "特权未分配（ERROR_NOT_ALL_ASSIGNED）：{}",
                            name.to_string().unwrap_or_default()
                        ));
                    }
                }
            }
            let _ = CloseHandle(token);
        }
        notes
    }

    struct SessionProcess {
        pid: u32,
        name: String,
    }

    fn session_processes(session_id: u32) -> Vec<SessionProcess> {
        let mut info: *mut WTS_PROCESS_INFOW = std::ptr::null_mut();
        let mut count: u32 = 0;
        let enumerated = unsafe {
            WTSEnumerateProcessesW(Some(WTS_CURRENT_SERVER_HANDLE), 0, 1, &mut info, &mut count)
        };
        if enumerated.is_err() || info.is_null() {
            return Vec::new();
        }
        let mut list = Vec::new();
        unsafe {
            let entries = std::slice::from_raw_parts(info, count as usize);
            for entry in entries {
                if entry.SessionId != session_id {
                    continue;
                }
                list.push(SessionProcess {
                    pid: entry.ProcessId,
                    name: entry.pProcessName.to_string().unwrap_or_default(),
                });
            }
            WTSFreeMemory(info as *mut c_void);
        }
        list
    }

    /// Terminate matching processes **inside one session only**. The main desktop's
    /// GameViewer is in a different session and is never touched, so the HKCU Run
    /// auto-start entry and the main preview keep working.
    ///
    /// Used to drop MuMu's GameViewer inside the RDP clone: it keeps a full virtual
    /// display pipeline alive (DWM + capture) next to the game, which adds CPU and
    /// can make the clone feel laggy even when Task Manager shows spare capacity.
    pub fn terminate_processes_in_session(session_id: u32, exe_names: &[&str]) -> Vec<u32> {
        if session_id == 0 || session_id == u32::MAX || exe_names.is_empty() {
            return Vec::new();
        }
        let mut killed = Vec::new();
        for process in session_processes(session_id) {
            if !exe_names
                .iter()
                .any(|name| process.name.eq_ignore_ascii_case(name))
            {
                continue;
            }
            let handle = match unsafe { OpenProcess(PROCESS_TERMINATE, false, process.pid) } {
                Ok(handle) => handle,
                Err(error) => {
                    host_log(&format!(
                        "terminate_processes_in_session: session #{session_id} OpenProcess({} {}) failed: {error}",
                        process.name, process.pid
                    ));
                    continue;
                }
            };
            let result = unsafe { TerminateProcess(handle, 1) };
            let last_error = unsafe { GetLastError() };
            let _ = unsafe { CloseHandle(handle) };
            match result {
                Ok(()) => {
                    killed.push(process.pid);
                    host_log(&format!(
                        "terminate_processes_in_session: session #{session_id} terminated {} pid={}",
                        process.name, process.pid
                    ));
                }
                Err(error) => {
                    host_log(&format!(
                        "terminate_processes_in_session: session #{session_id} TerminateProcess({} pid={}) failed: {error} (GetLastError=0x{:08X})",
                        process.name, process.pid, last_error.0
                    ));
                }
            }
        }
        if killed.is_empty() {
            host_log(&format!(
                "terminate_processes_in_session: session #{session_id} no matching process ({})",
                exe_names.join(", ")
            ));
        }
        killed
    }

    /// Double-open guard: terminate any leftover child-session IVA/engine already
    /// running in the target session before a fresh launch. Processes are matched
    /// by image name; the `--in-child-session` flag filter lives in
    /// `lifecycle::is_child_instance`.
    pub fn cleanup_old_child_instances(session_id: u32) -> Vec<u32> {
        terminate_processes_in_session(
            session_id,
            &["identityv-assistant.exe", "identityv-engine.exe"],
        )
    }

    fn token_from_process(pid: u32) -> Result<HANDLE, String> {
        unsafe {
            let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
                .map_err(|error| format!("OpenProcess({pid}) 失败：{error}"))?;
            let mut token = HANDLE::default();
            let opened = OpenProcessToken(process, TOKEN_DUPLICATE | TOKEN_QUERY, &mut token);
            let _ = CloseHandle(process);
            opened.map_err(|error| format!("OpenProcessToken({pid}) 失败：{error}"))?;
            Ok(token)
        }
    }

    /// Resolve the elevated token linked to a UAC-filtered token. Returns `None`
    /// when the token is already elevated or the linked token is unavailable.
    fn linked_elevated_token(token: HANDLE) -> Option<HANDLE> {
        unsafe {
            let mut linked = TOKEN_LINKED_TOKEN {
                LinkedToken: HANDLE::default(),
            };
            let mut returned: u32 = 0;
            let size = std::mem::size_of::<TOKEN_LINKED_TOKEN>() as u32;
            let result = GetTokenInformation(
                token,
                TokenLinkedToken,
                Some(&mut linked as *mut TOKEN_LINKED_TOKEN as *mut c_void),
                size,
                &mut returned,
            );
            if result.is_ok() && !linked.LinkedToken.is_invalid() {
                Some(linked.LinkedToken)
            } else {
                None
            }
        }
    }

    fn create_process_as_user(
        primary_token: HANDLE,
        exe: &Path,
        args: &str,
    ) -> Result<u32, String> {
        let exe_text = exe.to_string_lossy().into_owned();
        let exe_wide = wide(&exe_text);
        let mut command_line = wide(&if args.trim().is_empty() {
            format!("\"{exe_text}\"")
        } else {
            format!("\"{exe_text}\" {args}")
        });
        let desktop = wide("winsta0\\default");
        let workdir = exe
            .parent()
            .map(|path| wide(&path.to_string_lossy()))
            .unwrap_or_default();
        let environment = build_environment_block();

        let startup = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            lpDesktop: PWSTR(desktop.as_ptr() as *mut u16),
            dwFlags: STARTF_USESHOWWINDOW,
            wShowWindow: SW_SHOWNORMAL.0 as u16,
            ..Default::default()
        };
        let base_flags = CREATE_UNICODE_ENVIRONMENT;
        let in_job = crate::child_session::lifecycle::process_in_job(0);
        let mut flags = PROCESS_CREATION_FLAGS(
            crate::child_session::lifecycle::choose_process_flags(in_job, base_flags.0),
        );

        let mut spawn = |flags: PROCESS_CREATION_FLAGS| -> (PROCESS_INFORMATION, u32) {
            let mut info = PROCESS_INFORMATION::default();
            let created = unsafe {
                CreateProcessAsUserW(
                    Some(primary_token),
                    PCWSTR(exe_wide.as_ptr()),
                    Some(PWSTR(command_line.as_mut_ptr())),
                    None,
                    None,
                    false,
                    flags,
                    Some(environment.as_ptr() as *const c_void),
                    if workdir.len() > 1 {
                        PCWSTR(workdir.as_ptr())
                    } else {
                        PCWSTR::null()
                    },
                    &startup,
                    &mut info,
                )
            };
            match created {
                Ok(_) => (info, 0),
                Err(_) => {
                    let code = unsafe { GetLastError() };
                    (info, code.0)
                }
            }
        };

        let (mut process_info, mut code) = spawn(flags);
        if code == crate::child_session::lifecycle::ERROR_ACCESS_DENIED
            && (flags.0 & crate::child_session::lifecycle::CREATE_BREAKAWAY_FROM_JOB) != 0
        {
            host_log(
                "create_process_as_user: breakaway denied, retrying without CREATE_BREAKAWAY_FROM_JOB",
            );
            flags = base_flags;
            (process_info, code) = spawn(flags);
        }
        if code != 0 {
            return Err(format!("CreateProcessAsUserW 失败（GetLastError=0x{code:08X}）"));
        }
        let pid = process_info.dwProcessId;
        let _ = unsafe { CloseHandle(process_info.hThread) };
        let _ = unsafe { CloseHandle(process_info.hProcess) };
        Ok(pid)
    }

    /// Preferred launch path: borrow a token from a process that already lives in
    /// the target session and start IVA with `CreateProcessAsUserW`.
    ///
    /// The scheduled-task path cannot be used for this: `TASK_RUN_USE_SESSION_ID`
    /// is silently ignored when the host lacks `SeTcbPrivilege`, so the action
    /// ends up in the host's own session instead of the child session.
    pub fn launch_in_session_via_process_token(
        session_id: u32,
        exe: &Path,
        args: &str,
    ) -> Result<(), String> {
        if session_id == 0 || session_id == u32::MAX {
            return Err(format!("无效的子会话 ID：{session_id}"));
        }
        for note in enable_privileges(&[
            SE_DEBUG_NAME,
            SE_ASSIGNPRIMARYTOKEN_NAME,
            SE_INCREASE_QUOTA_NAME,
        ]) {
            host_log(&format!("launch_in_session_via_process_token: {note}"));
        }

        let candidates = session_processes(session_id);
        if candidates.is_empty() {
            return Err(format!("子会话 #{session_id} 中没有枚举到任何进程"));
        }

        // explorer.exe first (same user, UAC-filtered → linked elevated token),
        // then winlogon.exe (SYSTEM) as a last resort.
        let mut ordered: Vec<&SessionProcess> = Vec::new();
        for wanted in ["explorer.exe", "winlogon.exe"] {
            for candidate in candidates
                .iter()
                .filter(|item| item.name.eq_ignore_ascii_case(wanted))
            {
                ordered.push(candidate);
            }
        }
        for candidate in candidates.iter() {
            if !ordered.iter().any(|item| item.pid == candidate.pid) {
                ordered.push(candidate);
            }
        }

        let mut errors: Vec<String> = Vec::new();
        for candidate in &ordered {
            let base = match token_from_process(candidate.pid) {
                Ok(token) => token,
                Err(error) => {
                    errors.push(error);
                    continue;
                }
            };
            let linked = linked_elevated_token(base);

            // Try the elevated linked token first, then the token as-is. Each is
            // duplicated with both impersonation levels: user tokens rejected
            // SecurityImpersonation with ERROR_BAD_IMPERSONATION_LEVEL (0x80070542).
            let mut sources: Vec<(HANDLE, &'static str)> = Vec::new();
            if let Some(handle) = linked {
                sources.push((handle, "linked"));
            }
            sources.push((base, "base"));

            let mut launched = false;
            for (source, label) in sources {
                for level in [SecurityImpersonation, SecurityAnonymous] {
                    let mut primary = HANDLE::default();
                    let duplicated = unsafe {
                        DuplicateTokenEx(
                            source,
                            TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY | TOKEN_QUERY,
                            None,
                            level,
                            TokenPrimary,
                            &mut primary,
                        )
                    };
                    if let Err(error) = duplicated {
                        errors.push(format!(
                            "DuplicateTokenEx({} pid={} {label} {level:?}) 失败：{error}",
                            candidate.name, candidate.pid
                        ));
                        continue;
                    }
                    let created = create_process_as_user(primary, exe, args);
                    let _ = unsafe { CloseHandle(primary) };
                    match created {
                        Ok(pid) => {
                            host_log(&format!(
                                "launch_in_session_via_process_token: session #{session_id} started pid={pid} via {} (pid={} {label} {level:?})",
                                candidate.name, candidate.pid
                            ));
                            launched = true;
                            break;
                        }
                        Err(error) => {
                            errors.push(format!(
                                "{} pid={} {label} {level:?}：{error}",
                                candidate.name, candidate.pid
                            ));
                        }
                    }
                }
                if launched {
                    break;
                }
            }

            if let Some(handle) = linked {
                let _ = unsafe { CloseHandle(handle) };
            }
            let _ = unsafe { CloseHandle(base) };
            if launched {
                return Ok(());
            }
        }

        let head: Vec<&String> = errors.iter().take(6).collect();
        let message = format!(
            "从子会话 #{session_id} 取令牌启动失败（尝试 {} 个进程，{} 条错误）：{}{}",
            ordered.len(),
            errors.len(),
            head.iter()
                .map(|item| item.as_str())
                .collect::<Vec<_>>()
                .join("；"),
            if errors.len() > 6 { "；…" } else { "" }
        );
        host_log(&format!("launch_in_session_via_process_token: {message}"));
        Err(message)
    }

    /// Cross-session process creation requires `SeTcbPrivilege`, which an elevated
    /// administrator token does not hold. Measured on this machine:
    /// `CreateProcessAsUserW` with a token borrowed from the child session fails
    /// with `ERROR_ACCESS_DENIED (5)` even for `C:\Windows\System32\powershell.exe`,
    /// while the identical call succeeds inside the host's own session. Running the
    /// same call as `NT AUTHORITY\SYSTEM` (session 0) succeeds and lands the process
    /// in the target session.
    ///
    /// So the host registers a scheduled task that runs *itself* as SYSTEM in
    /// `--child-session-launcher` mode; the launcher does
    /// `WTSQueryUserToken` → `TokenLinkedToken` → `DuplicateTokenEx` →
    /// `CreateEnvironmentBlock` → `CreateProcessAsUserW` and reports through a JSON
    /// result file that the host polls.
    pub fn launch_in_session(session_id: u32, exe: &Path, args: &str) -> Result<(), String> {
        if session_id == 0 || session_id == u32::MAX {
            return Err(format!("无效的子会话 ID：{session_id}"));
        }
        let killed = cleanup_old_child_instances(session_id);
        if !killed.is_empty() {
            host_log(&format!(
                "launch_in_session: session #{session_id} cleaned stale child instances pids={killed:?}"
            ));
        }
        if launch_via_wts_enabled() {
            host_log(&format!(
                "launch_in_session: session #{session_id} using WTS fallback (child_session.launch_via_wts=true)"
            ));
            return launch_in_session_via_wts(session_id, exe, args);
        }

        let system_error = match launch_via_system_task(session_id, exe, args) {
            Ok(()) => return Ok(()),
            Err(error) => {
                host_log(&format!(
                    "launch_in_session: session #{session_id} SYSTEM launcher task failed: {error}"
                ));
                error
            }
        };

        // No in-process fallback on purpose. `CreateProcessAsUserW` with a token
        // borrowed from the child session cannot cross the session boundary without
        // SeTcbPrivilege, and on this machine it silently produced a process in the
        // *host's* session while `find_process_in_session` still reported a hit —
        // i.e. a false success that looked like a working launch.
        Err(format!(
            "子会话 #{session_id} 启动失败（SYSTEM 启动器）：{system_error}"
        ))
    }

    fn process_session_id(pid: u32) -> Option<u32> {
        #[link(name = "kernel32")]
        extern "system" {
            fn ProcessIdToSessionId(dwProcessId: u32, pSessionId: *mut u32) -> i32;
        }
        let mut session = 0u32;
        let ok = unsafe { ProcessIdToSessionId(pid, &mut session) };
        if ok != 0 {
            Some(session)
        } else {
            None
        }
    }

    fn launcher_result_path(session_id: u32) -> PathBuf {
        std::env::temp_dir().join(format!("iva-child-launch-{session_id}.json"))
    }

    /// The SYSTEM launcher mirrors its result into world-writable locations because
    /// the host's own temp directory is not guaranteed to be writable from SYSTEM.
    fn launcher_result_candidates(session_id: u32) -> Vec<PathBuf> {
        let primary = launcher_result_path(session_id);
        let name = primary
            .file_name()
            .map(|value| value.to_os_string())
            .unwrap_or_default();
        vec![
            primary,
            PathBuf::from(r"C:\Windows\Temp").join(&name),
            PathBuf::from(r"C:\Users\Public").join(&name),
        ]
    }

    fn read_launcher_result(session_id: u32) -> Option<serde_json::Value> {
        for path in launcher_result_candidates(session_id) {
            let Ok(text) = std::fs::read_to_string(&path) else {
                continue;
            };
            if let Ok(value) = serde_json::from_str::<serde_json::Value>(&text) {
                host_log(&format!(
                    "launch_in_session: session #{session_id} launcher result read from {}",
                    path.display()
                ));
                return Some(value);
            }
        }
        None
    }

    /// Stage a runnable copy of the app outside the protected install tree.
    ///
    /// Two independent facts, both measured on this machine:
    ///
    /// 1. The Task Scheduler service (SYSTEM) cannot *start* an executable that lives
    ///    under `D:\autogames\IDV-auto`, which carries an inherited
    ///    `Everyone: DeleteSubdirectoriesAndFiles Deny` ACE — the task reports
    ///    `ERROR_PATH_NOT_FOUND (3)` and the process never reaches `main()`. The same
    ///    binary under `C:\ProgramData` starts normally with `LastTaskResult=0`.
    /// 2. `CreateProcessAsUserW` *does* return a pid for the protected-path binary,
    ///    but the process dies before `main()` (no boot-log entry). A copy outside the
    ///    tree survives and shows up in the child session.
    ///
    /// So both the launcher and the child IVA must run from the stage directory.
    /// Sibling directories (`engine`, `licenses`, …) are linked with junctions rather
    /// than copied, so the 277 MB engine tree is not duplicated.
    fn stage_child_app() -> Result<(PathBuf, PathBuf), String> {
        use std::os::windows::fs::MetadataExt;

        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

        let source_exe =
            std::env::current_exe().map_err(|e| format!("解析宿主可执行文件路径失败：{e}"))?;
        let app_dir = source_exe
            .parent()
            .ok_or_else(|| "无法解析应用目录".to_string())?
            .to_path_buf();
        let stage_dir = PathBuf::from(r"C:\ProgramData\IdentityV-Assistant\child-stage");
        std::fs::create_dir_all(&stage_dir)
            .map_err(|e| format!("创建暂存目录 {} 失败：{e}", stage_dir.display()))?;

        let exe_name = source_exe
            .file_name()
            .map(|value| value.to_os_string())
            .unwrap_or_else(|| "identityv-assistant.exe".into());
        let source_len = std::fs::metadata(&source_exe)
            .map(|meta| meta.len())
            .unwrap_or(0);
        let stem = source_exe
            .file_stem()
            .map(|value| value.to_string_lossy().into_owned())
            .unwrap_or_else(|| "identityv-assistant".into());

        let mut staged_exe = stage_dir.join(&exe_name);
        let mut attempt = 0usize;
        let staged = loop {
            let _ = std::fs::remove_file(&staged_exe);
            match std::fs::copy(&source_exe, &staged_exe) {
                Ok(_) => break Ok(()),
                Err(error) => {
                    // A child instance from an earlier launch may still be running from
                    // the staged copy, which keeps the file locked. Reuse it when it is
                    // the same size, otherwise stage under a suffixed name.
                    if let Ok(meta) = std::fs::metadata(&staged_exe) {
                        if meta.len() == source_len {
                            host_log(&format!(
                                "stage_child_app: 复用被占用的暂存启动器 {}（{} 字节）",
                                staged_exe.display(),
                                meta.len()
                            ));
                            break Ok(());
                        }
                    }
                    attempt += 1;
                    if attempt > 8 {
                        break Err(format!(
                            "复制启动器到 {} 失败：{error}",
                            staged_exe.display()
                        ));
                    }
                    staged_exe = stage_dir.join(format!("{stem}-r{attempt}.exe"));
                }
            }
        };
        staged?;

        let mut notes: Vec<String> = Vec::new();
        let entries = match std::fs::read_dir(&app_dir) {
            Ok(entries) => entries,
            Err(error) => {
                host_log(&format!(
                    "stage_child_app: 读取应用目录 {} 失败：{error}",
                    app_dir.display()
                ));
                return Ok((staged_exe, stage_dir));
            }
        };

        for entry in entries.flatten() {
            let name = entry.file_name();
            if name == exe_name {
                continue;
            }
            let name_text = name.to_string_lossy().to_lowercase();
            // Rollback binaries and test copies must not be staged.
            if name_text.contains(".bak.")
                || name_text.starts_with("prev-")
                || name_text.contains(".old-")
            {
                continue;
            }
            let source_path = entry.path();
            let target = stage_dir.join(&name);
            let source_is_dir = source_path.is_dir();

            // Clean whatever is already there. A reparse point must be unlinked with
            // remove_dir — remove_dir_all would follow the junction and delete the
            // real engine tree inside the protected directory.
            if let Ok(meta) = std::fs::symlink_metadata(&target) {
                let is_reparse = meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0;
                if is_reparse {
                    let _ = std::fs::remove_dir(&target);
                } else if meta.is_dir() {
                    let _ = std::fs::remove_dir_all(&target);
                } else {
                    let _ = std::fs::remove_file(&target);
                }
            }

            if source_is_dir {
                match make_junction(&target, &source_path) {
                    Ok(()) => notes.push(format!("junction {}", name.to_string_lossy())),
                    Err(error) => {
                        notes.push(format!(
                            "junction {} 失败（{error}），改为复制",
                            name.to_string_lossy()
                        ));
                        if let Err(copy_error) = copy_dir_recursive(&source_path, &target) {
                            notes.push(format!(
                                "复制 {} 失败：{copy_error}",
                                name.to_string_lossy()
                            ));
                        }
                    }
                }
            } else if let Err(error) = std::fs::copy(&source_path, &target) {
                notes.push(format!("复制 {} 失败：{error}", name.to_string_lossy()));
            }
        }

        let active_exe_name = staged_exe
            .file_name()
            .map(|value| value.to_string_lossy().into_owned())
            .unwrap_or_default();
        let pruned = prune_stale_stage_entries(&stage_dir, &active_exe_name);
        if pruned > 0 {
            notes.push(format!("pruned {pruned} stale"));
        }

        host_log(&format!(
            "stage_child_app: stage={} exe={} notes={}",
            stage_dir.display(),
            staged_exe.display(),
            notes.join("；")
        ));
        Ok((staged_exe, stage_dir))
    }

    fn prune_stale_stage_entries(stage_dir: &Path, active_exe_name: &str) -> usize {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

        let Ok(entries) = std::fs::read_dir(stage_dir) else {
            return 0;
        };
        let mut pruned = 0usize;
        for entry in entries.flatten() {
            let name = entry.file_name();
            let name_text = name.to_string_lossy();
            if !is_stale_stage_entry(&name_text, active_exe_name) {
                continue;
            }
            let path = entry.path();
            let Ok(meta) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            let removed = if meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
                std::fs::remove_dir(&path).is_ok()
            } else if meta.is_dir() {
                std::fs::remove_dir_all(&path).is_ok()
            } else {
                std::fs::remove_file(&path).is_ok()
            };
            if removed {
                pruned += 1;
            }
        }
        pruned
    }

    fn make_junction(link: &Path, target: &Path) -> Result<(), String> {
        let status = std::process::Command::new("cmd")
            .arg("/C")
            .arg("mklink")
            .arg("/J")
            .arg(link)
            .arg(target)
            .status()
            .map_err(|error| format!("调用 mklink 失败：{error}"))?;
        if status.success() && link.exists() {
            Ok(())
        } else {
            Err(format!("mklink /J 退出码 {status}"))
        }
    }

    fn copy_dir_recursive(source: &Path, target: &Path) -> Result<(), String> {
        std::fs::create_dir_all(target)
            .map_err(|error| format!("创建 {} 失败：{error}", target.display()))?;
        let entries = std::fs::read_dir(source)
            .map_err(|error| format!("读取 {} 失败：{error}", source.display()))?;
        for entry in entries.flatten() {
            let source_path = entry.path();
            let target_path = target.join(entry.file_name());
            if source_path.is_dir() {
                copy_dir_recursive(&source_path, &target_path)?;
            } else {
                std::fs::copy(&source_path, &target_path)
                    .map_err(|error| format!("复制 {} 失败：{error}", source_path.display()))?;
            }
        }
        Ok(())
    }

    fn launch_via_system_task(session_id: u32, exe: &Path, args: &str) -> Result<(), String> {
        let (staged_exe, stage_dir) = stage_child_app()?;
        let launcher_exe = staged_exe.clone();
        let launcher_dir = stage_dir.clone();
        let result_path = launcher_result_path(session_id);
        for candidate in launcher_result_candidates(session_id) {
            let _ = std::fs::remove_file(&candidate);
        }
        // The child must also run from the stage directory: the protected-path binary
        // is created successfully but dies before main() (see stage_child_app).
        let launcher_args = format!(
            "--child-session-launcher --session {session_id} --exe \"{}\" --args \"{}\" --result \"{}\"",
            staged_exe.to_string_lossy(),
            args.replace('"', "\\\""),
            result_path.to_string_lossy()
        );
        let _ = exe;
        host_log(&format!(
            "launch_in_session: session #{session_id} SYSTEM launcher task; launcher={} cwd={} result={}",
            launcher_exe.display(),
            launcher_dir.display(),
            result_path.display()
        ));

        let _com = ComGuard::enter()?;
        let service: ITaskService =
            unsafe { CoCreateInstance(&TaskScheduler, None, CLSCTX_INPROC_SERVER) }
                .map_err(|e| format!("创建 TaskScheduler 服务失败：{e}"))?;
        let empty = VARIANT::default();
        unsafe { service.Connect(&empty, &empty, &empty, &empty) }
            .map_err(|e| format!("连接计划任务服务失败：{e}"))?;

        let folder = unsafe { service.GetFolder(&BSTR::from(r"\")) }
            .map_err(|e| format!("打开计划任务根目录失败：{e}"))?;
        let def = unsafe { service.NewTask(0) }
            .map_err(|e| format!("创建子会话启动任务定义失败：{e}"))?;

        let principal = unsafe { def.Principal() }.map_err(|e| format!("获取任务主体失败：{e}"))?;
        // The launcher must run as SYSTEM: only that token carries SeTcbPrivilege,
        // which cross-session CreateProcessAsUserW requires.
        unsafe { principal.SetUserId(&BSTR::from("SYSTEM")) }
            .map_err(|e| format!("设置任务用户失败：{e}"))?;
        unsafe { principal.SetLogonType(TASK_LOGON_SERVICE_ACCOUNT) }
            .map_err(|e| format!("设置任务登录类型失败：{e}"))?;
        unsafe { principal.SetRunLevel(TASK_RUNLEVEL_HIGHEST) }
            .map_err(|e| format!("设置任务权限等级失败：{e}"))?;
        host_log(&format!(
            "launch_in_session: session #{session_id} principal user_id='SYSTEM' logon=SERVICE_ACCOUNT runlevel=HIGHEST"
        ));

        let settings = unsafe { def.Settings() }.map_err(|e| format!("获取任务设置失败：{e}"))?;
        unsafe {
            let _ = settings.SetEnabled(VARIANT_TRUE);
            let _ = settings.SetAllowDemandStart(VARIANT_TRUE);
            let _ = settings.SetDisallowStartIfOnBatteries(VARIANT_FALSE);
            let _ = settings.SetStopIfGoingOnBatteries(VARIANT_FALSE);
            let _ = settings.SetExecutionTimeLimit(&BSTR::from("PT0S"));
            let _ = settings.SetMultipleInstances(TASK_INSTANCES_PARALLEL);
            // Default Task Scheduler priority is 7 (Below Normal + Low IO); 4 = Normal priority.
            let _ = settings.SetPriority(4);
        }

        let actions = unsafe { def.Actions() }.map_err(|e| format!("获取任务动作列表失败：{e}"))?;
        let action = unsafe { actions.Create(TASK_ACTION_EXEC) }
            .map_err(|e| format!("创建执行动作失败：{e}"))?;
        let exec: IExecAction = action
            .cast()
            .map_err(|e| format!("转换 IExecAction 失败：{e}"))?;
        let exe_str = launcher_exe.to_string_lossy().into_owned();
        let workdir = launcher_dir.to_string_lossy().into_owned();
        unsafe {
            exec.SetPath(&BSTR::from(&exe_str))
                .map_err(|e| format!("设置启动路径失败：{e}"))?;
            exec.SetArguments(&BSTR::from(&launcher_args))
                .map_err(|e| format!("设置启动参数失败：{e}"))?;
            if !workdir.is_empty() {
                exec.SetWorkingDirectory(&BSTR::from(&workdir))
                    .map_err(|e| format!("设置工作目录失败：{e}"))?;
            }
        }

        let task_name = BSTR::from(LAUNCH_TASK_NAME);
        let registered = unsafe {
            folder.RegisterTaskDefinition(
                &task_name,
                &def,
                TASK_CREATE_OR_UPDATE.0,
                &empty,
                &empty,
                TASK_LOGON_SERVICE_ACCOUNT,
                &empty,
            )
        }
        .map_err(|e| format!("注册 SYSTEM 启动器任务失败：{e}"))?;

        let before_last_run = unsafe { registered.LastRunTime() }.unwrap_or(0.0);
        let before_last_result = unsafe { registered.LastTaskResult() }.unwrap_or(0);
        host_log(&format!(
            "launch_in_session: session #{session_id} task '{LAUNCH_TASK_NAME}' registered; before_last_run={} before_last_result={}",
            ole_date_text(before_last_run),
            last_result_text(before_last_result)
        ));

        // No session id: the launcher must run in session 0 so it holds SeTcbPrivilege.
        if let Err(error) = unsafe { registered.Run(&empty) } {
            let message = format!("启动 SYSTEM 启动器任务失败：{error}");
            host_log(&format!("launch_in_session: {message}"));
            return Err(message);
        }

        let exe_name = exe
            .file_name()
            .map(|name| name.to_string_lossy().into_owned())
            .unwrap_or_default();
        let mut launcher_message = String::new();
        for (index, wait_ms) in LAUNCHER_POLL_DELAYS_MS.iter().enumerate() {
            if *wait_ms > 0 {
                std::thread::sleep(std::time::Duration::from_millis(*wait_ms));
            }
            let Some(value) = read_launcher_result(session_id) else {
                continue;
            };
            let ok = value.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
            let pid = value.get("pid").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
            launcher_message = value
                .get("message")
                .and_then(|v| v.as_str())
                .unwrap_or_default()
                .to_string();
            host_log(&format!(
                "launch_in_session: session #{session_id} launcher result[{index}] after={wait_ms}ms ok={ok} pid={pid} message={launcher_message}"
            ));
            if !ok {
                return Err(format!("SYSTEM 启动器失败：{launcher_message}"));
            }
            // Ground truth: the process must really exist in the target session.
            if let Some(found) = find_process_in_session(session_id, &exe_name) {
                let actual = process_session_id(found);
                if actual == Some(session_id) {
                    host_log(&format!(
                        "launch_in_session: session #{session_id} child IVA confirmed pid={found} (launcher pid={pid}, verified session={actual:?})"
                    ));
                    return Ok(());
                }
                host_log(&format!(
                    "launch_in_session: session #{session_id} pid={found} reported in session {actual:?}, not the target session"
                ));
            }
        }

        for wait_ms in PROCESS_PROBE_DELAYS_MS {
            if wait_ms > 0 {
                std::thread::sleep(std::time::Duration::from_millis(wait_ms));
            }
            if let Some(found) = find_process_in_session(session_id, &exe_name) {
                let actual = process_session_id(found);
                if actual == Some(session_id) {
                    host_log(&format!(
                        "launch_in_session: session #{session_id} child IVA confirmed pid={found} (late probe, verified session={actual:?})"
                    ));
                    return Ok(());
                }
            }
        }

        let message = if launcher_message.is_empty() {
            format!(
                "SYSTEM 启动器未在 {}ms 内返回结果（result={}）",
                LAUNCHER_POLL_DELAYS_MS.iter().sum::<u64>(),
                result_path.display()
            )
        } else {
            format!(
                "SYSTEM 启动器已返回（{launcher_message}），但子会话 #{session_id} 中未检测到 IVA 进程"
            )
        };
        host_log(&format!("launch_in_session: {message}"));
        Err(message)

        // NOTE: Never call folder.DeleteTask while the launched app is running —
        // Windows Task Scheduler immediately terminates running instances of deleted tasks!
        // The reusable task definition is cleaned up when the child session logs off.
    }

    /// Fallback launch path: duplicate the interactive user token of the target
    /// session and start IVA through `CreateProcessAsUserW` with an explicit
    /// environment block. Gated by `child_session.launch_via_wts` (default off).
    ///
    /// TODO(child-session-wts): keep this opt-in until P0-1 evidence proves the
    /// scheduled-task path is accepted but the process never starts
    /// (`LastTaskResult != 0` or a persistent "pending" state). The host must run
    /// with SeTcbPrivilege (typically SYSTEM) for `WTSQueryUserToken` to succeed.
    pub fn launch_in_session_via_wts(
        session_id: u32,
        exe: &Path,
        args: &str,
    ) -> Result<(), String> {
        if session_id == 0 || session_id == u32::MAX {
            return Err(format!("无效的子会话 ID：{session_id}"));
        }

        let mut user_token = HANDLE::default();
        if let Err(error) = unsafe { WTSQueryUserToken(session_id, &mut user_token) } {
            let code = unsafe { GetLastError() };
            let hint = if code.0 == 1314 {
                "（需要 SYSTEM/SeTcbPrivilege，当前宿主权限不足）"
            } else {
                ""
            };
            let message = format!(
                "WTSQueryUserToken(#{session_id}) 失败：{error}{hint}（GetLastError=0x{:08X}）",
                code.0
            );
            host_log(&format!("launch_in_session_via_wts: {message}"));
            return Err(message);
        }

        let mut primary_token = HANDLE::default();
        let duplicate = unsafe {
            DuplicateTokenEx(
                user_token,
                TOKEN_DUPLICATE | TOKEN_ASSIGN_PRIMARY | TOKEN_QUERY,
                None,
                SecurityImpersonation,
                TokenPrimary,
                &mut primary_token,
            )
        };
        let duplicate_error = unsafe { GetLastError() };
        let _ = unsafe { CloseHandle(user_token) };
        if let Err(error) = duplicate {
            let message = format!(
                "DuplicateTokenEx 失败：{error}（GetLastError=0x{:08X}）",
                duplicate_error.0
            );
            host_log(&format!("launch_in_session_via_wts: {message}"));
            return Err(message);
        }

        let created = create_process_as_user(primary_token, exe, args);
        let _ = unsafe { CloseHandle(primary_token) };
        match created {
            Ok(pid) => {
                host_log(&format!(
                    "launch_in_session_via_wts: session #{session_id} started pid={pid} exe={}",
                    exe.display()
                ));
                Ok(())
            }
            Err(error) => {
                let message = format!("在子会话 #{session_id} 中启动失败：{error}");
                host_log(&format!("launch_in_session_via_wts: {message}"));
                Err(message)
            }
        }
    }

    /// Build a Unicode environment block from the current process environment,
    /// backfilling the variables that a stripped scheduled-task environment can
    /// lose. Required by `CREATE_UNICODE_ENVIRONMENT`.
    fn build_environment_block() -> Vec<u16> {
        use std::collections::BTreeMap;
        let mut vars: BTreeMap<String, (String, String)> = BTreeMap::new();
        for (key, value) in std::env::vars_os() {
            let key = key.to_string_lossy().into_owned();
            let value = value.to_string_lossy().into_owned();
            if key.is_empty()
                || key.starts_with('=')
                || key.contains('=')
                || key.eq_ignore_ascii_case("SESSIONNAME")
            {
                continue;
            }
            vars.insert(key.to_ascii_uppercase(), (key, value));
        }

        let get = |name: &str| {
            vars.get(name)
                .map(|(_, value)| value.clone())
                .filter(|value| !value.is_empty())
        };
        let userprofile = get("USERPROFILE").or_else(|| {
            let drive = std::env::var_os("HOMEDRIVE")?;
            let path = std::env::var_os("HOMEPATH")?;
            Some(format!(
                "{}{}",
                drive.to_string_lossy(),
                path.to_string_lossy()
            ))
        });
        let localappdata = get("LOCALAPPDATA").or_else(|| {
            userprofile
                .as_ref()
                .map(|root| format!("{root}\\AppData\\Local"))
        });
        let appdata = get("APPDATA").or_else(|| {
            userprofile
                .as_ref()
                .map(|root| format!("{root}\\AppData\\Roaming"))
        });
        let temp =
            get("TEMP").unwrap_or_else(|| std::env::temp_dir().to_string_lossy().into_owned());
        let path = get("PATH").unwrap_or_else(|| r"C:\Windows\System32;C:\Windows".to_string());
        let system_root = get("SYSTEMROOT").unwrap_or_else(|| r"C:\Windows".to_string());

        for (key, value) in [
            ("USERPROFILE", userprofile),
            ("LOCALAPPDATA", localappdata),
            ("APPDATA", appdata),
            ("TEMP", Some(temp)),
            ("PATH", Some(path)),
            ("SystemRoot", Some(system_root)),
        ] {
            if let Some(value) = value.filter(|value| !value.is_empty()) {
                vars.insert(key.to_ascii_uppercase(), (key.to_string(), value));
            }
        }

        let mut block = Vec::new();
        for (_, (key, value)) in vars {
            block.extend(key.encode_utf16());
            block.push(u16::from(b'='));
            block.extend(value.encode_utf16());
            block.push(0);
        }
        block.push(0);
        block
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn task_result_classification_ignores_not_run_and_running() {
            assert!(!is_task_failure(0));
            assert!(!is_task_failure(TASK_RESULT_NOT_RUN));
            assert!(!is_task_failure(TASK_RESULT_RUNNING));
            assert!(is_task_failure(0xC0000135u32 as i32));
            assert!(is_task_failure(1));
        }

        #[test]
        fn stale_stage_entry_filter_keeps_active_and_flags_old_artifacts() {
            let active = "identityv-assistant.exe";
            assert!(!is_stale_stage_entry(active, active));
            assert!(!is_stale_stage_entry("engine", active));
            assert!(!is_stale_stage_entry("LICENSE", active));
            assert!(!is_stale_stage_entry("identityv-assistant-r1.exe", "identityv-assistant-r1.exe"));
            assert!(is_stale_stage_entry("engine.old-20261211", active));
            assert!(is_stale_stage_entry("identityv-assistant.exe.old-20261211", active));
            assert!(is_stale_stage_entry("identityv-assistant-r1.exe", active));
            assert!(is_stale_stage_entry("engine-foo-20261209", active));
        }
    }

    fn cleanup_launch_task() {
        let Ok(_com) = ComGuard::enter() else {
            return;
        };
        let Ok(service) = (unsafe {
            CoCreateInstance::<_, ITaskService>(&TaskScheduler, None, CLSCTX_INPROC_SERVER)
        }) else {
            return;
        };
        let empty = VARIANT::default();
        if unsafe { service.Connect(&empty, &empty, &empty, &empty) }.is_err() {
            return;
        }
        if let Ok(folder) = unsafe { service.GetFolder(&BSTR::from(r"\")) } {
            let _ = unsafe { folder.DeleteTask(&BSTR::from(LAUNCH_TASK_NAME), 0) };
        }
    }

    pub fn logoff_child_session(session_id: u32) -> Result<(), String> {
        if session_id == 0 || session_id == u32::MAX {
            cleanup_launch_task();
            return Ok(());
        }
        let res = unsafe { WTSLogoffSession(Some(WTS_CURRENT_SERVER_HANDLE), session_id, false) }
            .map_err(|e| format!("注销子会话 #{session_id} 失败：{e}"));
        cleanup_launch_task();
        res
    }

    pub fn create_desktop_shortcut(exe: &Path, args: &str) -> Result<String, String> {
        let _com = ComGuard::enter()?;
        let desktop_pwstr =
            unsafe { SHGetKnownFolderPath(&FOLDERID_Desktop, KF_FLAG_DEFAULT, None) }
                .map_err(|e| format!("无法获取桌面目录：{e}"))?;
        let desktop_str =
            unsafe { desktop_pwstr.to_string() }.map_err(|e| format!("解码桌面路径失败：{e}"))?;
        unsafe { CoTaskMemFree(Some(desktop_pwstr.0 as *const _)) };

        let shortcut_path = PathBuf::from(desktop_str).join("第五人格助手（桌面分身）.lnk");
        let link: IShellLinkW = unsafe { CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER) }
            .map_err(|e| format!("创建快捷方式对象失败：{e}"))?;

        let exe_w = wide(&exe.to_string_lossy());
        let args_w = wide(args);
        let dir_w = wide(
            &exe.parent()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_default(),
        );
        let desc_w = wide("在独立 Windows 桌面分身中启动第五人格助手（不占用前台键鼠）");
        let save_w = wide(&shortcut_path.to_string_lossy());

        unsafe {
            link.SetPath(PCWSTR(exe_w.as_ptr()))
                .map_err(|e| format!("设置快捷方式路径失败：{e}"))?;
            link.SetArguments(PCWSTR(args_w.as_ptr()))
                .map_err(|e| format!("设置快捷方式参数失败：{e}"))?;
            link.SetWorkingDirectory(PCWSTR(dir_w.as_ptr()))
                .map_err(|e| format!("设置快捷方式工作目录失败：{e}"))?;
            link.SetDescription(PCWSTR(desc_w.as_ptr()))
                .map_err(|e| format!("设置快捷方式说明失败：{e}"))?;
            let _ = link.SetIconLocation(PCWSTR(exe_w.as_ptr()), 0);
        }

        let persist: IPersistFile = link
            .cast()
            .map_err(|e| format!("获取 IPersistFile 失败：{e}"))?;
        unsafe { persist.Save(PCWSTR(save_w.as_ptr()), true) }
            .map_err(|e| format!("保存桌面快捷方式失败：{e}"))?;

        Ok(shortcut_path.to_string_lossy().into_owned())
    }
}

#[cfg(windows)]
pub use platform::{
    cleanup_old_child_instances, create_desktop_shortcut, find_process_in_session,
    launch_in_session, logoff_child_session, terminate_processes_in_session,
};

#[cfg(not(windows))]
pub fn find_process_in_session(_session_id: u32, _exe_name: &str) -> Option<u32> {
    None
}
#[cfg(not(windows))]
pub fn terminate_processes_in_session(_session_id: u32, _exe_names: &[&str]) -> Vec<u32> {
    Vec::new()
}
#[cfg(not(windows))]
pub fn launch_in_session(_session_id: u32, _exe: &Path, _args: &str) -> Result<(), String> {
    Err("桌面分身仅支持 Windows".into())
}
#[cfg(not(windows))]
pub fn launch_in_session_via_wts(_session_id: u32, _exe: &Path, _args: &str) -> Result<(), String> {
    Err("桌面分身仅支持 Windows".into())
}
#[cfg(not(windows))]
pub fn launch_in_session_via_process_token(
    _session_id: u32,
    _exe: &Path,
    _args: &str,
) -> Result<(), String> {
    Err("桌面分身仅支持 Windows".into())
}
#[cfg(not(windows))]
pub fn logoff_child_session(_session_id: u32) -> Result<(), String> {
    Ok(())
}
#[cfg(not(windows))]
pub fn create_desktop_shortcut(_exe: &Path, _args: &str) -> Result<String, String> {
    Err("桌面快捷方式仅支持 Windows".into())
}

