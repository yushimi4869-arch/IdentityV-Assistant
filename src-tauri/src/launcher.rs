use std::path::{Path, PathBuf};

#[cfg(windows)]
mod component;
#[cfg(windows)]
mod component_updates;
#[cfg(windows)]
mod install;
#[cfg(windows)]
pub(crate) mod manager;
#[cfg(windows)]
mod runtime;
#[cfg(windows)]
pub use manager::Launcher;

#[tauri::command]
pub fn locate_game(executable_path: Option<String>) -> Result<String, String> {
    if let Some(path) = executable_path
        .as_deref()
        .map(str::trim)
        .filter(|path| !path.is_empty())
    {
        let path = Path::new(path);
        if !valid_game(path) {
            return Err("请选择第五人格的 dwrg.exe，不能选择发烧平台或安装程序".into());
        }
        return Ok(path.to_string_lossy().into_owned());
    }
    if let Some(path) = installed_game().filter(|path| valid_game(path)) {
        return Ok(path.to_string_lossy().into_owned());
    }
    Err("未找到第五人格，请选择 dwrg.exe".into())
}

fn valid_game(path: &Path) -> bool {
    path.is_absolute()
        && path.is_file()
        && path
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("dwrg.exe"))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct GameWindowOptions {
    pub(crate) borderless_layout: bool,
    pub(crate) always_on_top: bool,
    pub(crate) position: String,
}

pub(crate) fn should_force_child_borderless(in_child_session: bool, env_value: Option<&str>) -> bool {
    in_child_session && env_value != Some("0")
}

pub(crate) fn effective_window_geometry(
    force_borderless_in_child: bool,
    resolution: &str,
    options: &GameWindowOptions,
) -> (i32, i32, bool, String) {
    if force_borderless_in_child {
        return (1920, 1080, true, "top_left".to_string());
    }
    let (width, height) = parse_resolution(resolution).unwrap_or((1920, 1080));
    (
        width,
        height,
        options.borderless_layout,
        options.position.clone(),
    )
}

/// 计算带标题栏窗口的外部矩形 `(x, y, outer_w, outer_h, should_move)`。
/// 若加上边框后的外部尺寸超过显示器工作区，则返回 `None` 避免被系统压扁客户区。
pub(crate) fn compute_framed_placement(
    width: i32,
    height: i32,
    delta_w: i32,
    delta_h: i32,
    work: (i32, i32, i32, i32),
    position: &str,
) -> Option<(i32, i32, i32, i32, bool)> {
    let outer_w = width + delta_w.max(0);
    let outer_h = height + delta_h.max(0);
    let work_w = work.2 - work.0;
    let work_h = work.3 - work.1;
    if outer_w <= 0 || outer_h <= 0 || outer_w > work_w || outer_h > work_h {
        return None;
    }
    let max_left = (work.2 - outer_w).max(work.0);
    let max_top = (work.3 - outer_h).max(work.1);
    let (x, y, should_move) = match position.trim() {
        "unrestricted" => (work.0, work.1, false),
        "center" => (
            (work.0 + work.2 - outer_w) / 2,
            (work.1 + work.3 - outer_h) / 2,
            true,
        ),
        "top_right" => (max_left, work.1, true),
        "bottom_left" => (work.0, max_top, true),
        "bottom_right" => (max_left, max_top, true),
        _ => (work.0, work.1, true),
    };
    Some((
        x.clamp(work.0, max_left),
        y.clamp(work.1, max_top),
        outer_w,
        outer_h,
        should_move,
    ))
}

