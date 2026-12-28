#![cfg(windows)]

use std::{
    ffi::c_void,
    sync::atomic::{AtomicU32, Ordering},
};
use windows::{
    core::{w, IUnknown, Interface, BSTR, GUID, HRESULT, PCWSTR},
    Win32::{
        Foundation::{
            E_NOINTERFACE, E_NOTIMPL, E_POINTER, HWND, LPARAM, S_OK, VARIANT_TRUE, WPARAM,
        },
        Media::Audio::{
            eMultimedia, eRender, IAudioSessionControl2, IAudioSessionManager2,
            IMMDeviceEnumerator, ISimpleAudioVolume, MMDeviceEnumerator,
        },
        System::{
            Com::{
                CoCreateInstance, IConnectionPoint, IConnectionPointContainer, IDispatch,
                IDispatch_Vtbl, ITypeInfo, CLSCTX_ALL, DISPATCH_FLAGS, DISPATCH_METHOD,
                DISPATCH_PROPERTYGET, DISPATCH_PROPERTYPUT, DISPPARAMS, EXCEPINFO,
            },
            LibraryLoader::{GetProcAddress, LoadLibraryW},
            Ole::DISPID_PROPERTYPUT,
            Threading::GetCurrentProcessId,
            Variant::VARIANT,
        },
        UI::WindowsAndMessaging::{PostMessageW, WM_APP},
    },
};

pub const WM_APP_RDP_CONNECTING: u32 = WM_APP + 101;
pub const WM_APP_RDP_CONNECTED: u32 = WM_APP + 102;
pub const WM_APP_RDP_LOGIN_COMPLETE: u32 = WM_APP + 103;
pub const WM_APP_RDP_DISCONNECTED: u32 = WM_APP + 104;
pub const WM_APP_RDP_FATAL: u32 = WM_APP + 105;
pub const WM_APP_RDP_LOGON_ERROR: u32 = WM_APP + 106;

const CLSID_RDP10_NSFS: &str = "{A0C63C30-F08D-4AB4-907C-34905D770C7D}";
const CLSID_RDP9_NSFS: &str = "{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}";
const IID_IMSRDP_EXTENDED_SETTINGS: GUID = GUID::from_u128(0x302D8188_0052_4807_806A_362B628F9AC5);
const DIID_IMSTSC_AX_EVENTS: GUID = GUID::from_u128(0x336D5562_EFA8_482E_8CB3_C5C0FC7A7DB6);
const LOCALE_USER_DEFAULT: u32 = 0x0400;

type AtlAxWinInitFn = unsafe extern "system" fn() -> i32;
type AtlAxCreateControlExFn = unsafe extern "system" fn(
    PCWSTR,
    HWND,
    *mut c_void,
    *mut *mut c_void,
    *mut *mut c_void,
    *const GUID,
    *mut c_void,
) -> HRESULT;

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub struct RdpClientControl {
    dispatch: IDispatch,
    conn_point: Option<IConnectionPoint>,
    advise_cookie: u32,
    relative_mouse_original: Option<bool>,
    relative_mouse_enabled: bool,
}

#[repr(C)]
struct RdpEventSinkObj {
    vtbl: *const IDispatch_Vtbl,
    ref_count: AtomicU32,
    target_hwnd: isize,
}

static RDP_EVENT_SINK_VTBL: IDispatch_Vtbl = IDispatch_Vtbl {
    base__: windows::core::IUnknown_Vtbl {
        QueryInterface: sink_query_interface,
        AddRef: sink_add_ref,
        Release: sink_release,
    },
    GetTypeInfoCount: sink_get_type_info_count,
    GetTypeInfo: sink_get_type_info,
    GetIDsOfNames: sink_get_ids_of_names,
    Invoke: sink_invoke,
};

impl RdpEventSinkObj {
    fn new_unknown(target_hwnd: isize) -> IUnknown {
        let obj = Box::new(Self {
            vtbl: &RDP_EVENT_SINK_VTBL,
            ref_count: AtomicU32::new(1),
            target_hwnd,
        });
        unsafe { IUnknown::from_raw(Box::into_raw(obj) as *mut c_void) }
    }
}

