#![cfg(windows)]

use super::{
    env, host_log,
    pointer_registry::{normalize_pointer_settings, restore_pointer_settings, PointerSettings},
    rdp_com::{
        set_own_process_audio_mute, RdpClientControl, WM_APP_RDP_CONNECTED, WM_APP_RDP_CONNECTING,
        WM_APP_RDP_DISCONNECTED, WM_APP_RDP_FATAL, WM_APP_RDP_LOGIN_COMPLETE,
        WM_APP_RDP_LOGON_ERROR,
    },
    session_launch, state_file,
    types::{
        build_child_iva_args, build_child_iva_args_for_mode, ChildSessionHostState, HostCliOptions,
        AUTO_START_OFF, CHILD_SESSION_HEIGHT, CHILD_SESSION_WIDTH,
    },
};
use std::ffi::c_void;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};
use windows::{
    core::PCWSTR,
    Win32::{
        Foundation::{
            CloseHandle, GetLastError, COLORREF, ERROR_ALREADY_EXISTS, HINSTANCE, HWND, LPARAM,
            LRESULT, POINT, RECT, SIZE, WPARAM,
        },
        Graphics::{
            Gdi::{
                BeginPaint, BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, CreateFontW,
                CreateSolidBrush, DeleteDC, DeleteObject, DrawTextW, EndPaint, FillRect, GetDC,
                GetTextExtentPoint32W, InvalidateRect, ReleaseDC, ScreenToClient, SelectObject,
                SetBkMode, SetTextColor, CLEARTYPE_QUALITY, CLIP_DEFAULT_PRECIS, DEFAULT_CHARSET,
                DEFAULT_PITCH, DRAW_TEXT_FORMAT, DT_CENTER, DT_END_ELLIPSIS, DT_LEFT, DT_NOPREFIX,
                DT_SINGLELINE, DT_VCENTER, FF_SWISS, FW_BOLD, FW_NORMAL, HBRUSH, HDC, HFONT,
                HGDIOBJ, OUT_DEFAULT_PRECIS, PAINTSTRUCT, SRCCOPY, TRANSPARENT,
            },
            GdiPlus::{
                FillModeWinding, GdipAddPathLine2, GdipClosePathFigure, GdipCreateFromHDC,
                GdipCreatePath, GdipCreatePen1, GdipCreateSolidFill, GdipDeleteBrush,
                GdipDeleteGraphics, GdipDeletePath, GdipDeletePen, GdipDrawLine, GdipDrawPath,
                GdipDrawRectangle, GdipFillEllipse, GdipFillPath, GdipSetSmoothingMode,
                GdiplusStartup, GdiplusStartupInput, GdiplusStartupOutput, GpBrush, GpGraphics,
                GpPath, GpPen, GpSolidFill, PointF, SmoothingModeAntiAlias, SmoothingModeNone,
                UnitPixel,
            },
        },
        System::{
            LibraryLoader::GetModuleHandleW,
            Ole::{OleInitialize, OleUninitialize},
            Threading::{CreateMutexW, GetCurrentProcessId},
        },
        UI::{
            Controls::{
                TaskDialogIndirect, DRAWITEMSTRUCT, ODS_SELECTED, ODT_BUTTON, TASKDIALOGCONFIG,
                TASKDIALOG_BUTTON, TDF_ALLOW_DIALOG_CANCELLATION, TDF_USE_COMMAND_LINKS,
                WM_MOUSELEAVE,
            },
            HiDpi::{
                GetDpiForWindow, GetSystemMetricsForDpi, SetProcessDpiAwarenessContext,
                DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
            },
            Input::KeyboardAndMouse::{
                EnableWindow, SetFocus, TrackMouseEvent, TME_LEAVE, TRACKMOUSEEVENT,
            },
            Shell::{
                DefSubclassProc, SetWindowSubclass, Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE,
                NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW,
            },
            WindowsAndMessaging::{
                AppendMenuW, ClipCursor, CreatePopupMenu, CreateWindowExW, DefWindowProcW,
                DestroyMenu, DestroyWindow, DispatchMessageW, FindWindowW, GetClientRect,
                GetCursorPos, GetMessageW, GetWindow, GetWindowLongPtrW, GetWindowRect,
                GetWindowTextLengthW, GetWindowTextW, IsIconic, IsZoomed, LoadCursorW, LoadIconW,
                LoadImageW, MoveWindow, PostMessageW, PostQuitMessage, RegisterClassExW,
                SetForegroundWindow, SetTimer, SetWindowLongPtrW, SetWindowPos, SetWindowTextW,
                ShowWindow, TrackPopupMenu, TranslateMessage, BS_OWNERDRAW, CW_USEDEFAULT,
                GWLP_USERDATA, GW_CHILD, HICON, HTCAPTION, HTCLIENT, HTTOP, HTTOPLEFT, HTTOPRIGHT,
                IDCANCEL, IDC_ARROW, IDI_APPLICATION, IMAGE_ICON, LR_DEFAULTSIZE, MF_SEPARATOR,
                MF_STRING, MINMAXINFO, MSG, NCCALCSIZE_PARAMS, SM_CXFRAME, SM_CXPADDEDBORDER,
                SM_CYFRAME, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER,
                SW_HIDE, SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE, SW_SHOW, TPM_BOTTOMALIGN,
                TPM_LEFTALIGN, TPM_TOPALIGN, WINDOW_STYLE, WM_ACTIVATE, WM_APP, WM_CLOSE,
                WM_COMMAND, WM_DESTROY, WM_DRAWITEM, WM_ERASEBKGND, WM_GETMINMAXINFO,
                WM_LBUTTONDBLCLK, WM_MOUSEMOVE, WM_NCACTIVATE, WM_NCCALCSIZE, WM_NCHITTEST,
                WM_PAINT, WM_RBUTTONUP, WM_SIZE, WM_TIMER, WNDCLASSEXW, WS_CHILD, WS_CLIPCHILDREN,
                WS_OVERLAPPEDWINDOW, WS_VISIBLE,
            },
        },
    },
};

pub const HOST_WINDOW_CLASS: &str = "IdentityVAssistantChildHost";
const HOST_MUTEX_NAME: &str = "Local\\io.github.identityv-assistant-child-host";

pub const WM_APP_CMD_SHOW: u32 = WM_APP + 1;
pub const WM_APP_CMD_HIDE: u32 = WM_APP + 2;
pub const WM_APP_CMD_TOGGLE_MUTE: u32 = WM_APP + 3;
pub const WM_APP_CMD_LAUNCH_IVA: u32 = WM_APP + 4;
pub const WM_APP_CMD_LOGOFF: u32 = WM_APP + 5;
pub const WM_APP_CMD_RELATIVE_MOUSE: u32 = WM_APP + 6;
pub const WM_APP_CMD_TOGGLE_INPUT_LOCK: u32 = WM_APP + 7;
const WM_APP_TRAY: u32 = WM_APP + 20;
const WM_APP_FOCUS_REMOTE: u32 = WM_APP + 30;

const ID_BTN_MUTE: usize = 2001;
const ID_BTN_LAUNCH_IVA: usize = 2002;
const ID_BTN_FIT_16_9: usize = 2003;
const ID_BTN_HIDE: usize = 2004;
const ID_BTN_LOGOFF: usize = 2005;
const ID_BTN_MENU: usize = 2006;
const ID_BTN_INPUT_LOCK: usize = 2007;
const ID_BTN_MIN: usize = 2008;
const ID_BTN_MAX: usize = 2009;
const ID_BTN_CLOSE: usize = 2010;
const ID_MENU_LAUNCH_GAME: usize = 2201;
const ID_MENU_SMALL: usize = 2202;
const ID_MENU_DEFAULT_SIZE: usize = 2203;
const ID_TRAY_SHOW: usize = 2101;
const ID_TRAY_MUTE: usize = 2102;
const ID_TRAY_LAUNCH_IVA: usize = 2103;
const ID_TRAY_LOGOFF: usize = 2104;
const ID_TRAY_INPUT_LOCK: usize = 2105;
const ID_DLG_HIDE: i32 = 1001;
const ID_DLG_LOGOFF: i32 = 1002;
const TIMER_SYNC_ID: usize = 1;
const TIMER_INITIAL_LAUNCH_ID: usize = 2;
const TIMER_RECONNECT_ID: usize = 3;
const TOOLBAR_BASE_H: i32 = 48;
const RECONNECT_BACKOFF_MS: [u32; 5] = [3_000, 6_000, 12_000, 20_000, 30_000];
const GAMEVIEWER_TARGETS: &[&str] = &[
    "GameViewer.exe",
    "GameViewer",
    "GameViewerServer.exe",
    "GameViewerServer",
];

const ES_CONTINUOUS: u32 = 0x8000_0000;
const ES_SYSTEM_REQUIRED: u32 = 0x0000_0001;

#[link(name = "kernel32")]
extern "system" {
    fn SetThreadExecutionState(es_flags: u32) -> u32;
}

fn set_thread_awake(active: bool) {
    let flags = if active {
        ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    } else {
        ES_CONTINUOUS
    };
    unsafe {
        let _ = SetThreadExecutionState(flags);
    }
}

pub(crate) fn reconnect_delay_ms(
    reason: i32,
    attempt: u32,
    closing: bool,
    launched_once: bool,
) -> Option<u32> {
    if closing || (launched_once && (reason == 1 || reason == 2)) {
        return None;
    }
    RECONNECT_BACKOFF_MS.get(attempt as usize).copied()
}

// ── 工具栏配色 ────────────────────────────────────────────────────────────
// 与 frontend/src/styles.css 的 :root[data-theme="light"] 设计 token 一一对应，
// 保证宿主原生工具栏与 IVA 主界面同一套米白体系。
#[derive(Clone, Copy, PartialEq, Eq)]
struct Rgb(u8, u8, u8);

impl Rgb {
    /// COLORREF: 0x00BBGGRR
    const fn cref(self) -> u32 {
        ((self.2 as u32) << 16) | ((self.1 as u32) << 8) | (self.0 as u32)
    }
    /// GDI+ ARGB: 0xAARRGGBB
    const fn argb(self) -> u32 {
        0xFF00_0000 | ((self.0 as u32) << 16) | ((self.1 as u32) << 8) | (self.2 as u32)
    }
}

