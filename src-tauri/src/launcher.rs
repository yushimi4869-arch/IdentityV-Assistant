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
    use windows::core::BOOL;
    use windows::Win32::Foundation::{HWND, LPARAM, RECT};
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetClientRect, GetWindowLongPtrW, GetWindowRect, GetWindowThreadProcessId,
        IsWindowVisible, SetWindowLongPtrW, SetWindowPos, GWL_STYLE, SWP_FRAMECHANGED,
        SWP_NOACTIVATE, SWP_NOZORDER, SWP_SHOWWINDOW, WS_CAPTION, WS_MAXIMIZEBOX, WS_MINIMIZEBOX,
        WS_POPUP, WS_SYSMENU, WS_THICKFRAME, WS_VISIBLE,
    };

    unsafe extern "system" fn pick_window(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let state = &mut *(lparam.0 as *mut (u32, i64, HWND));
        if !IsWindowVisible(hwnd).as_bool() {
            return BOOL(1);
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid != state.0 {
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

    let mut target = HWND::default();
    for _ in 0..40 {
        let mut state = (pid, 0i64, HWND::default());
        let _ = unsafe {
            EnumWindows(
                Some(pick_window),
                LPARAM((&mut state as *mut (u32, i64, HWND)) as isize),
            )
        };
        if !state.2.0.is_null() && state.1 > 400 * 300 {
            target = state.2;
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

#[cfg(windows)]
fn launch_direct(
    path: &Path,
    proxy_port: u16,
    width: i32,
    height: i32,
    borderless: bool,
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
    let child = std::process::Command::new(path)
        .args(&args)
        .current_dir(path.parent().ok_or("游戏目录无效")?)
        .env("HTTP_PROXY", &proxy)
        .env("HTTPS_PROXY", &proxy)
        .env("NO_PROXY", "localhost,127.0.0.1,::1")
        .env_remove("ALL_PROXY")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .creation_flags(0x00000008 | 0x00000200)
        .spawn()
        .map_err(|error| format!("启动第五人格失败：{error}"))?;
    if borderless {
        let pid = child.id();
        std::thread::spawn(move || settle_game_window(pid, width, height));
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
        launch_direct(&game, 54321, width, height, borderless).unwrap();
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