unsafe extern "system" fn sink_query_interface(
    this: *mut c_void,
    riid: *const GUID,
    ppv: *mut *mut c_void,
) -> HRESULT {
    if ppv.is_null() {
        return E_POINTER;
    }
    if riid.is_null() {
        *ppv = std::ptr::null_mut();
        return E_NOINTERFACE;
    }
    let iid = *riid;
    if iid == IUnknown::IID || iid == IDispatch::IID || iid == DIID_IMSTSC_AX_EVENTS {
        sink_add_ref(this);
        *ppv = this;
        S_OK
    } else {
        *ppv = std::ptr::null_mut();
        E_NOINTERFACE
    }
}

unsafe extern "system" fn sink_add_ref(this: *mut c_void) -> u32 {
    let obj = &*(this as *const RdpEventSinkObj);
    obj.ref_count.fetch_add(1, Ordering::Relaxed) + 1
}

unsafe extern "system" fn sink_release(this: *mut c_void) -> u32 {
    let obj = &*(this as *const RdpEventSinkObj);
    let prev = obj.ref_count.fetch_sub(1, Ordering::AcqRel);
    if prev == 1 {
        drop(Box::from_raw(this as *mut RdpEventSinkObj));
        0
    } else {
        prev - 1
    }
}

unsafe extern "system" fn sink_get_type_info_count(
    _this: *mut c_void,
    pctinfo: *mut u32,
) -> HRESULT {
    if pctinfo.is_null() {
        return E_POINTER;
    }
    *pctinfo = 0;
    S_OK
}

unsafe extern "system" fn sink_get_type_info(
    _this: *mut c_void,
    _itinfo: u32,
    _lcid: u32,
    pptinfo: *mut *mut c_void,
) -> HRESULT {
    if !pptinfo.is_null() {
        *pptinfo = std::ptr::null_mut();
    }
    E_NOTIMPL
}

unsafe extern "system" fn sink_get_ids_of_names(
    _this: *mut c_void,
    _riid: *const GUID,
    _rgsznames: *const PCWSTR,
    _cnames: u32,
    _lcid: u32,
    _rgdispid: *mut i32,
) -> HRESULT {
    E_NOTIMPL
}

unsafe extern "system" fn sink_invoke(
    this: *mut c_void,
    dispid: i32,
    _riid: *const GUID,
    _lcid: u32,
    _wflags: DISPATCH_FLAGS,
    pdispparams: *const DISPPARAMS,
    _pvarresult: *mut VARIANT,
    _pexcepinfo: *mut EXCEPINFO,
    _puargerr: *mut u32,
) -> HRESULT {
    let obj = &*(this as *const RdpEventSinkObj);
    let hwnd = HWND(obj.target_hwnd as *mut c_void);
    let first_i32 = || -> i32 {
        if pdispparams.is_null() {
            return 0;
        }
        let dp = &*pdispparams;
        if dp.cArgs == 0 || dp.rgvarg.is_null() {
            return 0;
        }
        let arg = &*dp.rgvarg;
        let vt = arg.Anonymous.Anonymous.vt.0;
        match vt {
            2 => arg.Anonymous.Anonymous.Anonymous.iVal as i32,
            3 | 22 => arg.Anonymous.Anonymous.Anonymous.lVal,
            19 | 23 => arg.Anonymous.Anonymous.Anonymous.ulVal as i32,
            _ => arg.Anonymous.Anonymous.Anonymous.lVal,
        }
    };
    match dispid {
        1 => {
            let _ = PostMessageW(Some(hwnd), WM_APP_RDP_CONNECTING, WPARAM(0), LPARAM(0));
        }
        2 => {
            let _ = PostMessageW(Some(hwnd), WM_APP_RDP_CONNECTED, WPARAM(0), LPARAM(0));
        }
        3 => {
            let _ = PostMessageW(Some(hwnd), WM_APP_RDP_LOGIN_COMPLETE, WPARAM(0), LPARAM(0));
        }
        4 => {
            let reason = first_i32();
            let _ = PostMessageW(
                Some(hwnd),
                WM_APP_RDP_DISCONNECTED,
                WPARAM(reason as usize),
                LPARAM(0),
            );
        }
        10 => {
            let code = first_i32();
            let _ = PostMessageW(
                Some(hwnd),
                WM_APP_RDP_FATAL,
                WPARAM(code as usize),
                LPARAM(0),
            );
        }
        15 => {
            if !pdispparams.is_null() {
                let dp = &*pdispparams;
                if dp.cArgs >= 1 && !dp.rgvarg.is_null() {
                    let arg = &*dp.rgvarg;
                    let pbool = arg.Anonymous.Anonymous.Anonymous.pboolVal;
                    if !pbool.is_null() {
                        *pbool = VARIANT_TRUE;
                    }
                }
            }
        }
        22 => {
            let code = first_i32();
            let _ = PostMessageW(
                Some(hwnd),
                WM_APP_RDP_LOGON_ERROR,
                WPARAM(code as usize),
                LPARAM(0),
            );
        }
        _ => {}
    }
    S_OK
}