#[cfg(windows)]
fn find_game_window(pid: u32) -> Option<windows::Win32::Foundation::HWND> {
    use windows::core::BOOL;
    use windows::Win32::Foundation::{HWND, LPARAM, RECT};
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetWindowRect, GetWindowThreadProcessId, IsWindowVisible,
    };

    unsafe extern "system" fn pick_window(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let state = &mut *(lparam.0 as *mut (u32, i64, HWND));
        if !IsWindowVisible(hwnd).as_bool() {
            return BOOL(1);
        }
        let mut owner = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut owner));
        if owner != state.0 {
            return BOOL(1);
        }
        let mut rect = RECT::default();
        if GetWindowRect(hwnd, &mut rect).is_err() {
            return BOOL(1);
        }
        let area = (rect.right - rect.left) as i64 * (rect.bottom - rect.top) as i64;
        if area > state.1 {
            state.1 = area;
            state.2 = hwnd;
        }
        BOOL(1)
    }

    let mut state = (pid, 0i64, HWND::default());
    let _ = unsafe {
        EnumWindows(
            Some(pick_window),
            LPARAM((&mut state as *mut (u32, i64, HWND)) as isize),
        )
    };
    (!state.2.0.is_null() && state.1 > 400 * 300).then_some(state.2)
}

pub(crate) fn parse_resolution(value: &str) -> Option<(i32, i32)> {
    let (width, height) = value.trim().split_once(['x', 'X'])?;
    let width: i32 = width.trim().parse().ok()?;
    let height: i32 = height.trim().parse().ok()?;
    (640..=3840).contains(&width)
        .then_some(())
        .filter(|_| (360..=2160).contains(&height))?;
    Some((width, height))
}

/// 游戏启动后按其窗口句柄强制落到目标客户区尺寸。
///
/// 第五人格会记住上次分辨率，单靠启动参数并不稳定；这里在窗口出现后
/// 连续校正几次，保证分身会话里的游戏就是 1920×1080（或调用方指定值）。
#[cfg(windows)]
fn settle_game_window(pid: u32, width: i32, height: i32) {
    use windows::Win32::Foundation::{HWND, RECT};
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClientRect, GetWindowLongPtrW, GetWindowRect, SetWindowLongPtrW, SetWindowPos,
        GWL_STYLE, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOZORDER, SWP_SHOWWINDOW, WS_CAPTION,
        WS_MAXIMIZEBOX, WS_MINIMIZEBOX, WS_POPUP, WS_SYSMENU, WS_THICKFRAME, WS_VISIBLE,
    };

    let mut target = HWND::default();
    for _ in 0..40 {
        if let Some(hwnd) = find_game_window(pid) {
            target = hwnd;
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(250));
    }
    if target.0.is_null() {
        return;
    }
    let frame_mask = WS_CAPTION.0
        | WS_THICKFRAME.0
        | WS_MINIMIZEBOX.0
        | WS_MAXIMIZEBOX.0
        | WS_SYSMENU.0;
    for delay in [900u64, 2200, 4200] {
        std::thread::sleep(std::time::Duration::from_millis(delay));
        unsafe {
            let style = GetWindowLongPtrW(target, GWL_STYLE) as u32;
            let mut win_rect = RECT::default();
            let mut client_rect = RECT::default();
            let already_settled = (style & frame_mask) == 0
                && GetWindowRect(target, &mut win_rect).is_ok()
                && GetClientRect(target, &mut client_rect).is_ok()
                && win_rect.left == 0
                && win_rect.top == 0
                && (client_rect.right - client_rect.left) == width
                && (client_rect.bottom - client_rect.top) == height;
            if already_settled {
                continue;
            }
            let borderless = (style & !frame_mask) | WS_POPUP.0 | WS_VISIBLE.0;
            SetWindowLongPtrW(target, GWL_STYLE, borderless as isize);
            let _ = SetWindowPos(
                target,
                None,
                0,
                0,
                width,
                height,
                SWP_FRAMECHANGED | SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            );
        }
    }
}