const COL_BAND: Rgb = Rgb(0xED, 0xE1, 0xC8); // --surface-subtle
const COL_BORDER: Rgb = Rgb(0xDC, 0xCD, 0xAE); // --border
const COL_BORDER_STRONG: Rgb = Rgb(0xB7, 0xA3, 0x7C); // --border-strong
const COL_SURFACE: Rgb = Rgb(0xFD, 0xFA, 0xF1); // --surface
const COL_SURFACE_RAISED: Rgb = Rgb(0xF8, 0xF1, 0xE2); // --surface-raised
const COL_ACCENT_SOFT: Rgb = Rgb(0xE4, 0xDC, 0xC8); // --accent-soft
const COL_ACCENT: Rgb = Rgb(0x3E, 0x56, 0x6E); // --accent
const COL_ACCENT_HOVER: Rgb = Rgb(0x33, 0x49, 0x5E); // --accent-hover
const COL_ACCENT_INK: Rgb = Rgb(0xFD, 0xFA, 0xF1); // --accent-ink
const COL_MUTED: Rgb = Rgb(0x5F, 0x64, 0x56); // --muted
const COL_MUTED_STRONG: Rgb = Rgb(0x4A, 0x4F, 0x42); // --muted-strong
const COL_TEXT: Rgb = Rgb(0x2E, 0x31, 0x29); // --text
const COL_DANGER: Rgb = Rgb(0x8B, 0x3C, 0x2E); // --danger
const COL_CLOSE_HOVER: Rgb = Rgb(0xB8, 0x4A, 0x39);
const COL_SAFE: Rgb = Rgb(0x3F, 0x5E, 0x3C); // --safe
const COL_WARNING: Rgb = Rgb(0x7A, 0x59, 0x22); // --warning
const COL_WARNING_SOFT: Rgb = Rgb(0xF1, 0xE3, 0xC6);
const COL_WARNING_HOVER: Rgb = Rgb(0xE9, 0xD6, 0xAF);
const COL_CAPTION_HOVER: Rgb = Rgb(0xDF, 0xD2, 0xB6);
const COL_CAPTION_PRESSED: Rgb = Rgb(0xD2, 0xC2, 0xA2);

/// 按钮角色：决定底色/描边/字色，对应设计稿里的次操作、主操作、警告态、标题栏按钮。
#[derive(Clone, Copy, PartialEq, Eq)]
enum BtnKind {
    Secondary,
    Primary,
    WarningActive,
    Caption,
    CaptionClose,
}

fn button_kind(id: usize, input_locked: bool) -> BtnKind {
    match id {
        ID_BTN_LAUNCH_IVA => BtnKind::Primary,
        ID_BTN_INPUT_LOCK if input_locked => BtnKind::WarningActive,
        ID_BTN_MIN | ID_BTN_MAX => BtnKind::Caption,
        ID_BTN_CLOSE => BtnKind::CaptionClose,
        _ => BtnKind::Secondary,
    }
}

/// 工具栏按钮的横向内边距（对应 CSS `padding: 0 12~16px`）。
fn button_pad_h(kind: BtnKind, dpi: i32) -> i32 {
    let base = match kind {
        BtnKind::Primary => 16,
        BtnKind::Caption | BtnKind::CaptionClose => 0,
        BtnKind::Secondary | BtnKind::WarningActive => 12,
    };
    if base == 0 {
        0
    } else {
        ((base * dpi) / 96).max(2)
    }
}

/// 合并标题栏后的单栏命中测试（仅处理客户区坐标，侧边/底部边框由系统 DefWindowProcW 处理）。
pub(crate) fn compute_nc_hit_test(
    x: i32,
    y: i32,
    w: i32,
    _h: i32,
    bar_h: i32,
    maximized: bool,
    resize_border: i32,
    corner: i32,
) -> u32 {
    if !maximized && y >= 0 && y < resize_border {
        if x < corner {
            return HTTOPLEFT;
        }
        if x >= w - corner {
            return HTTOPRIGHT;
        }
        return HTTOP;
    }
    if y >= 0 && y < bar_h {
        return HTCAPTION;
    }
    HTCLIENT
}

/// 禁止键鼠输入开启时，拒绝向宿主 RDP 控件开启 RelativeMouseMode，防止主桌面鼠标被吸附。
pub(crate) fn should_forward_relative_mouse(enabled: bool, input_locked: bool) -> bool {
    enabled && !input_locked
}

/// 连续曲率圆角：超椭圆 n = 4（等价 CSS `corner-shape: squircle`），
/// 参数化指数 2/n = 0.5。GDI 的圆弧圆角做不到这种曲率过渡，必须自绘路径。
const SQUIRCLE_EXP: f32 = 0.5;
const SQUIRCLE_STEPS_PER_CORNER: usize = 10;

fn signed_pow(v: f32, p: f32) -> f32 {
    if v < 0.0 {
        -(-v).powf(p)
    } else {
        v.powf(p)
    }
}

/// 生成超椭圆闭合轮廓顶点（屏幕坐标，y 向下，顺时针）。
fn squircle_outline(l: f32, t: f32, r: f32, b: f32, radius: f32) -> Vec<PointF> {
    let rad = radius.max(0.0).min((r - l) * 0.5).min((b - t) * 0.5);
    if rad < 0.75 {
        return vec![
            PointF { X: l, Y: t },
            PointF { X: r, Y: t },
            PointF { X: r, Y: b },
            PointF { X: l, Y: b },
        ];
    }
    use std::f32::consts::PI;
    let corners = [
        (l + rad, t + rad, PI, 1.5 * PI),       // 左上
        (r - rad, t + rad, 1.5 * PI, 2.0 * PI), // 右上
        (r - rad, b - rad, 0.0, 0.5 * PI),      // 右下
        (l + rad, b - rad, 0.5 * PI, PI),       // 左下
    ];
    let steps = SQUIRCLE_STEPS_PER_CORNER;
    let mut pts = Vec::with_capacity(4 * steps + 4);
    for (idx, (cx, cy, a0, a1)) in corners.iter().enumerate() {
        for i in 0..=steps {
            if idx > 0 && i == 0 {
                continue; // 与上一条边的终点重合，跳过可让直边自然衔接
            }
            let th = *a0 + (*a1 - *a0) * (i as f32) / (steps as f32);
            pts.push(PointF {
                X: *cx + rad * signed_pow(th.cos(), SQUIRCLE_EXP),
                Y: *cy + rad * signed_pow(th.sin(), SQUIRCLE_EXP),
            });
        }
    }
    pts
}

/// 用 GDI+ 填充并描边一个超椭圆（抗锯齿），替代原生 BUTTON 的直角 + 3D 斜面。
unsafe fn paint_squircle(
    g: *mut GpGraphics,
    rect: (f32, f32, f32, f32),
    radius: f32,
    fill: Rgb,
    border: Rgb,
    border_w: f32,
) {
    let (l, t, r, b) = rect;
    if r <= l || b <= t {
        return;
    }
    let pts = squircle_outline(l, t, r, b, radius);
    let mut path: *mut GpPath = std::ptr::null_mut();
    if unsafe { GdipCreatePath(FillModeWinding, &mut path) }.0 != 0 || path.is_null() {
        return;
    }
    unsafe {
        GdipAddPathLine2(path, pts.as_ptr(), pts.len() as i32);
        GdipClosePathFigure(path);
    }
    let mut brush: *mut GpSolidFill = std::ptr::null_mut();
    if unsafe { GdipCreateSolidFill(fill.argb(), &mut brush) }.0 == 0 && !brush.is_null() {
        unsafe {
            GdipFillPath(g, brush as *mut GpBrush, path);
            GdipDeleteBrush(brush as *mut GpBrush);
        }
    }
    if border_w > 0.0 && border != fill {
        let mut pen: *mut GpPen = std::ptr::null_mut();
        if unsafe { GdipCreatePen1(border.argb(), border_w, UnitPixel, &mut pen) }.0 == 0
            && !pen.is_null()
        {
            unsafe {
                GdipDrawPath(g, pen, path);
                GdipDeletePen(pen);
            }
        }
    }
    unsafe { GdipDeletePath(path) };
}

#[derive(Clone, Copy)]
struct ToolbarPalette {
    fill: Rgb,
    border: Rgb,
    ink: Rgb,
}

