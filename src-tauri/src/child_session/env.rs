use super::types::{
    parse_child_cli_flags, ChildSessionEnvReport, EnvCheckItem, RuntimeSessionInfo,
};

#[cfg(windows)]
mod platform {
    use super::*;
    use std::path::Path;
    use windows::{
        core::{w, BOOL, PWSTR},
        Win32::{
            Foundation::CloseHandle,
            System::{
                RemoteDesktop::{
                    ProcessIdToSessionId, WTSClientProtocolType, WTSEnableChildSessions,
                    WTSFreeMemory, WTSGetChildSessionId, WTSIsChildSessionsEnabled,
                    WTSQuerySessionInformationW, WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION,
                },
                Services::{
                    CloseServiceHandle, OpenSCManagerW, OpenServiceW, QueryServiceStatus,
                    StartServiceW, SC_MANAGER_CONNECT, SERVICE_QUERY_STATUS, SERVICE_RUNNING,
                    SERVICE_START, SERVICE_STATUS,
                },
                Threading::{GetCurrentProcessId, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION},
            },
        },
    };
    use winreg::{
        enums::{HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, KEY_WRITE},
        RegKey,
    };

    pub fn current_session_id() -> u32 {
        let mut sid = 0u32;
        unsafe {
            let _ = ProcessIdToSessionId(GetCurrentProcessId(), &mut sid);
        }
        sid
    }

    pub fn is_rdp_session() -> bool {
        let mut buffer = PWSTR::null();
        let mut bytes = 0u32;
        let ok = unsafe {
            WTSQuerySessionInformationW(
                Some(WTS_CURRENT_SERVER_HANDLE),
                WTS_CURRENT_SESSION,
                WTSClientProtocolType,
                &mut buffer,
                &mut bytes,
            )
        };
        if ok.is_err() || buffer.is_null() || bytes < 2 {
            return false;
        }
        let protocol = unsafe { *(buffer.0 as *const u16) };
        unsafe { WTSFreeMemory(buffer.0 as *mut _) };
        protocol == 2
    }

    pub fn active_child_session_id() -> Option<u32> {
        let mut sid = u32::MAX;
        let ok = unsafe { WTSGetChildSessionId(&mut sid) };
        if ok.as_bool() && sid != u32::MAX && sid != 0 {
            Some(sid)
        } else {
            None
        }
    }