/// 关闭无边框时保留系统标题栏与边框，并在游戏初始化回跳全屏/最大化后重新校正客户区尺寸与位置。
#[cfg(windows)]
fn settle_game_window_framed(pid: u32, width: i32, height: i32, position: String) {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTONEAREST,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClientRect, GetWindowRect, IsIconic, IsZoomed, SetWindowPos, ShowWindow, SWP_NOACTIVATE,
        SWP_NOMOVE, SWP_NOZORDER, SWP_SHOWWINDOW, SW_RESTORE,
    };

    let mut found = false;
    for _ in 0..40 {
        if find_game_window(pid).is_some() {
            found = true;
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(250));
    }
    if !found {
        return;
    }
    // 累计检查点覆盖约 1.5s / 3.5s / 6s / 9s / 12s（涵盖 dwrg.exe 初始化阶段跳全屏窗口）。
    for delay in [1500u64, 2000, 2500, 3000, 3000] {
        std::thread::sleep(std::time::Duration::from_millis(delay));
        let Some(target) = find_game_window(pid) else {
            continue;
        };
        unsafe {
            if IsIconic(target).as_bool() || IsZoomed(target).as_bool() {
                let _ = ShowWindow(target, SW_RESTORE);
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            let mut win_rect = RECT::default();
            let mut client_rect = RECT::default();
            if GetWindowRect(target, &mut win_rect).is_err()
                || GetClientRect(target, &mut client_rect).is_err()
            {
                continue;
            }
            let client_w = client_rect.right - client_rect.left;
            let client_h = client_rect.bottom - client_rect.top;
            if client_w <= 0 || client_h <= 0 {
                continue;
            }
            let mut monitor_info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            let monitor = MonitorFromWindow(target, MONITOR_DEFAULTTONEAREST);
            if !GetMonitorInfoW(monitor, &mut monitor_info).as_bool() {
                continue;
            }
            let work = (
                monitor_info.rcWork.left,
                monitor_info.rcWork.top,
                monitor_info.rcWork.right,
                monitor_info.rcWork.bottom,
            );
            let delta_w = (win_rect.right - win_rect.left) - client_w;
            let delta_h = (win_rect.bottom - win_rect.top) - client_h;
            let Some((x, y, outer_w, outer_h, should_move)) =
                compute_framed_placement(width, height, delta_w, delta_h, work, &position)
            else {
                continue;
            };
            let already_settled = client_w == width
                && client_h == height
                && (!should_move || (win_rect.left == x && win_rect.top == y));
            if already_settled {
                continue;
            }
            let mut flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW;
            if !should_move {
                flags |= SWP_NOMOVE;
            }
            let _ = SetWindowPos(target, None, x, y, outer_w, outer_h, flags);
            let mut win_after = RECT::default();
            let mut client_after = RECT::default();
            if GetWindowRect(target, &mut win_after).is_ok()
                && GetClientRect(target, &mut client_after).is_ok()
            {
                let cw = client_after.right - client_after.left;
                let ch = client_after.bottom - client_after.top;
                if cw > 0 && ch > 0 && (cw != width || ch != height) {
                    let dw = (win_after.right - win_after.left) - cw;
                    let dh = (win_after.bottom - win_after.top) - ch;
                    if let Some((cx, cy, ow, oh, cmove)) =
                        compute_framed_placement(width, height, dw, dh, work, &position)
                    {
                        let mut cflags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW;
                        if !cmove {
                            cflags |= SWP_NOMOVE;
                        }
                        let _ = SetWindowPos(target, None, cx, cy, ow, oh, cflags);
                    }
                }
            }
        }
    }
}