/// 单个按钮在 (normal / hover / pressed) 三态下的配色。
fn button_palette(kind: BtnKind, hover: bool, pressed: bool) -> ToolbarPalette {
    match kind {
        BtnKind::Secondary => ToolbarPalette {
            fill: if pressed {
                COL_ACCENT_SOFT
            } else if hover {
                COL_SURFACE_RAISED
            } else {
                COL_SURFACE
            },
            border: if pressed {
                COL_ACCENT
            } else if hover {
                COL_MUTED
            } else {
                COL_BORDER_STRONG
            },
            ink: COL_TEXT,
        },
        BtnKind::Primary => ToolbarPalette {
            fill: if hover || pressed {
                COL_ACCENT_HOVER
            } else {
                COL_ACCENT
            },
            border: if hover || pressed {
                COL_ACCENT_HOVER
            } else {
                COL_ACCENT
            },
            ink: COL_ACCENT_INK,
        },
        BtnKind::WarningActive => ToolbarPalette {
            fill: if hover || pressed {
                COL_WARNING_HOVER
            } else {
                COL_WARNING_SOFT
            },
            border: COL_WARNING,
            ink: COL_WARNING,
        },
        BtnKind::Caption => ToolbarPalette {
            fill: if pressed {
                COL_CAPTION_PRESSED
            } else if hover {
                COL_CAPTION_HOVER
            } else {
                COL_BAND
            },
            border: COL_BAND,
            ink: COL_TEXT,
        },
        BtnKind::CaptionClose => ToolbarPalette {
            fill: if pressed {
                COL_DANGER
            } else if hover {
                COL_CLOSE_HOVER
            } else {
                COL_BAND
            },
            border: COL_BAND,
            ink: if hover || pressed {
                COL_ACCENT_INK
            } else {
                COL_TEXT
            },
        },
    }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub fn find_host_window() -> Option<HWND> {
    let cls = wide(HOST_WINDOW_CLASS);
    let hwnd = unsafe { FindWindowW(PCWSTR(cls.as_ptr()), PCWSTR::null()) }.ok()?;
    if hwnd.0.is_null() {
        None
    } else {
        Some(hwnd)
    }
}

pub fn post_host_command(msg: u32) -> Result<(), String> {
    post_host_command_param(msg, 0)
}

pub fn post_host_command_param(msg: u32, wparam: usize) -> Result<(), String> {
    let hwnd = find_host_window().ok_or("未找到运行中的桌面分身预览窗")?;
    unsafe { PostMessageW(Some(hwnd), msg, WPARAM(wparam), LPARAM(0)) }
        .map_err(|e| format!("向桌面分身窗口发送指令失败：{e}"))
}

/// Relay a relative-mouse on/off request to the RDP control in the host window.
/// Idempotent; a missing host window or RDP control is reported as an error but
/// never panics.
pub fn post_host_relative_mouse(enabled: bool) -> Result<(), String> {
    post_host_command_param(WM_APP_CMD_RELATIVE_MOUSE, usize::from(enabled))
}

struct HostApp {
    hwnd: HWND,
    hinstance: HINSTANCE,
    container_hwnd: HWND,
    btn_launch: HWND,
    btn_input_lock: HWND,
    btn_mute: HWND,
    btn_menu: HWND,
    btn_min: HWND,
    btn_max: HWND,
    btn_close: HWND,
    font_btn: HFONT,
    font_btn_bold: HFONT,
    font_status: HFONT,
    font_dpi: i32,
    status: String,
    /// 分隔线左边缘（物理像素），由 layout() 计算，供 paint_band() 使用。
    divider_x: i32,
    /// 状态行可用区域（物理像素）。
    status_left: i32,
    status_right: i32,
    tray_added: bool,
    rdp: Option<RdpClientControl>,
    /// Captured HKCU pointer settings, restored on logoff/drop.
    pointer: Option<PointerSettings>,
    power: crate::power::PowerManager,
    opts: HostCliOptions,
    state: ChildSessionHostState,
    iva_launched_once: bool,
    closing_for_logoff: bool,
    reconnect_attempts: u32,
    connected_since: Option<Instant>,
    gv_watchdog_stop: Arc<AtomicBool>,
    gv_watchdog_started: bool,
}

fn window_text(hwnd: HWND) -> Vec<u16> {
    unsafe {
        let len = GetWindowTextLengthW(hwnd).max(0) as usize;
        let mut buf = vec![0u16; len + 2];
        let n = GetWindowTextW(hwnd, &mut buf).max(0) as usize;
        buf.truncate(n);
        buf
    }
}

unsafe fn measure_text(hdc: HDC, font: HFONT, text: &[u16]) -> i32 {
    if font.0.is_null() || text.is_empty() {
        return 0;
    }
    let old = unsafe { SelectObject(hdc, HGDIOBJ(font.0)) };
    let mut size = SIZE::default();
    let ok = unsafe { GetTextExtentPoint32W(hdc, text, &mut size) };
    unsafe {
        let _ = SelectObject(hdc, old);
    }
    if ok.as_bool() {
        size.cx
    } else {
        0
    }
}

/// 窗口底色填充（工具栏带、按钮底、分隔线都用它，保证同一套米白）。
unsafe fn fill_rect(hdc: HDC, rect: &RECT, color: Rgb) {
    let brush = unsafe { CreateSolidBrush(COLORREF(color.cref())) };
    if brush.0.is_null() {
        return;
    }
    unsafe {
        FillRect(hdc, rect, brush);
        let _ = DeleteObject(HGDIOBJ(brush.0));
    }
}

impl HostApp {
    fn scale(&self, v: i32) -> i32 {
        let dpi = unsafe { GetDpiForWindow(self.hwnd) }.max(96) as i32;
        (v * dpi) / 96
    }

    fn toolbar_height(&self) -> i32 {
        self.scale(TOOLBAR_BASE_H)
    }

    /// 按当前 DPI 维护三套字体（次操作 13px / 主操作 13px 加粗 / 状态行 12px 辅助）。
    fn ensure_fonts(&mut self, dpi: i32) {
        if self.font_dpi == dpi && !self.font_btn.0.is_null() {
            return;
        }
        unsafe {
            for f in [self.font_btn, self.font_btn_bold, self.font_status] {
                if !f.0.is_null() {
                    let _ = DeleteObject(HGDIOBJ(f.0));
                }
            }
        }
        let face = wide("Microsoft YaHei UI");
        let make = |px: i32, weight: i32| unsafe {
            CreateFontW(
                -px.max(6),
                0,
                0,
                0,
                weight,
                0,
                0,
                0,
                DEFAULT_CHARSET,
                OUT_DEFAULT_PRECIS,
                CLIP_DEFAULT_PRECIS,
                CLEARTYPE_QUALITY,
                (DEFAULT_PITCH.0 | FF_SWISS.0) as u32,
                PCWSTR(face.as_ptr()),
            )
        };
        let body = ((13 * dpi) / 96).max(9);
        let small = ((12 * dpi) / 96).max(9);
        self.font_btn = make(body, FW_NORMAL.0 as i32);
        self.font_btn_bold = make(body, FW_BOLD.0 as i32);
        self.font_status = make(small, FW_NORMAL.0 as i32);
        self.font_dpi = dpi;
    }

    fn persist(&self) {
        let _ = state_file::write_state(&self.state);
    }

    fn set_status_text(&mut self, text: &str) {
        self.status = text.to_string();
        self.invalidate_band();
    }

    /// 只让工具条区域重画（子按钮带 WS_CLIPCHILDREN，需要单独失效）。
    fn invalidate_band(&self) {
        let mut rc = RECT::default();
        if unsafe { GetClientRect(self.hwnd, &mut rc) }.is_err() {
            return;
        }
        let band = RECT {
            left: 0,
            top: 0,
            right: rc.right,
            bottom: self.toolbar_height().min(rc.bottom),
        };
        unsafe {
            let _ = InvalidateRect(Some(self.hwnd), Some(&band), false);
            for b in [
                self.btn_launch,
                self.btn_input_lock,
                self.btn_mute,
                self.btn_menu,
                self.btn_min,
                self.btn_max,
                self.btn_close,
            ] {
                if !b.0.is_null() {
                    let _ = InvalidateRect(Some(b), None, false);
                }
            }
        }
    }

    fn update_mute_label(&mut self) {
        let label = if self.state.muted {
            "已静音"
        } else {
            "已开声"
        };
        let w = wide(label);
        unsafe {
            let _ = SetWindowTextW(self.btn_mute, PCWSTR(w.as_ptr()));
        }
        self.layout();
    }

    fn update_input_lock_label(&mut self) {
        let label = if self.state.input_locked {
            "已禁键鼠"
        } else {
            "禁键鼠"
        };
        let w = wide(label);
        unsafe {
            let _ = SetWindowTextW(self.btn_input_lock, PCWSTR(w.as_ptr()));
        }
        self.layout();
    }

    /// 启用/解除主桌面到分身 RDP 的键鼠输入转发（不影响分身内引擎自身 SendInput）。
    fn apply_input_lock_state(&mut self) {
        let locked = self.state.input_locked;
        if !self.container_hwnd.0.is_null() {
            unsafe {
                let _ = EnableWindow(self.container_hwnd, !locked);
            }
        }
        if locked {
            if let Some(rdp) = self.rdp.as_mut() {
                let _ = rdp.set_relative_mouse_mode(false);
                let _ = rdp.set_keyboard_hook_mode(0);
            }
            unsafe {
                let _ = ClipCursor(None);
                let _ = SetFocus(Some(self.hwnd));
            }
        } else if let Some(rdp) = self.rdp.as_mut() {
            let _ = rdp.set_keyboard_hook_mode(1);
        }
        self.update_input_lock_label();
    }

    fn toggle_input_lock(&mut self) {
        self.state.input_locked = !self.state.input_locked;
        host_log(&format!("input_locked toggled -> {}", self.state.input_locked));
        self.apply_input_lock_state();
        self.persist();
    }

    /// 工具栏整条带：米白底 + 1px 底线 + 分隔线 + 状态点/状态文本。
    fn paint_band(&self, hdc: HDC) {
        let mut rc = RECT::default();
        if unsafe { GetClientRect(self.hwnd, &mut rc) }.is_err() {
            return;
        }
        let w = rc.right;
        let bar_h = self.toolbar_height().min(rc.bottom);
        if w <= 0 || bar_h <= 0 {
            return;
        }
        let hair = self.scale(1).max(1);

        // 双缓冲，避免拖动窗口/展开时整条带闪烁。
        let mem = unsafe { CreateCompatibleDC(Some(hdc)) };
        if mem.0.is_null() {
            return;
        }
        let bmp = unsafe { CreateCompatibleBitmap(hdc, w, bar_h) };
        let old = unsafe { SelectObject(mem, HGDIOBJ(bmp.0)) };

        let band = RECT {
            left: 0,
            top: 0,
            right: w,
            bottom: bar_h,
        };
        unsafe { fill_rect(mem, &band, COL_BAND) };

        // 底线：只靠 1px 描边分层，不加任何投影。
        let underline = RECT {
            left: 0,
            top: (bar_h - hair).max(0),
            right: w,
            bottom: bar_h,
        };
        unsafe { fill_rect(mem, &underline, COL_BORDER) };

        // 危险操作前的分隔线。
        if self.divider_x > 0 {
            let dh = self.scale(18).min(bar_h);
            let dy = (bar_h - dh) / 2;
            let divider = RECT {
                left: self.divider_x,
                top: dy,
                right: self.divider_x + hair,
                bottom: dy + dh,
            };
            unsafe { fill_rect(mem, &divider, COL_BORDER) };
        }

        // 状态点（GDI+ 抗锯齿的 7px 圆点）。
        let dot = self.scale(7).max(3);
        let dot_x = self.scale(16).max(8);
        let dot_y = (bar_h - dot) / 2;
        let dot_color = match self.state.phase.as_str() {
            "connected" => COL_SAFE,
            "connecting" => COL_WARNING,
            "error" => COL_DANGER,
            _ => COL_MUTED,
        };
        let mut g: *mut GpGraphics = std::ptr::null_mut();
        if unsafe { GdipCreateFromHDC(mem, &mut g) }.0 == 0 && !g.is_null() {
            unsafe { GdipSetSmoothingMode(g, SmoothingModeAntiAlias) };
            let mut brush: *mut GpSolidFill = std::ptr::null_mut();
            if unsafe { GdipCreateSolidFill(dot_color.argb(), &mut brush) }.0 == 0
                && !brush.is_null()
            {
                unsafe {
                    GdipFillEllipse(
                        g,
                        brush as *mut GpBrush,
                        dot_x as f32,
                        dot_y as f32,
                        dot as f32,
                        dot as f32,
                    );
                    GdipDeleteBrush(brush as *mut GpBrush);
                }
            }
            unsafe { GdipDeleteGraphics(g) };
        }

        // 状态文本：单行、超长省略；锁定键鼠时附加明显提示，不挤压右侧按钮组。
        let status_w = (self.status_right - self.status_left).max(0);
        if status_w > 0 && (!self.status.is_empty() || self.state.input_locked) && !self.font_status.0.is_null() {
            let display = if self.state.input_locked {
                format!("{} · 已禁键鼠", self.status)
            } else {
                self.status.clone()
            };
            let mut text: Vec<u16> = display.encode_utf16().collect();
            let mut trc = RECT {
                left: self.status_left,
                top: 0,
                right: self.status_left + status_w,
                bottom: bar_h,
            };
            let fmt = DRAW_TEXT_FORMAT(
                DT_LEFT.0 | DT_VCENTER.0 | DT_SINGLELINE.0 | DT_NOPREFIX.0 | DT_END_ELLIPSIS.0,
            );
            unsafe {
                let old_font = SelectObject(mem, HGDIOBJ(self.font_status.0));
                SetBkMode(mem, TRANSPARENT);
                SetTextColor(mem, COLORREF(COL_MUTED_STRONG.cref()));
                DrawTextW(mem, &mut text, &mut trc, fmt);
                let _ = SelectObject(mem, old_font);
            }
        }

        unsafe {
            let _ = BitBlt(hdc, 0, 0, w, bar_h, Some(mem), 0, 0, SRCCOPY);
            let _ = SelectObject(mem, old);
            let _ = DeleteObject(HGDIOBJ(bmp.0));
            let _ = DeleteDC(mem);
        }
    }

    fn layout(&mut self) {
        let mut rc = RECT::default();
        if unsafe { GetClientRect(self.hwnd, &mut rc) }.is_err() {
            return;
        }
        let w = (rc.right - rc.left).max(320);
        let h = (rc.bottom - rc.top).max(200);
        let dpi = unsafe { GetDpiForWindow(self.hwnd) }.max(96) as i32;
        self.ensure_fonts(dpi);

        let bar_h = self.toolbar_height();
        let pad_left = ((16 * dpi) / 96).max(6);
        let gap = ((8 * dpi) / 96).max(2);
        let btn_h = ((28 * dpi) / 96).max(18);
        let btn_y = (bar_h - btn_h) / 2;
        let divider_gap = ((10 * dpi) / 96).max(4);
        let hair = ((1 * dpi) / 96).max(1);
        let cap_w = ((40 * dpi) / 96).max(28);
        let cap_h = (bar_h - hair).max(16);

        // 单栏合并标题工具栏（左→右）：
        // ● 状态文本  [拉起 IVA] [禁键鼠] [已静音] [更多 ▾] │  ─  □  ×
        let entries: [(HWND, BtnKind, HFONT); 4] = [
            (self.btn_launch, BtnKind::Primary, self.font_btn_bold),
            (
                self.btn_input_lock,
                if self.state.input_locked {
                    BtnKind::WarningActive
                } else {
                    BtnKind::Secondary
                },
                self.font_btn,
            ),
            (self.btn_mute, BtnKind::Secondary, self.font_btn),
            (self.btn_menu, BtnKind::Secondary, self.font_btn),
        ];
        let hdc = unsafe { GetDC(None) };
        let mut widths = [0i32; 4];
        for (i, (hwnd, kind, font)) in entries.iter().enumerate() {
            let text = window_text(*hwnd);
            let text_w = unsafe { measure_text(hdc, *font, &text) };
            widths[i] = text_w + 2 * button_pad_h(*kind, dpi);
        }
        unsafe { ReleaseDC(None, hdc) };

        let mut right = w;
        // 最右：合并后的系统窗口按钮（×、□/❐、─）
        for b in [self.btn_close, self.btn_max, self.btn_min] {
            right -= cap_w;
            unsafe {
                let _ = MoveWindow(b, right, 0, cap_w, cap_h, false);
            }
        }
        // 分隔线
        right -= divider_gap;
        self.divider_x = right;
        right -= hair;
        right -= divider_gap;
        // 常用操作组（从右到左：更多 ▾ / 已静音 / 禁键鼠 / 拉起 IVA）
        for idx in (0..4).rev() {
            right -= widths[idx];
            unsafe {
                let _ = MoveWindow(entries[idx].0, right, btn_y, widths[idx], btn_h, false);
            }
            right -= gap;
        }

        self.status_left = pad_left + self.scale(7).max(3) + gap;
        self.status_right = (right - gap).max(self.status_left);

        unsafe {
            let _ = MoveWindow(self.container_hwnd, 0, bar_h, w, (h - bar_h).max(100), true);
        }
        self.invalidate_band();
    }

    /// Toolbar clicks move Win32 focus to the native button. Put it back on
    /// the RDP surface so the next keystroke/shortcut is sent to the child
    /// session instead of dying in the host toolbar.
    fn focus_remote(&self) {
        if self.rdp.is_none() || self.state.input_locked {
            return;
        }
        let mut target = self.container_hwnd;
        loop {
            let child = unsafe { GetWindow(target, GW_CHILD) };
            match child {
                Ok(hwnd) if !hwnd.0.is_null() => target = hwnd,
                _ => break,
            }
        }
        unsafe {
            let _ = SetFocus(Some(target));
        }
    }

    fn resize_for_client(&self, client_w: i32, client_h: i32) {
        let mut wr = RECT::default();
        let mut cr = RECT::default();
        let (dw, dh) = if unsafe { GetWindowRect(self.hwnd, &mut wr) }.is_ok()
            && unsafe { GetClientRect(self.hwnd, &mut cr) }.is_ok()
        {
            (
                (wr.right - wr.left) - (cr.right - cr.left),
                (wr.bottom - wr.top) - (cr.bottom - cr.top),
            )
        } else {
            (0, 0)
        };
        unsafe {
            if IsZoomed(self.hwnd).as_bool() {
                let _ = ShowWindow(self.hwnd, SW_RESTORE);
            }
            let _ = SetWindowPos(
                self.hwnd,
                None,
                0,
                0,
                client_w + dw,
                client_h + dh,
                SWP_NOMOVE | SWP_NOZORDER,
            );
        }
    }

    fn fit_16_9(&self) {
        let mut rc = RECT::default();
        if unsafe { GetClientRect(self.hwnd, &mut rc) }.is_err() {
            return;
        }
        let bar_h = self.toolbar_height();
        let cur_w = (rc.right - rc.left).clamp(640, 1920);
        self.resize_for_client(cur_w, (cur_w * 9) / 16 + bar_h);
    }

    fn show_window(&mut self) {
        self.state.hidden = false;
        self.persist();
        unsafe {
            let _ = ShowWindow(self.hwnd, SW_SHOW);
            let _ = ShowWindow(self.hwnd, SW_RESTORE);
            let _ = SetForegroundWindow(self.hwnd);
        }
    }

    fn hide_to_background(&mut self) {
        let _ = env::ensure_suppress_when_minimized();
        self.state.hidden = true;
        self.persist();
        unsafe {
            let _ = ShowWindow(self.hwnd, SW_HIDE);
        }
    }

    fn toggle_mute(&mut self) {
        self.state.muted = !self.state.muted;
        let _ = set_own_process_audio_mute(self.state.muted);
        self.update_mute_label();
        self.persist();
    }

    fn fit_small(&mut self) {
        self.resize_for_client(960, 540 + self.toolbar_height());
    }

    fn reset_size(&mut self) {
        self.resize_for_client(1280, 720 + self.toolbar_height());
    }

    /// 分类折叠的「更多 ▾」菜单：低频启动/后台控制、窗口尺寸与危险会话操作。
    fn show_window_menu(&mut self) {
        let Ok(menu) = (unsafe { CreatePopupMenu() }) else {
            return;
        };
        let game = wide("启动 · 拉起第五人格本体（IDV-LOGIN 版）");
        let hide = wide("后台 · 隐藏到后台（继续挂机）");
        let fit = wide("尺寸 · 16:9 自适应");
        let small = wide("尺寸 · 小窗预览（960×540）");
        let restore = wide("尺寸 · 恢复默认大小（1280×720）");
        let logoff = wide("会话 · 彻底注销分身");
        unsafe {
            let _ = AppendMenuW(menu, MF_STRING, ID_MENU_LAUNCH_GAME, PCWSTR(game.as_ptr()));
            let _ = AppendMenuW(menu, MF_STRING, ID_BTN_HIDE, PCWSTR(hide.as_ptr()));
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
            let _ = AppendMenuW(menu, MF_STRING, ID_BTN_FIT_16_9, PCWSTR(fit.as_ptr()));
            let _ = AppendMenuW(menu, MF_STRING, ID_MENU_SMALL, PCWSTR(small.as_ptr()));
            let _ = AppendMenuW(
                menu,
                MF_STRING,
                ID_MENU_DEFAULT_SIZE,
                PCWSTR(restore.as_ptr()),
            );
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
            let _ = AppendMenuW(menu, MF_STRING, ID_BTN_LOGOFF, PCWSTR(logoff.as_ptr()));
        }
        let mut rc = RECT::default();
        if unsafe { GetWindowRect(self.btn_menu, &mut rc) }.is_err() {
            unsafe {
                let _ = DestroyMenu(menu);
            }
            return;
        }
        unsafe {
            let _ = SetForegroundWindow(self.hwnd);
            let _ = TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_TOPALIGN,
                rc.left,
                rc.bottom,
                Some(0),
                self.hwnd,
                None,
            );
            let _ = DestroyMenu(menu);
        }
    }

    fn recreate_container(&mut self) {
        if !self.container_hwnd.0.is_null() {
            unsafe {
                let _ = DestroyWindow(self.container_hwnd);
            }
        }
        let cw = wide("STATIC");
        let tw = wide("");
        let plain = WS_CHILD.0 | WS_VISIBLE.0 | WS_CLIPCHILDREN.0;
        self.container_hwnd = unsafe {
            CreateWindowExW(
                Default::default(),
                PCWSTR(cw.as_ptr()),
                PCWSTR(tw.as_ptr()),
                WINDOW_STYLE(plain),
                0,
                0,
                10,
                10,
                Some(self.hwnd),
                None,
                Some(self.hinstance),
                None,
            )
        }
        .unwrap_or_default();
        if !self.container_hwnd.0.is_null() {
            unsafe {
                let _ = EnableWindow(self.container_hwnd, !self.state.input_locked);
            }
        }
        self.layout();
    }

    /// Kill only the child-session's GameViewer client/server, never the main
    /// desktop's. HKCU Run can start GameViewer 20-30s after RDP logon, and it
    /// can respawn later, so run a 2-minute burst followed by a 60s background
    /// watchdog until host shutdown.
    fn suppress_child_gameviewer(&mut self, sid: u32) {
        if !self.opts.suppress_gameviewer {
            host_log(&format!(
                "suppress_child_gameviewer: session #{sid} kept by child_session.suppress_gameviewer=false"
            ));
            return;
        }
        if self.gv_watchdog_started {
            return;
        }
        self.gv_watchdog_started = true;
        let stop = Arc::clone(&self.gv_watchdog_stop);
        std::thread::spawn(move || {
            let sleep_abortable = |dur: Duration| -> bool {
                let deadline = Instant::now() + dur;
                while Instant::now() < deadline {
                    if stop.load(Ordering::Relaxed) {
                        return false;
                    }
                    let rem = deadline.saturating_duration_since(Instant::now());
                    std::thread::sleep(rem.min(Duration::from_secs(1)));
                }
                !stop.load(Ordering::Relaxed)
            };
            let started = Instant::now();
            for (attempt, target_secs) in [0u64, 10, 20, 30, 45, 60, 90, 120].into_iter().enumerate() {
                if stop.load(Ordering::Relaxed) {
                    return;
                }
                if let Some(wait) = Duration::from_secs(target_secs).checked_sub(started.elapsed()) {
                    if !wait.is_zero() && !sleep_abortable(wait) {
                        return;
                    }
                }
                let killed =
                    session_launch::terminate_processes_in_session(sid, GAMEVIEWER_TARGETS);
                host_log(&format!(
                    "suppress_child_gameviewer: session #{sid} attempt={} at={}s killed={:?}",
                    attempt + 1,
                    target_secs,
                    killed
                ));
            }
            while sleep_abortable(Duration::from_secs(60)) {
                let killed =
                    session_launch::terminate_processes_in_session(sid, GAMEVIEWER_TARGETS);
                if !killed.is_empty() {
                    host_log(&format!(
                        "suppress_child_gameviewer: session #{sid} watchdog killed={killed:?}"
                    ));
                }
            }
        });
    }

    fn launch_game_inside(&mut self) {
        let Some(sid) = self.state.session_id.or_else(env::active_child_session_id) else {
            self.set_status_text("尚未获取到子会话 ID，请等待连接完成");
            return;
        };
        self.suppress_child_gameviewer(sid);
        if session_launch::find_process_in_session(sid, "dwrg.exe").is_some() {
            self.set_status_text(&format!("第五人格已在分身 #{sid} 运行，无需重复拉起"));
            return;
        }
        let Ok(exe) = std::env::current_exe() else {
            return;
        };
        // 复用 IVA 的 IDV-LOGIN 启动链：已在分身内运行时由单实例转发触发，
        // 尚未运行时新实例会带着自动启动标记把代理和游戏一起拉起来。
        let args = build_child_iva_args(true, false);
        match session_launch::launch_in_session(sid, &exe, &args) {
            Ok(()) => {
                host_log(&format!(
                    "Launch game inside child session #{sid} args='{args}'"
                ));
                self.set_status_text("正在拉起第五人格本体（IDV-LOGIN 版）…");
            }
            Err(err) => {
                host_log(&format!("Failed to launch game in session #{sid}: {err}"));
                self.state.last_error = Some(err.clone());
                self.set_status_text(&format!("拉起第五人格失败：{err}"));
                self.persist();
            }
        }
    }

    fn launch_iva_inside(&mut self, auto_flags: bool) {
        let Some(sid) = self.state.session_id.or_else(env::active_child_session_id) else {
            self.set_status_text("尚未获取到子会话 ID，请等待连接完成");
            return;
        };
        self.state.session_id = Some(sid);
        self.suppress_child_gameviewer(sid);
        let Ok(exe) = std::env::current_exe() else {
            return;
        };
        let args = build_child_iva_args_for_mode(
            auto_flags && self.opts.auto_launch_game,
            if auto_flags {
                self.opts.auto_start_mode.as_str()
            } else {
                AUTO_START_OFF
            },
        );
        match session_launch::launch_in_session(sid, &exe, &args) {
            Ok(()) => {
                host_log(&format!(
                    "Launched IVA inside child session #{sid} args='{args}'"
                ));
                self.set_status_text(&format!("分身运行中 · 会话 #{sid} · 1920×1080"));
            }
            Err(err) => {
                host_log(&format!("Failed to launch IVA in session #{sid}: {err}"));
                self.state.last_error = Some(err.clone());
                self.set_status_text(&format!("分身已连上(#{sid})，但拉起 IVA 失败：{err}"));
                self.persist();
            }
        }
    }

    fn logoff_and_exit(&mut self) {
        if self.closing_for_logoff {
            return;
        }
        self.closing_for_logoff = true;
        self.gv_watchdog_stop.store(true, Ordering::Relaxed);
        let _ = self.power.apply(false, false);
        set_thread_awake(false);
        host_log("logoff_and_exit: starting shutdown");
        if self.tray_added {
            remove_tray_icon(self.hwnd);
            self.tray_added = false;
        }
        if let Some(rdp) = self.rdp.take() {
            rdp.disconnect();
            drop(rdp);
        }
        if let Some(pointer) = self.pointer.take() {
            let _ = restore_pointer_settings(&pointer);
        }
        if let Some(sid) = self.state.session_id.or_else(env::active_child_session_id) {
            let _ = session_launch::logoff_child_session(sid);
        }
        state_file::clear_state();
        // Guard against mstscax.dll blocking inside DestroyWindow / COM apartment teardown.
        std::thread::spawn(|| {
            std::thread::sleep(std::time::Duration::from_millis(1500));
            std::process::exit(0);
        });
        unsafe {
            let _ = DestroyWindow(self.hwnd);
            PostQuitMessage(0);
        }
    }
}

