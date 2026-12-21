//! Focus the game window before task start and inspect foreground/window state.

use serde_json::Value;
use tauri::AppHandle;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Candidate {
    pub hwnd: isize,
    pub minimized: bool,
    pub area: i64,
}

fn window_section(settings: &Value) -> Option<&serde_json::Map<String, Value>> {
    settings
        .get("game_window")
        .or_else(|| settings.get("window"))
        .and_then(Value::as_object)
}

pub(crate) fn focus_game_on_start_enabled(settings: &Value) -> bool {
    window_section(settings)
        .and_then(|section| section.get("focus_game_on_start"))
        .and_then(Value::as_bool)
        .unwrap_or(true)
}

pub(crate) fn eligible_game_window(
    settings: &Value,
    process_name: &str,
    title: &str,
    class_name: &str,
    process_id: u32,
    own_process_id: u32,
) -> bool {
    if process_id == 0 || process_id == own_process_id {
        return false;
    }
    let Some(section) = window_section(settings) else {
        return false;
    };
    let names = section.get("process_names").and_then(Value::as_array);
    if let Some(names) = names.filter(|items| !items.is_empty()) {
        return names
            .iter()
            .filter_map(Value::as_str)
            .any(|name| name.eq_ignore_ascii_case(process_name));
    }
    let title_lower = title.to_lowercase();
    let title_hit = section
        .get("title_contains")
        .and_then(Value::as_array)
        .is_some_and(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .any(|part| !part.is_empty() && title_lower.contains(&part.to_lowercase()))
        });
    let class_hit = section
        .get("class_names")
        .and_then(Value::as_array)
        .is_some_and(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .any(|name| !name.is_empty() && name.eq_ignore_ascii_case(class_name))
        });
    title_hit || class_hit
}

pub(crate) fn best_candidate_info(candidates: &[Candidate]) -> Option<Candidate> {
    candidates
        .iter()
        .copied()
        .max_by_key(|candidate| (!candidate.minimized, candidate.area))
}

pub(crate) fn best_candidate(candidates: &[Candidate]) -> Option<isize> {
    best_candidate_info(candidates).map(|candidate| candidate.hwnd)
}

#[cfg(windows)]
pub(crate) fn foreground_hwnd() -> Option<isize> {
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;
    let hwnd = unsafe { GetForegroundWindow() };
    (!hwnd.is_invalid() && !hwnd.0.is_null()).then_some(hwnd.0 as isize)
}

#[cfg(not(windows))]
pub(crate) fn foreground_hwnd() -> Option<isize> {
    None
}

pub(crate) fn focus_game_for_task_start(app: &AppHandle) {
    let settings = match crate::config::load() {
        Ok(settings) => settings,
        Err(_) => return,
    };
    if !focus_game_on_start_enabled(&settings) {
        return;
    }
    match focus_game_window(&settings) {
        Ok(Some(hwnd)) => crate::logs::record(
            app,
            "info",
            "window.focus",
            "启动任务前已聚焦游戏窗口 / Focused game window before starting task",
            serde_json::json!({"hwnd": hwnd}),
        ),
        Ok(None) => crate::logs::record(
            app,
            "info",
            "window.focus",
            "启动任务前未找到游戏窗口，继续启动 / Game window not found before start; continuing",
            serde_json::json!({}),
        ),
        Err(error) => crate::logs::record(
            app,
            "warning",
            "window.focus",
            "启动任务前聚焦游戏窗口失败，继续启动 / Could not focus the game window; continuing",
            serde_json::json!({"error": error}),
        ),
    }
}

#[cfg(windows)]
pub(crate) fn focus_game_window(settings: &Value) -> Result<Option<isize>, String> {
    native::focus_game_window(settings)
}

#[cfg(not(windows))]
pub(crate) fn focus_game_window(_settings: &Value) -> Result<Option<isize>, String> {
    Ok(None)
}

/// Locate the best game window without bringing it to the foreground. Used for
/// the manual overlay preview when the engine is not running and therefore
/// cannot supply `window_health` geometry.
#[cfg(windows)]
pub(crate) fn find_game_window(settings: &Value) -> Result<Option<Candidate>, String> {
    native::find_game_window(settings)
}

#[cfg(not(windows))]
pub(crate) fn find_game_window(_settings: &Value) -> Result<Option<Candidate>, String> {
    Ok(None)
}

#[cfg(windows)]
mod native {
    use super::*;
    use windows::{
        core::{BOOL, PWSTR},
        Win32::{
            Foundation::{CloseHandle, HWND, LPARAM, RECT},
            System::Threading::{
                OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32,
                PROCESS_QUERY_LIMITED_INFORMATION,
            },
            UI::WindowsAndMessaging::{
                BringWindowToTop, EnumWindows, GetClassNameW, GetClientRect, GetForegroundWindow,
                GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindowVisible,
                SetForegroundWindow, ShowWindow, SW_RESTORE,
            },
        },
    };