    pub fn is_process_alive(pid: u32) -> bool {
        if pid == 0 {
            return false;
        }
        let Ok(handle) = (unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) })
        else {
            return false;
        };
        let mut code = 0u32;
        let ok =
            unsafe { windows::Win32::System::Threading::GetExitCodeProcess(handle, &mut code) };
        let _ = unsafe { CloseHandle(handle) };
        ok.is_ok() && code == 259 // STILL_ACTIVE
    }

    fn read_edition() -> (String, String, bool) {
        let hklm = RegKey::predef(HKEY_LOCAL_MACHINE);
        let key =
            hklm.open_subkey_with_flags(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", KEY_READ);
        let Ok(key) = key else {
            return ("Unknown".into(), "Windows".into(), true);
        };
        let edition: String = key.get_value("EditionID").unwrap_or_default();
        let product: String = key
            .get_value("ProductName")
            .unwrap_or_else(|_| edition.clone());
        let is_home = edition.to_ascii_lowercase().starts_with("core");
        (edition, product, !is_home)
    }

    fn read_rdp_enabled() -> bool {
        RegKey::predef(HKEY_LOCAL_MACHINE)
            .open_subkey_with_flags(
                r"SYSTEM\CurrentControlSet\Control\Terminal Server",
                KEY_READ,
            )
            .and_then(|k| k.get_value::<u32, _>("fDenyTSConnections"))
            .map(|v| v == 0)
            .unwrap_or(false)
    }

    fn is_term_service_running() -> bool {
        let Ok(scm) = (unsafe { OpenSCManagerW(None, None, SC_MANAGER_CONNECT) }) else {
            return false;
        };
        let running = match unsafe { OpenServiceW(scm, w!("TermService"), SERVICE_QUERY_STATUS) } {
            Ok(svc) => {
                let mut status = SERVICE_STATUS::default();
                let ok = unsafe { QueryServiceStatus(svc, &mut status) }.is_ok()
                    && status.dwCurrentState == SERVICE_RUNNING;
                let _ = unsafe { CloseServiceHandle(svc) };
                ok
            }
            Err(_) => false,
        };
        let _ = unsafe { CloseServiceHandle(scm) };
        running
    }

    fn child_sessions_enabled() -> bool {
        let mut enabled = BOOL(0);
        unsafe { WTSIsChildSessionsEnabled(&mut enabled) }.as_bool() && enabled.as_bool()
    }

    fn read_suppress_when_minimized() -> Option<u32> {
        RegKey::predef(HKEY_CURRENT_USER)
            .open_subkey_with_flags(r"Software\Microsoft\Terminal Server Client", KEY_READ)
            .and_then(|k| k.get_value::<u32, _>("RemoteDesktop_SuppressWhenMinimized"))
            .ok()
    }

    fn detect_termsrv_conflict() -> Option<String> {
        let dll: String = RegKey::predef(HKEY_LOCAL_MACHINE)
            .open_subkey_with_flags(
                r"SYSTEM\CurrentControlSet\Services\TermService\Parameters",
                KEY_READ,
            )
            .and_then(|k| k.get_value("ServiceDll"))
            .unwrap_or_default();
        let lower = dll.to_ascii_lowercase();
        if lower.is_empty() || lower.ends_with("termsrv.dll") {
            None
        } else {
            Some(dll)
        }
    }

    pub fn check_environment(in_child_session: bool) -> ChildSessionEnvReport {
        let mut items = Vec::new();
        let (edition, product, edition_ok) = read_edition();
        items.push(EnvCheckItem {
            id: "windows_edition".into(),
            label_zh: "Windows 版本支持".into(),
            label_en: "Windows edition".into(),
            status: if edition_ok { "ok" } else { "error" }.into(),
            detail_zh: if edition_ok {
                format!("{product}（{edition}），原生支持官方子会话")
            } else {
                format!("检测到家庭版（{edition}），Windows 家庭版不含远程桌面服务端，无法使用官方子会话")
            },
            detail_en: if edition_ok {
                format!("{product} ({edition}) supports official Child Sessions")
            } else {
                format!("Home edition ({edition}) does not include Remote Desktop Host")
            },
            fixable: false,
        });

        let rdp_on = read_rdp_enabled();
        let svc_on = is_term_service_running();
        items.push(EnvCheckItem {
            id: "rdp_service".into(),
            label_zh: "远程桌面服务".into(),
            label_en: "Remote Desktop service".into(),
            status: if rdp_on && svc_on { "ok" } else { "warn" }.into(),
            detail_zh: if rdp_on && svc_on {
                "系统远程桌面已启用，TermService 运行中".into()
            } else if !rdp_on {
                "系统远程桌面未启用，可点击「一键补齐环境」开启".into()
            } else {
                "TermService 服务未运行，可点击「一键补齐环境」启动".into()
            },
            detail_en: if rdp_on && svc_on {
                "Remote Desktop enabled and TermService is running".into()
            } else {
                "Remote Desktop or TermService is inactive; click Auto-fix to enable".into()
            },
            fixable: !(rdp_on && svc_on),
        });

        let cs_on = child_sessions_enabled();
        items.push(EnvCheckItem {
            id: "child_sessions".into(),
            label_zh: "系统子会话开关".into(),
            label_en: "Windows Child Sessions".into(),
            status: if cs_on { "ok" } else { "warn" }.into(),
            detail_zh: if cs_on {
                "WTSEnableChildSessions 已开启".into()
            } else {
                "尚未开启系统子会话，点击「一键补齐环境」即可通过官方 API 开启".into()
            },
            detail_en: if cs_on {
                "WTSEnableChildSessions is enabled".into()
            } else {
                "Child Sessions not enabled yet; click Auto-fix to enable via WTS API".into()
            },
            fixable: !cs_on,
        });

        let suppress = read_suppress_when_minimized();
        let suppress_ok = suppress == Some(2);
        items.push(EnvCheckItem {
            id: "suppress_minimized".into(),
            label_zh: "后台隐藏不断流".into(),
            label_en: "Keep rendering when hidden".into(),
            status: if suppress_ok { "ok" } else { "warn" }.into(),
            detail_zh: if suppress_ok {
                "已配置 RemoteDesktop_SuppressWhenMinimized = 2，最小化/隐藏不冻结画面".into()
            } else {
                "未配置最小化不断流（建议补齐，否则隐藏预览窗后脚本可能黑屏）".into()
            },
            detail_en: if suppress_ok {
                "RemoteDesktop_SuppressWhenMinimized = 2 is configured".into()
            } else {
                "RemoteDesktop_SuppressWhenMinimized is not set to 2; click Auto-fix".into()
            },
            fixable: !suppress_ok,
        });

        let dlls_ok = Path::new(r"C:\Windows\System32\mstscax.dll").is_file()
            && Path::new(r"C:\Windows\System32\atl.dll").is_file();
        items.push(EnvCheckItem {
            id: "native_controls".into(),
            label_zh: "系统原生 RDP 组件".into(),
            label_en: "Native RDP ActiveX controls".into(),
            status: if dlls_ok { "ok" } else { "error" }.into(),
            detail_zh: if dlls_ok {
                "mstscax.dll 与 atl.dll 均已就绪".into()
            } else {
                "缺少系统组件 mstscax.dll 或 atl.dll，无法宿主分身画面".into()
            },
            detail_en: if dlls_ok {
                "mstscax.dll and atl.dll are present".into()
            } else {
                "System mstscax.dll or atl.dll is missing".into()
            },
            fixable: false,
        });

        let conflict = detect_termsrv_conflict();
        items.push(EnvCheckItem {
            id: "rdp_conflict".into(),
            label_zh: "无第三方 RDP 补丁冲突".into(),
            label_en: "No third-party RDP patch conflict".into(),
            status: if conflict.is_none() { "ok" } else { "error" }.into(),
            detail_zh: match &conflict {
                None => "TermService 使用原生 termsrv.dll，无 RDPWrap/SuperRDP 冲突".into(),
                Some(dll) => format!("检测到第三方 ServiceDll（{dll}），与微软官方子会话冲突，请先还原原生远程桌面服务"),
            },
            detail_en: match &conflict {
                None => "TermService uses stock termsrv.dll".into(),
                Some(dll) => format!("Custom ServiceDll detected ({dll}); conflicts with Child Sessions"),
            },
            fixable: false,
        });

        let has_error = items.iter().any(|i| i.status == "error");
        let can_auto_fix = items.iter().any(|i| i.fixable);
        let ready = !has_error && !can_auto_fix;
        ChildSessionEnvReport {
            ready,
            can_auto_fix,
            in_child_session,
            current_session_id: current_session_id(),
            items,
        }
    }

    pub fn prepare_environment() -> Result<(), String> {
        let (_, _, edition_ok) = read_edition();
        if !edition_ok {
            return Err("当前系统为 Windows 家庭版，不支持官方远程桌面子会话".into());
        }
        if let Some(dll) = detect_termsrv_conflict() {
            return Err(format!(
                "检测到第三方远程桌面补丁（{dll}），请先卸载后再使用桌面分身"
            ));
        }
        if !read_rdp_enabled() {
            let key = RegKey::predef(HKEY_LOCAL_MACHINE)
                .open_subkey_with_flags(
                    r"SYSTEM\CurrentControlSet\Control\Terminal Server",
                    KEY_WRITE,
                )
                .map_err(|e| format!("无法开启系统远程桌面设置（需要管理员权限）：{e}"))?;
            key.set_value("fDenyTSConnections", &0u32)
                .map_err(|e| format!("写入 fDenyTSConnections 失败：{e}"))?;
        }
        if !is_term_service_running() {
            let scm = unsafe { OpenSCManagerW(None, None, SC_MANAGER_CONNECT) }
                .map_err(|e| format!("无法连接服务管理器：{e}"))?;
            let start_res = match unsafe { OpenServiceW(scm, w!("TermService"), SERVICE_START) } {
                Ok(svc) => {
                    let r = unsafe { StartServiceW(svc, None) };
                    let _ = unsafe { CloseServiceHandle(svc) };
                    r.map_err(|e| format!("启动 TermService 失败：{e}"))
                }
                Err(e) => Err(format!("无法打开 TermService：{e}")),
            };
            let _ = unsafe { CloseServiceHandle(scm) };
            start_res?;
        }
        if !child_sessions_enabled() {
            if !unsafe { WTSEnableChildSessions(true) }.as_bool() {
                return Err(format!(
                    "开启系统子会话失败（WTSEnableChildSessions，错误码 {:?}）",
                    unsafe { windows::Win32::Foundation::GetLastError() }
                ));
            }
        }
        ensure_suppress_when_minimized()?;
        Ok(())
    }

    pub fn ensure_suppress_when_minimized() -> Result<(), String> {
        let (key, _) = RegKey::predef(HKEY_CURRENT_USER)
            .create_subkey(r"Software\Microsoft\Terminal Server Client")
            .map_err(|e| format!("打开 Terminal Server Client 注册表失败：{e}"))?;
        key.set_value("RemoteDesktop_SuppressWhenMinimized", &2u32)
            .map_err(|e| format!("写入 RemoteDesktop_SuppressWhenMinimized 失败：{e}"))?;
        key.set_value("Allow Background Input", &1u32)
            .map_err(|e| format!("写入 Allow Background Input 失败：{e}"))?;
        Ok(())
    }
}