impl Drop for HostApp {
    fn drop(&mut self) {
        self.gv_watchdog_stop.store(true, Ordering::Relaxed);
        let _ = self.power.apply(false, false);
        set_thread_awake(false);
        if let Some(pointer) = self.pointer.take() {
            let _ = restore_pointer_settings(&pointer);
        }
    }
}

fn confirm_close_action(hwnd: HWND) -> i32 {
    let title = wide("关闭桌面分身预览窗");
    let main_inst = wide("要如何处理正在运行的桌面分身？");
    let content = wide("隐藏到后台后，分身内的第五人格与自动任务会继续稳定运行，可随时从系统托盘或 IVA 主界面恢复画面。");
    let btn_hide_text =
        wide("仅隐藏到后台（推荐）\n保持挂机不中断，随时可从托盘或 IVA 主界面重新显示");
    let btn_logoff_text = wide("彻底注销分身\n立即注销子会话，关闭分身内的第五人格与 IVA");
    let buttons = [
        TASKDIALOG_BUTTON {
            nButtonID: ID_DLG_HIDE,
            pszButtonText: PCWSTR(btn_hide_text.as_ptr()),
        },
        TASKDIALOG_BUTTON {
            nButtonID: ID_DLG_LOGOFF,
            pszButtonText: PCWSTR(btn_logoff_text.as_ptr()),
        },
    ];
    let cfg = TASKDIALOGCONFIG {
        cbSize: std::mem::size_of::<TASKDIALOGCONFIG>() as u32,
        hwndParent: hwnd,
        dwFlags: TDF_USE_COMMAND_LINKS | TDF_ALLOW_DIALOG_CANCELLATION,
        pszWindowTitle: PCWSTR(title.as_ptr()),
        pszMainInstruction: PCWSTR(main_inst.as_ptr()),
        pszContent: PCWSTR(content.as_ptr()),
        cButtons: buttons.len() as u32,
        pButtons: buttons.as_ptr(),
        nDefaultButton: ID_DLG_HIDE,
        ..Default::default()
    };
    let mut pressed = IDCANCEL.0;
    let hr = unsafe { TaskDialogIndirect(&cfg, Some(&mut pressed), None, None) };
    if hr.is_ok() {
        pressed
    } else {
        ID_DLG_HIDE
    }
}