    struct Search<'a> {
        settings: &'a Value,
        own_process_id: u32,
        candidates: Vec<Candidate>,
    }

    unsafe extern "system" fn collect(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let search = &mut *(lparam.0 as *mut Search);
        if !IsWindowVisible(hwnd).as_bool() {
            return BOOL(1);
        }
        let mut title = [0u16; 512];
        let title_len = GetWindowTextW(hwnd, &mut title).max(0) as usize;
        let mut class_name = [0u16; 256];
        let class_len = GetClassNameW(hwnd, &mut class_name).max(0) as usize;
        let mut process_id = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut process_id));
        let process_name = process_image_name(process_id);
        if eligible_game_window(
            search.settings,
            &process_name,
            &String::from_utf16_lossy(&title[..title_len]),
            &String::from_utf16_lossy(&class_name[..class_len]),
            process_id,
            search.own_process_id,
        ) {
            let mut rect = RECT::default();
            let area = if GetClientRect(hwnd, &mut rect).is_ok() {
                let width = (rect.right - rect.left).max(0) as i64;
                let height = (rect.bottom - rect.top).max(0) as i64;
                width.saturating_mul(height)
            } else {
                0
            };
            search.candidates.push(Candidate {
                hwnd: hwnd.0 as isize,
                minimized: IsIconic(hwnd).as_bool(),
                area,
            });
        }
        BOOL(1)
    }

    fn process_image_name(process_id: u32) -> String {
        if process_id == 0 {
            return String::new();
        }
        let Ok(process) =
            (unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id) })
        else {
            return String::new();
        };
        let mut path = [0u16; 32768];
        let mut size = path.len() as u32;
        let read = unsafe {
            QueryFullProcessImageNameW(
                process,
                PROCESS_NAME_WIN32,
                PWSTR(path.as_mut_ptr()),
                &mut size,
            )
        };
        let _ = unsafe { CloseHandle(process) };
        if read.is_err() {
            return String::new();
        }
        String::from_utf16_lossy(&path[..size as usize])
            .rsplit(['/', '\\'])
            .next()
            .unwrap_or("")
            .to_string()
    }

    fn search(settings: &Value) -> Result<Vec<Candidate>, String> {
        let mut search = Search {
            settings,
            own_process_id: std::process::id(),
            candidates: Vec::new(),
        };
        unsafe {
            EnumWindows(Some(collect), LPARAM(&mut search as *mut Search as isize))
                .map_err(|error| format!("EnumWindows failed: {error}"))?;
        }
        Ok(search.candidates)
    }

    pub(super) fn find_game_window(settings: &Value) -> Result<Option<Candidate>, String> {
        Ok(best_candidate_info(&search(settings)?))
    }

    pub(super) fn focus_game_window(settings: &Value) -> Result<Option<isize>, String> {
        let Some(candidate) = find_game_window(settings)? else {
            return Ok(None);
        };
        let target = candidate.hwnd;
        let hwnd = HWND(target as *mut _);
        unsafe {
            if GetForegroundWindow() == hwnd {
                return Ok(Some(target));
            }
            if IsIconic(hwnd).as_bool() {
                let _ = ShowWindow(hwnd, SW_RESTORE);
            }
            let _ = BringWindowToTop(hwnd);
            if SetForegroundWindow(hwnd).as_bool() {
                Ok(Some(target))
            } else {
                Err(format!(
                    "SetForegroundWindow was refused (hwnd=0x{target:x})"
                ))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn focus_on_start_defaults_true_and_only_accepts_booleans() {
        assert!(focus_game_on_start_enabled(&json!({})));
        assert!(focus_game_on_start_enabled(&json!({"game_window": {}})));
        assert!(!focus_game_on_start_enabled(
            &json!({"game_window": {"focus_game_on_start": false}})
        ));
        assert!(focus_game_on_start_enabled(
            &json!({"game_window": {"focus_game_on_start": true}})
        ));
        assert!(focus_game_on_start_enabled(
            &json!({"game_window": {"focus_game_on_start": "false"}})
        ));
        assert!(!focus_game_on_start_enabled(
            &json!({"window": {"focus_game_on_start": false}})
        ));
    }

    #[test]
    fn configured_process_must_match_and_never_targets_the_assistant() {
        let settings = json!({"game_window": {
            "process_names": ["dwrg.exe"],
            "title_contains": ["第五人格"],
            "class_names": []
        }});
        assert!(eligible_game_window(&settings, "DWRG.EXE", "", "", 41, 900));
        assert!(!eligible_game_window(
            &settings,
            "identityv-assistant.exe",
            "第五人格",
            "",
            900,
            900
        ));
        assert!(!eligible_game_window(
            &settings,
            "notepad.exe",
            "第五人格",
            "",
            41,
            900
        ));
        assert!(!eligible_game_window(&settings, "", "", "", 0, 900));
    }

    #[test]
    fn title_or_class_matching_is_used_when_no_process_list_is_configured() {
        let settings = json!({"game_window": {
            "process_names": [],
            "title_contains": ["Identity V"],
            "class_names": ["UnityHWND"]
        }});
        assert!(eligible_game_window(
            &settings,
            "unknown.exe",
            "identity v - client",
            "",
            41,
            900
        ));
        assert!(eligible_game_window(
            &settings,
            "unknown.exe",
            "",
            "unityhwnd",
            41,
            900
        ));
        assert!(!eligible_game_window(
            &settings,
            "unknown.exe",
            "Notepad",
            "Notepad",
            41,
            900
        ));
    }

    #[test]
    fn best_candidate_prefers_restored_and_larger_windows() {
        let candidates = [
            Candidate {
                hwnd: 1,
                minimized: true,
                area: 1920 * 1080,
            },
            Candidate {
                hwnd: 2,
                minimized: false,
                area: 800 * 600,
            },
            Candidate {
                hwnd: 3,
                minimized: false,
                area: 1600 * 900,
            },
        ];
        assert_eq!(best_candidate(&candidates), Some(3));
        assert_eq!(best_candidate(&[]), None);
    }
}