fn get_dispid(disp: &IDispatch, name: &str) -> Result<i32, String> {
    let w = wide(name);
    let mut ptr = PCWSTR(w.as_ptr());
    let mut dispid = 0i32;
    unsafe {
        disp.GetIDsOfNames(
            &GUID::zeroed(),
            &mut ptr,
            1,
            LOCALE_USER_DEFAULT,
            &mut dispid,
        )
    }
    .map_err(|e| format!("查询 RDP 属性 {name} 失败：{e}"))?;
    Ok(dispid)
}

fn put_prop(disp: &IDispatch, name: &str, value: VARIANT) -> Result<(), String> {
    let dispid = get_dispid(disp, name)?;
    let mut arg = value;
    let mut named = DISPID_PROPERTYPUT;
    let dp = DISPPARAMS {
        rgvarg: &mut arg,
        rgdispidNamedArgs: &mut named,
        cArgs: 1,
        cNamedArgs: 1,
    };
    unsafe {
        disp.Invoke(
            dispid,
            &GUID::zeroed(),
            LOCALE_USER_DEFAULT,
            DISPATCH_PROPERTYPUT,
            &dp,
            None,
            None,
            None,
        )
    }
    .map_err(|e| format!("设置 RDP 属性 {name} 失败：{e}"))
}

fn get_prop_dispatch(disp: &IDispatch, name: &str) -> Result<IDispatch, String> {
    let dispid = get_dispid(disp, name)?;
    let dp = DISPPARAMS::default();
    let mut result = VARIANT::default();
    unsafe {
        disp.Invoke(
            dispid,
            &GUID::zeroed(),
            LOCALE_USER_DEFAULT,
            DISPATCH_PROPERTYGET,
            &dp,
            Some(&mut result),
            None,
            None,
        )
    }
    .map_err(|e| format!("读取 RDP 对象 {name} 失败：{e}"))?;
    IDispatch::try_from(&result).map_err(|e| format!("转换 RDP 对象 {name} 失败：{e}"))
}

fn get_prop_bool(disp: &IDispatch, name: &str) -> Result<bool, String> {
    let dispid = get_dispid(disp, name)?;
    let dp = DISPPARAMS::default();
    let mut result = VARIANT::default();
    unsafe {
        disp.Invoke(
            dispid,
            &GUID::zeroed(),
            LOCALE_USER_DEFAULT,
            DISPATCH_PROPERTYGET,
            &dp,
            Some(&mut result),
            None,
            None,
        )
    }
    .map_err(|e| format!("读取 RDP 布尔属性 {name} 失败：{e}"))?;
    bool::try_from(&result).map_err(|e| format!("转换 RDP 布尔属性 {name} 失败：{e}"))
}