#[cfg(windows)]
fn launch_direct(
    path: &Path,
    proxy_port: u16,
    width: i32,
    height: i32,
    borderless: bool,
    position: &str,
) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    if !valid_game(path) || proxy_port == 0 {
        return Err("游戏程序或登录代理端口无效".into());
    }
    let proxy = format!("http://127.0.0.1:{proxy_port}");
    let width_arg = width.to_string();
    let height_arg = height.to_string();
    let mut args = vec![
        "--start_from_launcher=1",
        "--is_multi_start",
        "-screen-width",
        width_arg.as_str(),
        "-screen-height",
        height_arg.as_str(),
        "-screen-fullscreen",
        "0",
    ];
    if borderless {
        args.push("-popupwindow");
    }
    // Bypass idv-login's Python mitmproxy for NetEase patch/CDN hosts so large
    // multi-GB downloads do not choke mitmproxy (911x network request failed).
    // Auth endpoints (service.mkey.163.com, sdk-os.mpsdk.easebar.com) stay proxied.
    const GAME_NO_PROXY: &str = "localhost,127.0.0.1,::1,h55.gsf.netease.com,listsvr.x.netease.com,.gsf.netease.com,.gph.netease.com,.gdl.netease.com,.x.netease.com,.update.netease.com,.nie.netease.com,.fp.ps.netease.com";
    let child = std::process::Command::new(path)
        .args(&args)
        .current_dir(path.parent().ok_or("游戏目录无效")?)
        .env("HTTP_PROXY", &proxy)
        .env("HTTPS_PROXY", &proxy)
        .env("NO_PROXY", GAME_NO_PROXY)
        .env_remove("ALL_PROXY")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .creation_flags(0x00000008 | 0x00000200)
        .spawn()
        .map_err(|error| format!("启动第五人格失败：{error}"))?;
    let pid = child.id();
    if borderless {
        std::thread::spawn(move || settle_game_window(pid, width, height));
    } else {
        let pos = position.to_string();
        std::thread::spawn(move || settle_game_window_framed(pid, width, height, pos));
    }
    Ok(())
}

#[cfg(windows)]
fn installed_game() -> Option<PathBuf> {
    use winreg::{
        enums::{HKEY_CURRENT_USER, KEY_READ, KEY_WOW64_32KEY, KEY_WOW64_64KEY},
        RegKey,
    };
    // Distribution 73 is the standard Chinese client; 134 is the separate test server.
    let key = r"Software\FeverGames\FeverGamesInstaller\game\73";
    for view in [KEY_WOW64_64KEY, KEY_WOW64_32KEY] {
        let Ok(game) =
            RegKey::predef(HKEY_CURRENT_USER).open_subkey_with_flags(key, KEY_READ | view)
        else {
            continue;
        };
        let Ok(directory) = game.get_value::<String, _>("LastInstallPath") else {
            continue;
        };
        let path = PathBuf::from(directory).join("dwrg.exe");
        if valid_game(&path) {
            return Some(path);
        }
    }
    None
}