fn show_tray_menu(app: &HostApp) {
    let Ok(menu) = (unsafe { CreatePopupMenu() }) else {
        return;
    };
    let s_show = wide("显示分身预览窗");
    let s_mute = wide(if app.state.muted {
        "取消静音（开声）"
    } else {
        "静音分身声音"
    });
    let s_lock = wide(if app.state.input_locked {
        "解锁键鼠输入"
    } else {
        "禁止键鼠输入"
    });
    let s_iva = wide("在分身内拉起 IVA");
    let s_logoff = wide("彻底注销并关闭分身");
    unsafe {
        let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_SHOW, PCWSTR(s_show.as_ptr()));
        let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_INPUT_LOCK, PCWSTR(s_lock.as_ptr()));
        let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_MUTE, PCWSTR(s_mute.as_ptr()));
        let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_LAUNCH_IVA, PCWSTR(s_iva.as_ptr()));
        let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
        let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_LOGOFF, PCWSTR(s_logoff.as_ptr()));
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        let _ = SetForegroundWindow(app.hwnd);
        let _ = TrackPopupMenu(
            menu,
            TPM_LEFTALIGN | TPM_BOTTOMALIGN,
            pt.x,
            pt.y,
            Some(0),
            app.hwnd,
            None,
        );
        let _ = DestroyMenu(menu);
    }
}

fn add_tray_icon(hwnd: HWND, icon: HICON) -> bool {
    let mut data = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: 1,
        uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP,
        uCallbackMessage: WM_APP_TRAY,
        hIcon: icon,
        ..Default::default()
    };
    let tip = "第五人格助手 · 桌面分身（双击恢复画面）";
    for (dst, ch) in data.szTip.iter_mut().zip(tip.encode_utf16()) {
        *dst = ch;
    }
    unsafe { Shell_NotifyIconW(NIM_ADD, &data) }.as_bool()
}

fn remove_tray_icon(hwnd: HWND) {
    let data = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: 1,
        ..Default::default()
    };
    unsafe {
        let _ = Shell_NotifyIconW(NIM_DELETE, &data);
    }
}

