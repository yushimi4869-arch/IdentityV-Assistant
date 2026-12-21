//! SYSTEM-side launcher for the desktop-clone (桌面分身) child session.
//!
//! Cross-session process creation requires `SeTcbPrivilege`, which an elevated
//! administrator token does not hold. The host therefore registers a scheduled
//! task that runs *this* executable as `NT AUTHORITY\SYSTEM` (session 0) with
//! `--child-session-launcher`; from there `WTSQueryUserToken` +
//! `TokenLinkedToken` + `CreateProcessAsUserW` can place IVA inside the target
//! RDP session.
//!
//! The launcher is intentionally self-contained: it must not touch Tauri,
//! WebView2 or the user configuration, and it reports its outcome through a
//! JSON result file that the host polls.

use std::path::Path;

pub const ARG_LAUNCHER: &str = "--child-session-launcher";

#[derive(Debug, Default, Clone)]
pub struct LauncherRequest {
    pub session_id: u32,
    pub exe: String,
    pub args: String,
    pub result: String,
}

/// Returns `Some(request)` when `--child-session-launcher` is present.
pub fn parse_launcher_args<I, S>(args: I) -> Option<LauncherRequest>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut iter = args.into_iter().map(|item| item.as_ref().to_string());
    let mut found = false;
    let mut request = LauncherRequest::default();
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            ARG_LAUNCHER => found = true,
            "--session" => request.session_id = iter.next()?.trim().parse().ok()?,
            "--exe" => request.exe = iter.next()?,
            "--args" => request.args = iter.next().unwrap_or_default(),
            "--result" => request.result = iter.next()?,
            _ => {}
        }
    }
    if found && request.session_id != 0 && !request.exe.is_empty() && !request.result.is_empty() {
        Some(request)
    } else {
        None
    }
}

fn trace(line: &str) {
    use std::io::Write as _;
    let _ = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(r"C:\Windows\Temp\iva-launcher-trace.log")
        .and_then(|mut file| {
            writeln!(file, "{} {line}", chrono::Local::now().to_rfc3339())
        });
}

pub fn maybe_run_cli_launcher() -> Option<i32> {
    let raw: Vec<String> = std::env::args().collect();
    trace(&format!("main entered; argv={raw:?}"));
    let request = parse_launcher_args(raw.iter().skip(1))?;
    trace(&format!("parsed request={request:?}"));
    #[cfg(windows)]
    {
        Some(platform::run(request))
    }
    #[cfg(not(windows))]
    {
        let _ = request;
        Some(1)
    }
}

fn write_result(path: &str, ok: bool, pid: u32, message: &str) {
    use std::io::Write as _;
    trace(&format!("write_result path={path} ok={ok} pid={pid} msg={message}"));
    let payload = serde_json::json!({
        "ok": ok,
        "pid": pid,
        "message": message,
        "finished_at": chrono::Local::now().to_rfc3339(),
    });
    let text = payload.to_string();

    // The host's result path lives in the interactive user's temp directory, which
    // is not guaranteed to be writable from the SYSTEM launcher, so mirror the
    // payload into world-writable locations as well. The host polls all of them.
    let mut targets: Vec<std::path::PathBuf> = vec![std::path::PathBuf::from(path)];
    if let Some(name) = Path::new(path).file_name() {
        targets.push(std::path::PathBuf::from(r"C:\Windows\Temp").join(name));
        targets.push(std::path::PathBuf::from(r"C:\Users\Public").join(name));
    }

    let mut written: Vec<String> = Vec::new();
    for target in &targets {
        if let Some(parent) = target.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if std::fs::write(target, &text).is_ok() {
            written.push(target.display().to_string());
        }
    }

    let _ = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(r"C:\Windows\Temp\iva-launcher-trace.log")
        .and_then(|mut file| {
            writeln!(
                file,
                "{} ok={ok} pid={pid} written={written:?} msg={message}",
                chrono::Local::now().to_rfc3339()
            )
        });
}