fn call_void(disp: &IDispatch, name: &str) -> Result<(), String> {
    let dispid = get_dispid(disp, name)?;
    let dp = DISPPARAMS::default();
    unsafe {
        disp.Invoke(
            dispid,
            &GUID::zeroed(),
            LOCALE_USER_DEFAULT,
            DISPATCH_METHOD,
            &dp,
            None,
            None,
            None,
        )
    }
    .map_err(|e| format!("调用 RDP 方法 {name} 失败：{e}"))
}

fn set_extended_bool_property(disp: &IDispatch, name: &str, enabled: bool) -> Result<(), String> {
    let mut ext_raw: *mut c_void = std::ptr::null_mut();
    let qi_hr = unsafe {
        (disp.vtable().base__.QueryInterface)(
            disp.as_raw(),
            &IID_IMSRDP_EXTENDED_SETTINGS,
            &mut ext_raw,
        )
    };
    if qi_hr.is_err() || ext_raw.is_null() {
        return Err(format!("获取 IMsRdpExtendedSettings 接口失败：{qi_hr:?}"));
    }
    // IMsRdpExtendedSettings inherits IUnknown: vtable[3] = put_Property(BSTR, VARIANT*)
    let vtbl = unsafe { *(ext_raw as *const *const usize) };
    let put_fn: unsafe extern "system" fn(*mut c_void, *const u16, *const VARIANT) -> HRESULT =
        unsafe { std::mem::transmute(*vtbl.add(3)) };
    let release_fn: unsafe extern "system" fn(*mut c_void) -> u32 =
        unsafe { std::mem::transmute(*vtbl.add(2)) };

    let bstr = BSTR::from(name);
    let bstr_raw: *const u16 = unsafe { *((&bstr as *const BSTR) as *const *const u16) };
    let val = VARIANT::from(enabled);
    let hr = unsafe { put_fn(ext_raw, bstr_raw, &val) };
    unsafe { release_fn(ext_raw) };
    if hr.is_err() {
        return Err(format!("设置扩展属性 {name} 失败：{hr:?}"));
    }
    Ok(())
}