/// 自绘按钮：工具栏按钮用超椭圆底 + 1px 描边；标题栏三按钮用直角满高 + GDI+ 矢量图标。
unsafe fn draw_owner_button(
    dis: &DRAWITEMSTRUCT,
    kind: BtnKind,
    hover: bool,
    pressed: bool,
    font: HFONT,
    dpi: i32,
    maximized: bool,
) {
    let rc = dis.rcItem;
    let w = rc.right - rc.left;
    let h = rc.bottom - rc.top;
    if w <= 0 || h <= 0 {
        return;
    }
    let mem = unsafe { CreateCompatibleDC(Some(dis.hDC)) };
    if mem.0.is_null() {
        return;
    }
    let bmp = unsafe { CreateCompatibleBitmap(dis.hDC, w, h) };
    let old = unsafe { SelectObject(mem, HGDIOBJ(bmp.0)) };

    let full = RECT {
        left: 0,
        top: 0,
        right: w,
        bottom: h,
    };
    let pal = button_palette(kind, hover, pressed);
    let is_caption = matches!(kind, BtnKind::Caption | BtnKind::CaptionClose);
    if is_caption {
        unsafe { fill_rect(mem, &full, pal.fill) };
        let mut g: *mut GpGraphics = std::ptr::null_mut();
        if unsafe { GdipCreateFromHDC(mem, &mut g) }.0 == 0 && !g.is_null() {
            let mut pen: *mut GpPen = std::ptr::null_mut();
            let stroke = ((1 * dpi) / 96).max(1) as f32;
            if unsafe { GdipCreatePen1(pal.ink.argb(), stroke, UnitPixel, &mut pen) }.0 == 0
                && !pen.is_null()
            {
                let cx = w as f32 * 0.5;
                let cy = h as f32 * 0.5;
                let half = ((5 * dpi) / 96).max(4) as f32;
                match dis.CtlID as usize {
                    ID_BTN_MIN => unsafe {
                        GdipSetSmoothingMode(g, SmoothingModeNone);
                        GdipDrawLine(g, pen, (cx - half).round(), cy.round(), (cx + half).round(), cy.round());
                    },
                    ID_BTN_MAX => unsafe {
                        GdipSetSmoothingMode(g, SmoothingModeNone);
                        if maximized {
                            let off = ((2 * dpi) / 96).max(2) as f32;
                            let size = half * 1.6;
                            GdipDrawRectangle(g, pen, (cx - half + off).round(), (cy - half).round(), size.round(), size.round());
                            GdipDrawRectangle(g, pen, (cx - half).round(), (cy - half + off).round(), size.round(), size.round());
                        } else {
                            GdipDrawRectangle(g, pen, (cx - half).round(), (cy - half).round(), (half * 2.0).round(), (half * 2.0).round());
                        }
                    },
                    ID_BTN_CLOSE => unsafe {
                        GdipSetSmoothingMode(g, SmoothingModeAntiAlias);
                        GdipDrawLine(g, pen, cx - half, cy - half, cx + half, cy + half);
                        GdipDrawLine(g, pen, cx + half, cy - half, cx - half, cy + half);
                    },
                    _ => {}
                }
                unsafe { GdipDeletePen(pen) };
            }
            unsafe { GdipDeleteGraphics(g) };
        }
    } else {
        unsafe { fill_rect(mem, &full, COL_BAND) };
        let mut g: *mut GpGraphics = std::ptr::null_mut();
        if unsafe { GdipCreateFromHDC(mem, &mut g) }.0 == 0 && !g.is_null() {
            unsafe { GdipSetSmoothingMode(g, SmoothingModeAntiAlias) };
            let radius = ((8 * dpi) / 96) as f32;
            unsafe {
                paint_squircle(
                    g,
                    (0.5, 0.5, w as f32 - 0.5, h as f32 - 0.5),
                    radius,
                    pal.fill,
                    pal.border,
                    1.0,
                );
                GdipDeleteGraphics(g);
            }
        }
        let mut text = window_text(dis.hwndItem);
        if !text.is_empty() && !font.0.is_null() {
            let mut trc = RECT {
                left: 0,
                top: 0,
                right: w,
                bottom: h,
            };
            let fmt = DRAW_TEXT_FORMAT(DT_CENTER.0 | DT_VCENTER.0 | DT_SINGLELINE.0 | DT_NOPREFIX.0);
            unsafe {
                SetBkMode(mem, TRANSPARENT);
                SetTextColor(mem, COLORREF(pal.ink.cref()));
                let old_font = SelectObject(mem, HGDIOBJ(font.0));
                DrawTextW(mem, &mut text, &mut trc, fmt);
                let _ = SelectObject(mem, old_font);
            }
        }
    }

    unsafe {
        let _ = BitBlt(dis.hDC, rc.left, rc.top, w, h, Some(mem), 0, 0, SRCCOPY);
        let _ = SelectObject(mem, old);
        let _ = DeleteObject(HGDIOBJ(bmp.0));
        let _ = DeleteDC(mem);
    }
}

/// 按钮子类化：OWNERDRAW 不提供 hover 状态，需要自己跟踪鼠标进出。
unsafe extern "system" fn button_subclass_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    _id: usize,
    _data: usize,
) -> LRESULT {
    match msg {
        WM_MOUSEMOVE => {
            if unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) } == 0 {
                unsafe {
                    SetWindowLongPtrW(hwnd, GWLP_USERDATA, 1);
                    let mut tme = TRACKMOUSEEVENT {
                        cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32,
                        dwFlags: TME_LEAVE,
                        hwndTrack: hwnd,
                        dwHoverTime: 0,
                    };
                    let _ = TrackMouseEvent(&mut tme);
                    let _ = InvalidateRect(Some(hwnd), None, false);
                }
            }
            unsafe { DefSubclassProc(hwnd, msg, wparam, lparam) }
        }
        WM_MOUSELEAVE => {
            unsafe {
                SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
                let _ = InvalidateRect(Some(hwnd), None, false);
            }
            unsafe { DefSubclassProc(hwnd, msg, wparam, lparam) }
        }
        _ => unsafe { DefSubclassProc(hwnd, msg, wparam, lparam) },
    }
}