#[cfg(not(windows))]
fn installed_game() -> Option<PathBuf> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(windows)]
    fn capture_launch_evidence(
        width: i32,
        height: i32,
        borderless: bool,
    ) -> (tempfile::TempDir, Vec<String>) {
        let directory = tempfile::tempdir().unwrap();
        let game = directory.path().join("dwrg.exe");
        let compile = std::process::Command::new("rustc")
            .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/game_launch.rs"))
            .arg("-o")
            .arg(&game)
            .output()
            .unwrap();
        assert!(
            compile.status.success(),
            "{}",
            String::from_utf8_lossy(&compile.stderr)
        );
        let before = std::env::var_os("HTTP_PROXY");
        launch_direct(&game, 54321, width, height, borderless, "top_left").unwrap();
        let evidence = directory.path().join("launch-evidence.txt");
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while !evidence.is_file() && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(
            std::env::var_os("HTTP_PROXY") == before,
            "parent proxy environment changed"
        );
        let output = std::fs::read_to_string(evidence).unwrap();
        let lines = output.lines().map(str::to_owned).collect();
        (directory, lines)
    }

    #[cfg(windows)]
    #[test]
    fn direct_launch_uses_only_the_game_with_standalone_arguments_and_child_proxy() {
        let (directory, lines) = capture_launch_evidence(1920, 1080, true);
        let game = directory.path().join("dwrg.exe");
        assert_eq!(lines[0], game.to_string_lossy());
        assert_eq!(lines[1], directory.path().to_string_lossy());
        assert_eq!(
            lines[2..].iter().map(String::as_str).collect::<Vec<_>>(),
            vec![
                "http://127.0.0.1:54321",
                "http://127.0.0.1:54321",
                "--start_from_launcher=1",
                "--is_multi_start",
                "-screen-width",
                "1920",
                "-screen-height",
                "1080",
                "-screen-fullscreen",
                "0",
                "-popupwindow"
            ]
        );
    }

    #[cfg(windows)]
    #[test]
    fn direct_launch_omits_popupwindow_when_borderless_is_false() {
        let (directory, lines) = capture_launch_evidence(1600, 900, false);
        let game = directory.path().join("dwrg.exe");
        assert_eq!(lines[0], game.to_string_lossy());
        assert_eq!(lines[1], directory.path().to_string_lossy());
        assert_eq!(
            lines[2..].iter().map(String::as_str).collect::<Vec<_>>(),
            vec![
                "http://127.0.0.1:54321",
                "http://127.0.0.1:54321",
                "--start_from_launcher=1",
                "--is_multi_start",
                "-screen-width",
                "1600",
                "-screen-height",
                "900",
                "-screen-fullscreen",
                "0",
            ]
        );
    }

    #[test]
    fn child_session_game_forces_borderless_1920x1080() {
        let options = GameWindowOptions {
            borderless_layout: false,
            always_on_top: false,
            position: "top_right".into(),
        };
        assert!(should_force_child_borderless(true, None));
        assert!(should_force_child_borderless(true, Some("1")));
        assert!(!should_force_child_borderless(true, Some("0")));
        assert!(!should_force_child_borderless(false, None));
        assert_eq!(
            effective_window_geometry(
                should_force_child_borderless(true, None),
                "1600x900",
                &options
            ),
            (1920, 1080, true, "top_left".to_string())
        );
        assert_eq!(
            effective_window_geometry(
                should_force_child_borderless(true, Some("0")),
                "1600x900",
                &options
            ),
            (1600, 900, false, "top_right".to_string())
        );
        assert_eq!(
            effective_window_geometry(false, "1600x900", &options),
            (1600, 900, false, "top_right".to_string())
        );
    }

    #[test]
    fn framed_placement_supports_all_six_positions_and_skips_oversized_work_area() {
        let work = (0, 0, 2560, 1528);
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "top_left"),
            Some((0, 0, 1942, 1136, true))
        );
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "top_right"),
            Some((618, 0, 1942, 1136, true))
        );
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "bottom_left"),
            Some((0, 392, 1942, 1136, true))
        );
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "bottom_right"),
            Some((618, 392, 1942, 1136, true))
        );
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "center"),
            Some((309, 196, 1942, 1136, true))
        );
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, work, "unrestricted"),
            Some((0, 0, 1942, 1136, false))
        );
        // 1920x1080 工作区下带边框外部尺寸超限，跳过缩放以守住 b61 不压扁防线。
        assert_eq!(
            compute_framed_placement(1920, 1080, 22, 56, (0, 0, 1920, 1080), "top_left"),
            None
        );
    }

    #[test]
    fn locate_accepts_the_game_but_rejects_the_platform_executable() {
        let directory = tempfile::tempdir().unwrap();
        let game = directory.path().join("dwrg.exe");
        let platform = directory.path().join("Fever.exe");
        std::fs::write(&game, b"fixture").unwrap();
        std::fs::write(&platform, b"fixture").unwrap();
        assert_eq!(
            locate_game(Some(game.to_string_lossy().into_owned())).unwrap(),
            game.to_string_lossy()
        );
        assert!(locate_game(Some(platform.to_string_lossy().into_owned())).is_err());
        assert!(locate_game(Some(
            directory
                .path()
                .join("missing.exe")
                .to_string_lossy()
                .into_owned()
        ))
        .is_err());
    }
}