impl RdpClientControl {
    pub fn create_configured(
        container_hwnd: HWND,
        notify_hwnd: HWND,
        width: i32,
        height: i32,
    ) -> Result<Self, String> {
        let atl = unsafe { LoadLibraryW(w!("atl.dll")) }
            .map_err(|e| format!("加载 atl.dll 失败：{e}"))?;
        let init_sym = unsafe { GetProcAddress(atl, windows::core::s!("AtlAxWinInit")) }
            .ok_or("atl.dll 缺少 AtlAxWinInit")?;
        let create_sym = unsafe { GetProcAddress(atl, windows::core::s!("AtlAxCreateControlEx")) }
            .ok_or("atl.dll 缺少 AtlAxCreateControlEx")?;
        let atl_init: AtlAxWinInitFn = unsafe { std::mem::transmute(init_sym) };
        let atl_create: AtlAxCreateControlExFn = unsafe { std::mem::transmute(create_sym) };
        if unsafe { atl_init() } == 0 {
            return Err("AtlAxWinInit 初始化失败".into());
        }

        let mut unk_raw: *mut c_void = std::ptr::null_mut();
        let mut last_hr = HRESULT(0);
        // REFIID iidSink is dereferenced unconditionally by atl.dll; must point to IID_NULL, never null!
        let iid_null = GUID::zeroed();
        for clsid in [CLSID_RDP10_NSFS, CLSID_RDP9_NSFS] {
            let w_clsid = wide(clsid);
            last_hr = unsafe {
                atl_create(
                    PCWSTR(w_clsid.as_ptr()),
                    container_hwnd,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    &mut unk_raw,
                    &iid_null,
                    std::ptr::null_mut(),
                )
            };
            if last_hr.is_ok() && !unk_raw.is_null() {
                break;
            }
        }
        if last_hr.is_err() || unk_raw.is_null() {
            return Err(format!("创建系统 RDP ActiveX 控件失败：{last_hr:?}"));
        }

        let unk = unsafe { windows::core::IUnknown::from_raw(unk_raw) };
        let dispatch: IDispatch = unk
            .cast()
            .map_err(|e| format!("获取 RDP IDispatch 接口失败：{e}"))?;

        let (conn_point, advise_cookie) = {
            let cpc: IConnectionPointContainer = dispatch
                .cast()
                .map_err(|e| format!("获取 RDP 事件容器失败：{e}"))?;
            let cp = unsafe { cpc.FindConnectionPoint(&DIID_IMSTSC_AX_EVENTS) }
                .map_err(|e| format!("查找 IMsTscAxEvents 连接点失败：{e}"))?;
            let sink = RdpEventSinkObj::new_unknown(notify_hwnd.0 as isize);
            let cookie =
                unsafe { cp.Advise(&sink) }.map_err(|e| format!("订阅 RDP 事件失败：{e}"))?;
            (Some(cp), cookie)
        };

        // Configure loopback Child Session (official Microsoft API, zero credential bypass).
        put_prop(&dispatch, "Server", VARIANT::from("localhost"))?;
        put_prop(&dispatch, "DesktopWidth", VARIANT::from(width))?;
        put_prop(&dispatch, "DesktopHeight", VARIANT::from(height))?;
        put_prop(&dispatch, "ColorDepth", VARIANT::from(32i32))?;
        set_extended_bool_property(&dispatch, "ConnectToChildSession", true)?;

        if let Ok(adv2) = get_prop_dispatch(&dispatch, "AdvancedSettings2") {
            let _ = put_prop(&adv2, "SmartSizing", VARIANT::from(true));
            let _ = put_prop(&adv2, "DisplayConnectionBar", VARIANT::from(false));
            let _ = put_prop(&adv2, "PinConnectionBar", VARIANT::from(false));
            // 避免后台连接/重连时主动抢夺主桌面焦点并吸附鼠标；解锁态由宿主 WM_ACTIVATE 主动交还焦点。
            let _ = put_prop(&adv2, "GrabFocusOnConnect", VARIANT::from(false));
            let _ = put_prop(&adv2, "RedirectClipboard", VARIANT::from(false));
            let _ = put_prop(&adv2, "RedirectPrinters", VARIANT::from(false));
            let _ = put_prop(&adv2, "RedirectDrives", VARIANT::from(false));
            let _ = put_prop(&adv2, "RedirectSmartCards", VARIANT::from(false));
            let _ = put_prop(&adv2, "EnableWindowsKey", VARIANT::from(0i32));
            let _ = put_prop(&adv2, "KeyboardHookMode", VARIANT::from(1i32));
            // KeyboardHookMode belongs to IMsRdpClientSecuredSettings. The
            // AdvancedSettings2 dispatch above is accepted by some builds but
            // silently drops the value, so set the documented interface too.
            for name in ["SecuredSettings", "SecuredSettings2"] {
                if let Ok(secured) = get_prop_dispatch(&dispatch, name) {
                    let _ = put_prop(&secured, "KeyboardHookMode", VARIANT::from(1i32));
                }
            }
            // Local playback + WASAPI process mute allows instant live mute/unmute without reconnecting.
            let _ = put_prop(&adv2, "AudioRedirectionMode", VARIANT::from(0i32));
        }
        // Capture the original relative-mouse setting before we touch it. It is
        // restored on disconnect/drop; idle/stop/lobby defaults to false.
        let relative_original = get_prop_bool(&dispatch, "RelativeMouseMode").ok();
        if let Ok(adv7) = get_prop_dispatch(&dispatch, "AdvancedSettings7") {
            let _ = put_prop(&adv7, "EnableCredSspSupport", VARIANT::from(true));
            // Never force raw relative deltas on by default; the AI requests it
            // briefly only while continuously turning the camera.
            let _ = put_prop(&adv7, "RelativeMouseMode", VARIANT::from(false));
        }

        Ok(Self {
            dispatch,
            conn_point,
            advise_cookie,
            relative_mouse_original: relative_original,
            relative_mouse_enabled: false,
        })
    }