pub fn detect_runtime_session() -> RuntimeSessionInfo {
    let (flag_in_child, auto_launch_game, auto_start_journal, auto_start_mode) =
        super::types::parse_child_cli_flags_with_mode(std::env::args().skip(1));
    #[cfg(windows)]
    {
        let sid = platform::current_session_id();
        let in_child_session = flag_in_child || platform::is_rdp_session();
        let mode = if in_child_session {
            auto_start_mode
        } else {
            super::types::AUTO_START_OFF.into()
        };
        RuntimeSessionInfo {
            in_child_session,
            session_id: sid,
            auto_launch_game: in_child_session && auto_launch_game,
            auto_start_journal: in_child_session && auto_start_journal,
            auto_start_mode: mode,
        }
    }
    #[cfg(not(windows))]
    {
        RuntimeSessionInfo {
            in_child_session: flag_in_child,
            session_id: 0,
            auto_launch_game: false,
            auto_start_journal: false,
            auto_start_mode: super::types::AUTO_START_OFF.into(),
        }
    }
}

#[cfg(windows)]
pub use platform::{
    active_child_session_id, check_environment, ensure_suppress_when_minimized, is_process_alive,
    prepare_environment,
};

#[cfg(not(windows))]
pub fn active_child_session_id() -> Option<u32> {
    None
}
#[cfg(not(windows))]
pub fn is_process_alive(_pid: u32) -> bool {
    false
}
#[cfg(not(windows))]
pub fn check_environment(in_child_session: bool) -> ChildSessionEnvReport {
    ChildSessionEnvReport {
        ready: false,
        can_auto_fix: false,
        in_child_session,
        current_session_id: 0,
        items: vec![],
    }
}
#[cfg(not(windows))]
pub fn prepare_environment() -> Result<(), String> {
    Err("桌面分身仅支持 Windows".into())
}
#[cfg(not(windows))]
pub fn ensure_suppress_when_minimized() -> Result<(), String> {
    Ok(())
}