unsafe extern "system" fn host_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *mut HostApp;
    if !ptr.is_null() {
        let app = &mut *ptr;
        match msg {
            WM_NCCALCSIZE => {
                if wparam.0 != 0 {
                    let params = &mut *(lparam.0 as *mut NCCALCSIZE_PARAMS);
                    let dpi = GetDpiForWindow(hwnd).max(96);
                    let pad = GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi);
                    let fx = GetSystemMetricsForDpi(SM_CXFRAME, dpi) + pad;
                    let fy = GetSystemMetricsForDpi(SM_CYFRAME, dpi) + pad;
                    if IsZoomed(hwnd).as_bool() {
                        params.rgrc[0].left += fx;
                        params.rgrc[0].right -= fx;
                        params.rgrc[0].top += fy;
                        params.rgrc[0].bottom -= fy;
                    } else {
                        params.rgrc[0].left += fx;
                        params.rgrc[0].right -= fx;
                        params.rgrc[0].bottom -= fy;
                    }
                    return LRESULT(0);
                }
            }
            WM_NCACTIVATE => {
                if !IsIconic(hwnd).as_bool() {
                    return LRESULT(1);
                }
            }
            WM_GETMINMAXINFO => {
                let mmi = &mut *(lparam.0 as *mut MINMAXINFO);
                mmi.ptMinTrackSize.x = app.scale(640);
                mmi.ptMinTrackSize.y = app.scale(400);
                return LRESULT(0);
            }
            WM_NCHITTEST => {
                let hit = DefWindowProcW(hwnd, msg, wparam, lparam);
                if hit.0 == HTCLIENT as isize {
                    let mut pt = POINT {
                        x: (lparam.0 & 0xFFFF) as i16 as i32,
                        y: ((lparam.0 >> 16) & 0xFFFF) as i16 as i32,
                    };
                    if ScreenToClient(hwnd, &mut pt).as_bool() {
                        let mut cr = RECT::default();
                        if GetClientRect(hwnd, &mut cr).is_ok() {
                            let res = compute_nc_hit_test(
                                pt.x,
                                pt.y,
                                cr.right,
                                cr.bottom,
                                app.toolbar_height(),
                                IsZoomed(hwnd).as_bool(),
                                app.scale(5).max(4),
                                app.scale(12).max(8),
                            );
                            return LRESULT(res as isize);
                        }
                    }
                }
                return hit;
            }
            WM_PAINT => {
                let mut ps = PAINTSTRUCT::default();
                let hdc = BeginPaint(hwnd, &mut ps);
                app.paint_band(hdc);
                let _ = EndPaint(hwnd, &ps);
                return LRESULT(0);
            }
            WM_ERASEBKGND => {
                // 背景一律由 WM_PAINT 的双缓冲绘制，避免白色底闪一下。
                return LRESULT(1);
            }
            WM_DRAWITEM => {
                let dis = &*(lparam.0 as *const DRAWITEMSTRUCT);
                if dis.CtlType == ODT_BUTTON {
                    let kind = button_kind(dis.CtlID as usize, app.state.input_locked);
                    let hover = GetWindowLongPtrW(dis.hwndItem, GWLP_USERDATA) != 0;
                    let pressed = (dis.itemState.0 & ODS_SELECTED.0) != 0;
                    let font = if kind == BtnKind::Primary {
                        app.font_btn_bold
                    } else {
                        app.font_btn
                    };
                    let dpi = GetDpiForWindow(app.hwnd).max(96) as i32;
                    let maximized = IsZoomed(app.hwnd).as_bool();
                    draw_owner_button(dis, kind, hover, pressed, font, dpi, maximized);
                }
                return LRESULT(1);
            }
            WM_SIZE => {
                app.layout();
                return LRESULT(0);
            }
            WM_TIMER if wparam.0 == TIMER_SYNC_ID => {
                let _ = set_own_process_audio_mute(app.state.muted);
                if app.state.session_id.is_none() {
                    if let Some(sid) = env::active_child_session_id() {
                        app.state.session_id = Some(sid);
                        app.persist();
                    }
                }
                if app.reconnect_attempts > 0
                    && app
                        .connected_since
                        .is_some_and(|t| t.elapsed() >= Duration::from_secs(60))
                {
                    app.reconnect_attempts = 0;
                }
                return LRESULT(0);
            }
            WM_TIMER if wparam.0 == TIMER_RECONNECT_ID => {
                let _ = windows::Win32::UI::WindowsAndMessaging::KillTimer(
                    Some(hwnd),
                    TIMER_RECONNECT_ID,
                );
                if app.closing_for_logoff {
                    return LRESULT(0);
                }
                drop(app.rdp.take());
                app.recreate_container();
                match RdpClientControl::create_and_connect(
                    app.container_hwnd,
                    hwnd,
                    CHILD_SESSION_WIDTH,
                    CHILD_SESSION_HEIGHT,
                ) {
                    Ok(rdp) => {
                        app.rdp = Some(rdp);
                        app.apply_input_lock_state();
                        if !app.state.input_locked {
                            app.focus_remote();
                        }
                        host_log("RDP auto-reconnect initiated");
                    }
                    Err(err) => {
                        host_log(&format!("RDP auto-reconnect failed: {err}"));
                        if let Some(next_delay) = reconnect_delay_ms(
                            4,
                            app.reconnect_attempts,
                            app.closing_for_logoff,
                            app.iva_launched_once,
                        ) {
                            app.reconnect_attempts += 1;
                            app.set_status_text(&format!(
                                "分身重连失败，{} 秒后重试（第 {}/{} 次）…",
                                next_delay / 1000,
                                app.reconnect_attempts,
                                RECONNECT_BACKOFF_MS.len()
                            ));
                            app.persist();
                            let _ = SetTimer(Some(hwnd), TIMER_RECONNECT_ID, next_delay, None);
                        } else {
                            app.state.phase = "error".into();
                            app.state.last_error = Some(err);
                            app.set_status_text("分身自动重连已达上限，请注销后重新开启");
                            app.persist();
                        }
                    }
                }
                return LRESULT(0);
            }
            WM_TIMER if wparam.0 == TIMER_INITIAL_LAUNCH_ID => {
                let _ = windows::Win32::UI::WindowsAndMessaging::KillTimer(
                    Some(hwnd),
                    TIMER_INITIAL_LAUNCH_ID,
                );
                if !app.iva_launched_once && !app.closing_for_logoff {
                    app.iva_launched_once = true;
                    app.launch_iva_inside(true);
                }
                return LRESULT(0);
            }
            WM_ACTIVATE => {
                let active = (wparam.0 & 0xFFFF) != 0;
                if active {
                    if app.rdp.is_some() && !app.state.input_locked {
                        unsafe {
                            let _ = PostMessageW(Some(hwnd), WM_APP_FOCUS_REMOTE, WPARAM(0), LPARAM(0));
                        }
                    }
                } else {
                    // 切出窗口时立即松开相对鼠标和光标裁剪，避免后台吸附主桌面鼠标。
                    if let Some(rdp) = app.rdp.as_mut() {
                        let _ = rdp.set_relative_mouse_mode(false);
                    }
                    unsafe {
                        let _ = ClipCursor(None);
                    }
                }
                return unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) };
            }
            WM_APP_FOCUS_REMOTE => {
                app.focus_remote();
                return LRESULT(0);
            }
            WM_COMMAND => {
                let id = wparam.0 & 0xFFFF;
                let refocus = match id {
                    ID_BTN_MUTE | ID_TRAY_MUTE => {
                        app.toggle_mute();
                        true
                    }
                    ID_BTN_INPUT_LOCK | ID_TRAY_INPUT_LOCK => {
                        app.toggle_input_lock();
                        false
                    }
                    ID_BTN_LAUNCH_IVA | ID_TRAY_LAUNCH_IVA => {
                        app.launch_iva_inside(false);
                        true
                    }
                    ID_BTN_MENU => {
                        app.show_window_menu();
                        false
                    }
                    ID_MENU_LAUNCH_GAME => {
                        app.launch_game_inside();
                        true
                    }
                    ID_BTN_FIT_16_9 => {
                        app.fit_16_9();
                        true
                    }
                    ID_MENU_SMALL => {
                        app.fit_small();
                        true
                    }
                    ID_MENU_DEFAULT_SIZE => {
                        app.reset_size();
                        true
                    }
                    ID_BTN_HIDE => {
                        app.hide_to_background();
                        false
                    }
                    ID_TRAY_SHOW => {
                        app.show_window();
                        !app.state.input_locked
                    }
                    ID_BTN_MIN => {
                        unsafe {
                            let _ = ShowWindow(hwnd, SW_MINIMIZE);
                        }
                        false
                    }
                    ID_BTN_MAX => {
                        unsafe {
                            let cmd = if IsZoomed(hwnd).as_bool() {
                                SW_RESTORE
                            } else {
                                SW_MAXIMIZE
                            };
                            let _ = ShowWindow(hwnd, cmd);
                        }
                        false
                    }
                    ID_BTN_CLOSE => {
                        unsafe {
                            let _ = PostMessageW(Some(hwnd), WM_CLOSE, WPARAM(0), LPARAM(0));
                        }
                        false
                    }
                    ID_BTN_LOGOFF | ID_TRAY_LOGOFF => {
                        app.logoff_and_exit();
                        false
                    }
                    _ => false,
                };
                if refocus {
                    app.focus_remote();
                }
                return LRESULT(0);
            }
            WM_APP_TRAY => {
                let event = (lparam.0 & 0xFFFF) as u32;
                if event == WM_LBUTTONDBLCLK {
                    app.show_window();
                } else if event == WM_RBUTTONUP {
                    show_tray_menu(app);
                }
                return LRESULT(0);
            }
            WM_APP_CMD_SHOW => {
                app.show_window();
                return LRESULT(0);
            }
            WM_APP_CMD_HIDE => {
                app.hide_to_background();
                return LRESULT(0);
            }
            WM_APP_CMD_TOGGLE_MUTE => {
                app.toggle_mute();
                return LRESULT(0);
            }
            WM_APP_CMD_LAUNCH_IVA => {
                app.launch_iva_inside(false);
                return LRESULT(0);
            }
            WM_APP_CMD_LOGOFF => {
                app.logoff_and_exit();
                return LRESULT(0);
            }
            WM_APP_CMD_RELATIVE_MOUSE => {
                let enabled = should_forward_relative_mouse(wparam.0 != 0, app.state.input_locked);
                if let Some(rdp) = app.rdp.as_mut() {
                    let _ = rdp.set_relative_mouse_mode(enabled);
                }
                if !enabled {
                    unsafe {
                        let _ = ClipCursor(None);
                    }
                }
                return LRESULT(0);
            }
            WM_APP_CMD_TOGGLE_INPUT_LOCK => {
                app.toggle_input_lock();
                return LRESULT(0);
            }
            WM_APP_RDP_CONNECTING => {
                host_log("RDP event: OnConnecting");
                app.state.phase = "connecting".into();
                app.set_status_text("正在建立本地子会话连接…");
                app.persist();
                return LRESULT(0);
            }
            WM_APP_RDP_CONNECTED => {
                host_log("RDP event: OnConnected");
                let _ = set_own_process_audio_mute(app.state.muted);
                app.set_status_text("已连接，正在登录子会话桌面…");
                return LRESULT(0);
            }
            WM_APP_RDP_LOGIN_COMPLETE => {
                let sid = env::active_child_session_id();
                host_log(&format!("RDP event: OnLoginComplete sid={sid:?}"));
                app.connected_since = Some(Instant::now());
                app.state.phase = "connected".into();
                app.state.session_id = sid;
                app.state.last_error = None;
                let _ = set_own_process_audio_mute(app.state.muted);
                if let Some(s) = sid {
                    app.set_status_text(&format!("分身运行中 · 会话 #{s} · 1920×1080"));
                } else {
                    app.set_status_text("分身已就绪 · 1920×1080");
                }
                app.persist();
                if !app.iva_launched_once {
                    // Let WinSta0 / Explorer finish settling for 1.5s before launching IVA.
                    let _ = SetTimer(Some(hwnd), TIMER_INITIAL_LAUNCH_ID, 1500, None);
                }
                return LRESULT(0);
            }
            WM_APP_RDP_DISCONNECTED => {
                if !app.closing_for_logoff {
                    let reason = wparam.0 as i32;
                    host_log(&format!(
                        "RDP event: OnDisconnected reason={reason} launched={} attempts={}",
                        app.iva_launched_once, app.reconnect_attempts
                    ));
                    app.connected_since = None;
                    if let Some(delay_ms) = reconnect_delay_ms(
                        reason,
                        app.reconnect_attempts,
                        app.closing_for_logoff,
                        app.iva_launched_once,
                    ) {
                        app.reconnect_attempts += 1;
                        app.state.phase = "connecting".into();
                        app.state.last_error = None;
                        app.set_status_text(&format!(
                            "分身连接中断（代码 {reason}），{} 秒后自动重连（第 {}/{} 次）…",
                            delay_ms / 1000,
                            app.reconnect_attempts,
                            RECONNECT_BACKOFF_MS.len()
                        ));
                        app.persist();
                        let _ = SetTimer(Some(hwnd), TIMER_RECONNECT_ID, delay_ms, None);
                        return LRESULT(0);
                    }
                    let clean_logoff = app.iva_launched_once && (reason == 1 || reason == 2);
                    app.state.phase = if clean_logoff { "idle" } else { "error" }.into();
                    if !clean_logoff {
                        app.state.last_error = Some(format!(
                            "分身会话已断开（代码 {reason}）。请确认已启用远程桌面且当前 Windows 账户已设置密码。"
                        ));
                        app.set_status_text(&format!("分身连接断开（代码 {reason}）"));
                    } else {
                        app.set_status_text("分身会话已正常注销");
                    }
                    app.persist();
                    if clean_logoff {
                        let _ = DestroyWindow(hwnd);
                    }
                }
                return LRESULT(0);
            }
            WM_APP_RDP_LOGON_ERROR => {
                let code = wparam.0 as i32;
                host_log(&format!("RDP event: OnLogonError code={code}"));
                // Negative codes like -2 (LOGON_MSG_SESSION_CONTINUE) are normal logon notifications.
                if code >= 0 {
                    app.state.phase = "error".into();
                    app.state.last_error = Some(format!("桌面分身登录异常（代码 {code}）"));
                    app.set_status_text(&format!("分身登录异常（代码 {code}）"));
                    app.persist();
                }
                return LRESULT(0);
            }
            WM_APP_RDP_FATAL => {
                let code = wparam.0 as i32;
                host_log(&format!("RDP event: OnFatalError code={code}"));
                app.state.phase = "error".into();
                app.state.last_error = Some(format!("桌面分身连接异常（代码 {code}）"));
                app.set_status_text(&format!("分身异常（代码 {code}）"));
                app.persist();
                return LRESULT(0);
            }
            WM_CLOSE => {
                if app.state.phase == "error" || app.state.phase == "idle" {
                    app.logoff_and_exit();
                } else {
                    match confirm_close_action(hwnd) {
                        ID_DLG_HIDE => app.hide_to_background(),
                        ID_DLG_LOGOFF => app.logoff_and_exit(),
                        _ => {}
                    }
                }
                return LRESULT(0);
            }
            WM_DESTROY => {
                if app.tray_added {
                    remove_tray_icon(hwnd);
                }
                for f in [app.font_btn, app.font_btn_bold, app.font_status] {
                    if !f.0.is_null() {
                        let _ = DeleteObject(HGDIOBJ(f.0));
                    }
                }
                PostQuitMessage(0);
                return LRESULT(0);
            }
            _ => {}
        }
    }
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn load_app_icon(hinstance: HINSTANCE) -> HICON {
    unsafe {
        if let Ok(handle) = LoadImageW(
            Some(hinstance),
            PCWSTR(32512usize as *const u16),
            IMAGE_ICON,
            0,
            0,
            LR_DEFAULTSIZE,
        ) {
            return HICON(handle.0);
        }
        LoadIconW(None, IDI_APPLICATION).unwrap_or_default()
    }
}