#[cfg(windows)]
mod platform {
    use super::*;
    use std::ffi::c_void;
    use windows::{
        core::{PCWSTR, PWSTR},
        Win32::{
            Foundation::{CloseHandle, GetLastError, HANDLE},
            Security::{
                DuplicateTokenEx, GetTokenInformation, SecurityAnonymous, SecurityImpersonation,
                SetTokenInformation, TokenElevation, TokenIntegrityLevel, TokenLinkedToken,
                TokenMandatoryPolicy, TokenPrimary, TOKEN_ADJUST_DEFAULT, TOKEN_ASSIGN_PRIMARY,
                TOKEN_DUPLICATE, TOKEN_ELEVATION, TOKEN_MANDATORY_POLICY,
                TOKEN_MANDATORY_POLICY_ID, TOKEN_MANDATORY_POLICY_NEW_PROCESS_MIN,
                TOKEN_MANDATORY_POLICY_NO_WRITE_UP, TOKEN_QUERY,
            },
            System::{
                RemoteDesktop::WTSQueryUserToken,
                Threading::{
                    CreateProcessAsUserW, OpenProcess, OpenProcessToken, TerminateProcess,
                    CREATE_UNICODE_ENVIRONMENT, PROCESS_INFORMATION,
                    PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE, STARTF_USESHOWWINDOW,
                    STARTUPINFOW,
                },
            },
            UI::WindowsAndMessaging::SW_SHOWNORMAL,
        },
    };

    #[link(name = "userenv")]
    extern "system" {
        fn CreateEnvironmentBlock(
            lp_environment: *mut *mut c_void,
            h_token: HANDLE,
            b_inherit: i32,
        ) -> i32;
        fn DestroyEnvironmentBlock(lp_environment: *const c_void) -> i32;
    }