    /// Toggle RDP relative-mouse mode. Idempotent; returns whether the write
    /// succeeded. The idle/stop/lobby/disconnected state is always false.
    pub fn set_relative_mouse_mode(&mut self, enabled: bool) -> bool {
        let adv7 = match get_prop_dispatch(&self.dispatch, "AdvancedSettings7") {
            Ok(adv7) => adv7,
            Err(_) => return false,
        };
        if put_prop(&adv7, "RelativeMouseMode", VARIANT::from(enabled)).is_err() {
            return false;
        }
        self.relative_mouse_enabled = enabled;
        true
    }

    /// Best-effort update of RDP KeyboardHookMode (0=local, 1=remote).
    /// Some mstscax builds ignore updates after connect; callers pair this with
    /// EnableWindow(container, false) for hard input blocking.
    pub fn set_keyboard_hook_mode(&mut self, mode: i32) -> bool {
        let mut ok = false;
        if let Ok(adv2) = get_prop_dispatch(&self.dispatch, "AdvancedSettings2") {
            ok |= put_prop(&adv2, "KeyboardHookMode", VARIANT::from(mode)).is_ok();
        }
        for name in ["SecuredSettings", "SecuredSettings2"] {
            if let Ok(secured) = get_prop_dispatch(&self.dispatch, name) {
                ok |= put_prop(&secured, "KeyboardHookMode", VARIANT::from(mode)).is_ok();
            }
        }
        ok
    }

    /// Restore the original relative-mouse setting captured at connect.
    fn restore_relative_mouse(&mut self) {
        let Some(original) = self.relative_mouse_original else {
            return;
        };
        if let Ok(adv7) = get_prop_dispatch(&self.dispatch, "AdvancedSettings7") {
            let _ = put_prop(&adv7, "RelativeMouseMode", VARIANT::from(original));
        }
        self.relative_mouse_enabled = false;
    }

    pub fn connect(&self) -> Result<(), String> {
        call_void(&self.dispatch, "Connect")
    }

    pub fn create_and_connect(
        container_hwnd: HWND,
        notify_hwnd: HWND,
        width: i32,
        height: i32,
    ) -> Result<Self, String> {
        let ctrl = Self::create_configured(container_hwnd, notify_hwnd, width, height)?;
        ctrl.connect()?;
        Ok(ctrl)
    }

    pub fn disconnect(&self) {
        let _ = call_void(&self.dispatch, "Disconnect");
    }
}

impl Drop for RdpClientControl {
    fn drop(&mut self) {
        self.restore_relative_mouse();
        if let Some(cp) = self.conn_point.take() {
            if self.advise_cookie != 0 {
                unsafe {
                    let _ = cp.Unadvise(self.advise_cookie);
                }
            }
        }
    }
}

pub fn set_own_process_audio_mute(muted: bool) -> bool {
    let my_pid = unsafe { GetCurrentProcessId() };
    let Ok(enumerator) = (unsafe {
        CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL)
    }) else {
        return false;
    };
    let Ok(device) = (unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eMultimedia) }) else {
        return false;
    };
    let Ok(manager) = (unsafe { device.Activate::<IAudioSessionManager2>(CLSCTX_ALL, None) }) else {
        return false;
    };
    let Ok(sessions) = (unsafe { manager.GetSessionEnumerator() }) else {
        return false;
    };
    let Ok(count) = (unsafe { sessions.GetCount() }) else {
        return false;
    };
    let mut updated = false;
    for index in 0..count {
        let Ok(ctrl) = (unsafe { sessions.GetSession(index) }) else {
            continue;
        };
        let Ok(ctrl2) = ctrl.cast::<IAudioSessionControl2>() else {
            continue;
        };
        let Ok(pid) = (unsafe { ctrl2.GetProcessId() }) else {
            continue;
        };
        if pid != my_pid {
            continue;
        }
        if let Ok(vol) = ctrl.cast::<ISimpleAudioVolume>() {
            if unsafe { vol.SetMute(muted, std::ptr::null()) }.is_ok() {
                updated = true;
            }
        }
    }
    updated
}