pub fn run_host_window(opts: HostCliOptions) -> i32 {
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
    let mutex_w = wide(HOST_MUTEX_NAME);
    let mutex = unsafe { CreateMutexW(None, true, PCWSTR(mutex_w.as_ptr())) };
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        let _ = post_host_command(WM_APP_CMD_SHOW);
        if let Ok(h) = mutex {
            let _ = unsafe { CloseHandle(h) };
        }
        return 0;
    }

    let _ = env::ensure_suppress_when_minimized();
    if let Err(err) = env::prepare_environment() {
        let mut st = ChildSessionHostState::default();
        st.phase = "error".into();
        st.last_error = Some(err);
        let _ = state_file::write_state(&st);
        if let Ok(h) = mutex {
            let _ = unsafe { CloseHandle(h) };
        }
        return 2;
    }

    if unsafe { OleInitialize(None) }.is_err() {
        if let Ok(h) = mutex {
            let _ = unsafe { CloseHandle(h) };
        }
        return 3;
    }

    let hmod = unsafe { GetModuleHandleW(None) }.unwrap_or_default();
    let hinstance: HINSTANCE = hmod.into();
    let icon = load_app_icon(hinstance);

    // 工具栏的连续曲率圆角要靠 GDI+ 抗锯齿路径，启动时初始化一次。
    let mut gdip_token: usize = 0;
    let startup_input = GdiplusStartupInput {
        GdiplusVersion: 1,
        ..Default::default()
    };
    let mut startup_output = GdiplusStartupOutput::default();
    let _ = unsafe { GdiplusStartup(&mut gdip_token, &startup_input, &mut startup_output) };

    let cls_w = wide(HOST_WINDOW_CLASS);
    let wc = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        lpfnWndProc: Some(host_wnd_proc),
        hInstance: hinstance,
        hIcon: icon,
        hCursor: unsafe { LoadCursorW(None, IDC_ARROW) }.unwrap_or_default(),
        // 背景由 WM_PAINT 双缓冲绘制，类刷子留空避免白底闪烁。
        hbrBackground: HBRUSH::default(),
        lpszClassName: PCWSTR(cls_w.as_ptr()),
        ..Default::default()
    };
    unsafe { RegisterClassExW(&wc) };

    let title_w = wide("第五人格助手 · 桌面分身 (1920×1080)");
    let Ok(hwnd) = (unsafe {
        CreateWindowExW(
            Default::default(),
            PCWSTR(cls_w.as_ptr()),
            PCWSTR(title_w.as_ptr()),
            WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN | WS_VISIBLE,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            1280,
            780,
            None,
            None,
            Some(hinstance),
            None,
        )
    }) else {
        unsafe { OleUninitialize() };
        return 4;
    };

    let mk_child = |cls: &str, text: &str, id: usize, style: u32| -> HWND {
        let cw = wide(cls);
        let tw = wide(text);
        unsafe {
            CreateWindowExW(
                Default::default(),
                PCWSTR(cw.as_ptr()),
                PCWSTR(tw.as_ptr()),
                WINDOW_STYLE(style),
                0,
                0,
                10,
                10,
                Some(hwnd),
                Some(windows::Win32::UI::WindowsAndMessaging::HMENU(
                    id as *mut c_void,
                )),
                Some(hinstance),
                None,
            )
        }
        .unwrap_or_default()
    };

    let plain = WS_CHILD.0 | WS_VISIBLE.0 | WS_CLIPCHILDREN.0;
    let owner_draw = plain | BS_OWNERDRAW as u32;

    let btn_launch = mk_child("BUTTON", "拉起 IVA", ID_BTN_LAUNCH_IVA, owner_draw);
    let btn_input_lock = mk_child("BUTTON", "禁键鼠", ID_BTN_INPUT_LOCK, owner_draw);
    let btn_mute = mk_child(
        "BUTTON",
        if opts.start_muted {
            "已静音"
        } else {
            "已开声"
        },
        ID_BTN_MUTE,
        owner_draw,
    );
    let btn_menu = mk_child("BUTTON", "更多 ▾", ID_BTN_MENU, owner_draw);
    let btn_min = mk_child("BUTTON", "", ID_BTN_MIN, owner_draw);
    let btn_max = mk_child("BUTTON", "", ID_BTN_MAX, owner_draw);
    let btn_close = mk_child("BUTTON", "", ID_BTN_CLOSE, owner_draw);
    // OWNERDRAW 不自带 hover，逐个挂子类化过程跟踪鼠标进出。
    for b in [
        btn_launch,
        btn_input_lock,
        btn_mute,
        btn_menu,
        btn_min,
        btn_max,
        btn_close,
    ] {
        unsafe {
            let _ = SetWindowSubclass(b, Some(button_subclass_proc), 1, 0);
        }
    }
    let container_hwnd = mk_child("STATIC", "", 0, plain);
    let tray_added = add_tray_icon(hwnd, icon);

    let initial_state = ChildSessionHostState {
        phase: "connecting".into(),
        host_pid: Some(unsafe { GetCurrentProcessId() }),
        host_hwnd: Some(hwnd.0 as isize),
        session_id: env::active_child_session_id(),
        hidden: false,
        muted: opts.start_muted,
        input_locked: opts.default_input_locked,
        auto_launch_game: opts.auto_launch_game,
        auto_start_journal: opts.auto_start_journal,
        auto_start_mode: opts.auto_start_mode.clone(),
        started_at: Some(chrono::Utc::now().to_rfc3339()),
        last_error: None,
    };

    let power = crate::power::PowerManager::default();
    let display_awake = crate::config::load()
        .ok()
        .and_then(|v| v["app"]["prevent_display_sleep"].as_bool())
        .unwrap_or(false);
    let _ = power.apply(true, display_awake);
    set_thread_awake(true);

    let mut app = Box::new(HostApp {
        hwnd,
        hinstance,
        container_hwnd,
        btn_launch,
        btn_input_lock,
        btn_mute,
        btn_menu,
        btn_min,
        btn_max,
        btn_close,
        font_btn: HFONT::default(),
        font_btn_bold: HFONT::default(),
        font_status: HFONT::default(),
        font_dpi: 0,
        status: "正在初始化本地桌面分身…".to_string(),
        divider_x: 0,
        status_left: 0,
        status_right: 0,
        tray_added,
        rdp: None,
        pointer: None,
        power,
        opts,
        state: initial_state,
        iva_launched_once: false,
        closing_for_logoff: false,
        reconnect_attempts: 0,
        connected_since: None,
        gv_watchdog_stop: Arc::new(AtomicBool::new(false)),
        gv_watchdog_started: false,
    });
    app.apply_input_lock_state();
    app.layout();
    app.persist();

    // Capture and normalize HKCU pointer settings inside this child session;
    // the original values are restored on logoff (logoff_and_exit). The main
    // desktop's HKCU is never touched from this process.
    match normalize_pointer_settings() {
        Ok(original) => {
            host_log(&format!(
                "pointer settings normalized: original sensitivity={} speed={}",
                original.sensitivity, original.speed
            ));
            app.pointer = Some(original);
        }
        Err(err) => host_log(&format!("pointer normalize failed: {err}")),
    }

    let app_ptr = Box::into_raw(app);
    unsafe {
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, app_ptr as isize);
        // 触发 WM_NCCALCSIZE 立即移除系统默认标题栏，合并为单栏顶栏。
        let _ = SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        );
        (*app_ptr).layout();
        let _ = SetTimer(Some(hwnd), TIMER_SYNC_ID, 1000, None);
    }

    host_log("Host window ready; creating and connecting MsRdpClient10");
    match RdpClientControl::create_and_connect(
        container_hwnd,
        hwnd,
        CHILD_SESSION_WIDTH,
        CHILD_SESSION_HEIGHT,
    ) {
        Ok(rdp) => unsafe {
            host_log("RdpClientControl::create_and_connect returned Ok");
            (*app_ptr).rdp = Some(rdp);
            (*app_ptr).apply_input_lock_state();
            if !(*app_ptr).state.input_locked {
                (*app_ptr).focus_remote();
            }
        },
        Err(err) => unsafe {
            host_log(&format!(
                "RdpClientControl::create_and_connect failed: {err}"
            ));
            (*app_ptr).state.phase = "error".into();
            (*app_ptr).state.last_error = Some(err.clone());
            (*app_ptr).set_status_text(&format!("分身初始化失败：{err}"));
            (*app_ptr).persist();
        },
    }

    let mut msg = MSG::default();
    while unsafe { GetMessageW(&mut msg, None, 0, 0) }.as_bool() {
        unsafe {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    host_log("Host message loop exited; shutting down cleanly");
    unsafe {
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        drop(Box::from_raw(app_ptr));
        if let Ok(h) = mutex {
            let _ = CloseHandle(h);
        }
    }
    // Intentionally skip OleUninitialize before process::exit(0): mstscax.dll can
    // deadlock waiting on async RDP shutdown threads during COM apartment teardown.
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reconnect_delay_backs_off_and_respects_clean_logoff_and_cap() {
        assert_eq!(reconnect_delay_ms(3, 0, true, false), None);
        assert_eq!(reconnect_delay_ms(1, 0, false, true), None);
        assert_eq!(reconnect_delay_ms(2, 0, false, true), None);
        // Disconnect before child IVA launched still retries even on reason 2.
        assert_eq!(reconnect_delay_ms(2, 0, false, false), Some(3_000));
        let seq: Vec<_> = (0..6)
            .map(|attempt| reconnect_delay_ms(4, attempt, false, true))
            .collect();
        assert_eq!(
            seq,
            vec![
                Some(3_000),
                Some(6_000),
                Some(12_000),
                Some(20_000),
                Some(30_000),
                None,
            ]
        );
    }

    #[test]
    fn gameviewer_targets_include_server_and_client() {
        assert!(GAMEVIEWER_TARGETS
            .iter()
            .any(|name| name.eq_ignore_ascii_case("GameViewer.exe")));
        assert!(GAMEVIEWER_TARGETS
            .iter()
            .any(|name| name.eq_ignore_ascii_case("GameViewerServer.exe")));
    }

    #[test]
    fn merged_titlebar_hit_test_and_input_lock_guard() {
        assert_eq!(compute_nc_hit_test(4, 2, 1280, 768, 48, false, 5, 12), HTTOPLEFT);
        assert_eq!(compute_nc_hit_test(1275, 2, 1280, 768, 48, false, 5, 12), HTTOPRIGHT);
        assert_eq!(compute_nc_hit_test(600, 2, 1280, 768, 48, false, 5, 12), HTTOP);
        assert_eq!(compute_nc_hit_test(600, 24, 1280, 768, 48, false, 5, 12), HTCAPTION);
        assert_eq!(compute_nc_hit_test(600, 2, 1280, 768, 48, true, 5, 12), HTCAPTION);
        assert_eq!(compute_nc_hit_test(600, 48, 1280, 768, 48, false, 5, 12), HTCLIENT);
        assert_eq!(should_forward_relative_mouse(true, false), true);
        assert_eq!(should_forward_relative_mouse(true, true), false);
        assert_eq!(should_forward_relative_mouse(false, false), false);
    }
}