    fn wide(value: &str) -> Vec<u16> {
        value.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn linked_token(token: HANDLE) -> Option<HANDLE> {
        let mut handle = HANDLE::default();
        let mut returned = 0u32;
        let ok = unsafe {
            GetTokenInformation(
                token,
                TokenLinkedToken,
                Some(&mut handle as *mut HANDLE as *mut c_void),
                std::mem::size_of::<HANDLE>() as u32,
                &mut returned,
            )
        };
        if ok.is_ok() && !handle.is_invalid() {
            Some(handle)
        } else {
            None
        }
    }

    fn token_is_elevated(token: HANDLE) -> bool {
        let mut info = TOKEN_ELEVATION { TokenIsElevated: 0 };
        let mut returned = 0u32;
        let ok = unsafe {
            GetTokenInformation(
                token,
                TokenElevation,
                Some(&mut info as *mut TOKEN_ELEVATION as *mut c_void),
                std::mem::size_of::<TOKEN_ELEVATION>() as u32,
                &mut returned,
            )
        };
        ok.is_ok() && info.TokenIsElevated != 0
    }

    /// Integrity RID of a token: 0x2000 medium, 0x3000 high, 0x4000 system.
    fn token_integrity(token: HANDLE) -> Option<u32> {
        let mut size = 0u32;
        let _ = unsafe {
            GetTokenInformation(token, TokenIntegrityLevel, None, 0, &mut size)
        };
        if size == 0 {
            return None;
        }
        let mut buffer = vec![0u8; size as usize];
        let ok = unsafe {
            GetTokenInformation(
                token,
                TokenIntegrityLevel,
                Some(buffer.as_mut_ptr() as *mut c_void),
                size,
                &mut size,
            )
        };
        if ok.is_err() {
            return None;
        }
        // TOKEN_MANDATORY_LABEL { SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; } }
        let base = buffer.as_ptr() as usize;
        let sid = unsafe { *(base as *const usize) } as *const u8;
        if sid.is_null() {
            return None;
        }
        let count = unsafe { *sid.add(1) } as usize;
        if count == 0 {
            return None;
        }
        Some(unsafe { *(sid.add(8 + (count - 1) * 4) as *const u32) })
    }

    /// `TokenMandatoryPolicy` bits: `NEW_PROCESS_MIN` makes every child process run at
    /// `min(parent IL, executable file IL)`. The elevated UAC-linked token returned by
    /// `TokenLinkedToken` carries that bit, while files in the app directory have no
    /// explicit High label (effective Medium). The result: the child IVA is High but
    /// every engine it spawns silently drops to Medium (UIPI then drops all game input).
    fn mandatory_policy(token: HANDLE) -> Option<u32> {
        let mut info = TOKEN_MANDATORY_POLICY::default();
        let mut returned = 0u32;
        let ok = unsafe {
            GetTokenInformation(
                token,
                TokenMandatoryPolicy,
                Some(&mut info as *mut TOKEN_MANDATORY_POLICY as *mut c_void),
                std::mem::size_of::<TOKEN_MANDATORY_POLICY>() as u32,
                &mut returned,
            )
        };
        ok.ok().map(|_| info.Policy.0)
    }

    /// Drop `NEW_PROCESS_MIN` from the duplicated token so children inherit High.
    /// Requires `SeTcbPrivilege`, which only the SYSTEM launcher holds.
    fn normalize_mandatory_policy(token: HANDLE, notes: &mut Vec<String>, label: &str) {
        let Some(policy) = mandatory_policy(token) else {
            return;
        };
        if policy & TOKEN_MANDATORY_POLICY_NEW_PROCESS_MIN.0 == 0 {
            return;
        }
        let desired = TOKEN_MANDATORY_POLICY {
            Policy: TOKEN_MANDATORY_POLICY_ID(TOKEN_MANDATORY_POLICY_NO_WRITE_UP.0),
        };
        let result = unsafe {
            SetTokenInformation(
                token,
                TokenMandatoryPolicy,
                &desired as *const TOKEN_MANDATORY_POLICY as *const c_void,
                std::mem::size_of::<TOKEN_MANDATORY_POLICY>() as u32,
            )
        };
        match result {
            Ok(()) => notes.push(format!(
                "{label}：TokenMandatoryPolicy 0x{policy:X} → 0x{:X}（已去掉 NEW_PROCESS_MIN）",
                desired.Policy.0
            )),
            Err(error) => {
                let code = unsafe { GetLastError() };
                notes.push(format!(
                    "{label}：清理 NEW_PROCESS_MIN 失败：{error}（0x{:08X}）",
                    code.0
                ));
            }
        }
    }

    fn process_integrity(pid: u32) -> Option<u32> {
        unsafe {
            let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
            let mut token = HANDLE::default();
            let opened = OpenProcessToken(process, TOKEN_QUERY, &mut token);
            let _ = CloseHandle(process);
            opened.ok()?;
            let value = token_integrity(token);
            let _ = CloseHandle(token);
            value
        }
    }

    fn terminate(pid: u32) {
        unsafe {
            if let Ok(process) = OpenProcess(PROCESS_TERMINATE, false, pid) {
                let _ = TerminateProcess(process, 1);
                let _ = CloseHandle(process);
            }
        }
    }
    pub fn run(request: LauncherRequest) -> i32 {
        let mut notes: Vec<String> = Vec::new();
        let mut token = HANDLE::default();
        let queried = unsafe { WTSQueryUserToken(request.session_id, &mut token) };
        if let Err(error) = queried {
            let code = unsafe { GetLastError() };
            let message = format!(
                "WTSQueryUserToken(session {}) 失败：{error}（0x{:08X}）",
                request.session_id, code.0
            );
            write_result(&request.result, false, 0, &message);
            return 2;
        }

        // IVA's manifest is requireAdministrator, so the filtered token returned by
        // WTSQueryUserToken cannot start it (ERROR_ELEVATION_REQUIRED / 740). The
        // UAC-linked token is the elevated one.
        let mut sources: Vec<(HANDLE, &'static str)> = Vec::new();
        if let Some(linked) = linked_token(token) {
            sources.push((linked, "linked"));
        }
        sources.push((token, "base"));

        for (source, label) in sources.iter().copied() {
            for level in [SecurityImpersonation, SecurityAnonymous] {
                let mut primary = HANDLE::default();
                let duplicated = unsafe {
                    DuplicateTokenEx(
                        source,
                        TOKEN_DUPLICATE
                            | TOKEN_ASSIGN_PRIMARY
                            | TOKEN_QUERY
                            | TOKEN_ADJUST_DEFAULT,
                        None,
                        level,
                        TokenPrimary,
                        &mut primary,
                    )
                };
                if let Err(error) = duplicated {
                    let code = unsafe { GetLastError() };
                    notes.push(format!(
                        "DuplicateTokenEx({label} {level:?}) 失败：{error}（0x{:08X}）",
                        code.0
                    ));
                    continue;
                }

                // The same elevated linked token can still stamp `NEW_PROCESS_MIN`
                // onto its children; normalize it before creating the child IVA.
                normalize_mandatory_policy(primary, &mut notes, label);

                match create_process(primary, &request) {
                    Ok(pid) => {
                        let _ = unsafe { CloseHandle(primary) };
                        for (handle, _) in sources.iter() {
                            let _ = unsafe { CloseHandle(*handle) };
                        }
                        let _ = unsafe { CloseHandle(token) };
                        let mut message =
                            format!("已在会话 #{} 启动 pid={pid}（{label} {level:?}）", request.session_id);
                        if !notes.is_empty() {
                            message.push_str(&format!("；先前失败：{}", notes.join("；")));
                        }
                        write_result(&request.result, true, pid, &message);
                        return 0;
                    }
                    Err(error) => notes.push(format!("{label} {level:?}：{error}")),
                }
                let _ = unsafe { CloseHandle(primary) };
            }
        }

        for (handle, _) in sources.iter() {
            let _ = unsafe { CloseHandle(*handle) };
        }
        let _ = unsafe { CloseHandle(token) };
        let message = format!(
            "SYSTEM 启动器在会话 #{} 失败：{}",
            request.session_id,
            notes.join("；")
        );
        write_result(&request.result, false, 0, &message);
        3
    }

    fn create_process(primary: HANDLE, request: &LauncherRequest) -> Result<u32, String> {
        let exe_text = request.exe.clone();
        let exe_wide = wide(&exe_text);
        let mut command_line = wide(&if request.args.trim().is_empty() {
            format!("\"{exe_text}\"")
        } else {
            format!("\"{exe_text}\" {}", request.args)
        });
        let desktop = wide("winsta0\\default");
        let workdir = Path::new(&exe_text)
            .parent()
            .map(|path| wide(&path.to_string_lossy()))
            .unwrap_or_default();

        let mut environment: *mut c_void = std::ptr::null_mut();
        let has_env =
            unsafe { CreateEnvironmentBlock(&mut environment, primary, 0) } != 0;
        if !has_env {
            environment = std::ptr::null_mut();
        }

        let startup = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            lpDesktop: PWSTR(desktop.as_ptr() as *mut u16),
            dwFlags: STARTF_USESHOWWINDOW,
            wShowWindow: SW_SHOWNORMAL.0 as u16,
            ..Default::default()
        };
        let mut process_info = PROCESS_INFORMATION::default();

        // `lpCurrentDirectory` is deliberately left NULL: the app directory carries an
        // inherited `Everyone: DeleteSubdirectoriesAndFiles Deny` ACE, and passing it
        // as the working directory made CreateProcessAsUserW fail with ACCESS_DENIED.
        let _ = &workdir;
        let created = unsafe {
            CreateProcessAsUserW(
                Some(primary),
                PCWSTR(exe_wide.as_ptr()),
                Some(PWSTR(command_line.as_mut_ptr())),
                None,
                None,
                false,
                CREATE_UNICODE_ENVIRONMENT,
                Some(environment as *const c_void),
                PCWSTR::null(),
                &startup,
                &mut process_info,
            )
        };

        if !environment.is_null() {
            let _ = unsafe { DestroyEnvironmentBlock(environment as *const c_void) };
        }

        if let Err(error) = created {
            let code = unsafe { GetLastError() };
            return Err(format!(
                "CreateProcessAsUserW 失败：{error}（0x{:08X}）",
                code.0
            ));
        }
        let pid = process_info.dwProcessId;
        let _ = unsafe { CloseHandle(process_info.hThread) };
        let _ = unsafe { CloseHandle(process_info.hProcess) };
        Ok(pid)
    }
}
