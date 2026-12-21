from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


def _point_struct(x: int, y: int) -> _POINT:
    return _POINT(int(x), int(y))


def _value_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _msaa_variant_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def msaa_accessible_at_point(x: int, y: int) -> tuple[Any, Any, dict[str, Any]]:
    """Return the MSAA accessible object at a screen point and its child token."""
    from comtypes import POINTER
    from comtypes.automation import VARIANT
    from comtypes.gen import Accessibility

    point = _point_struct(x, y)
    accessible = POINTER(Accessibility.IAccessible)()
    child_variant = VARIANT()
    oleacc = ctypes.WinDLL("oleacc.dll")
    func = oleacc.AccessibleObjectFromPoint
    func.argtypes = [_POINT, ctypes.POINTER(POINTER(Accessibility.IAccessible)), ctypes.POINTER(VARIANT)]
    func.restype = ctypes.c_long
    hr = func(point, ctypes.byref(accessible), ctypes.byref(child_variant))
    if hr < 0 or not accessible:
        raise OSError(f"AccessibleObjectFromPoint failed: hr={hr}")
    return accessible, child_variant, {"x": int(x), "y": int(y)}


def _child_from_variant(accessible: Any, child_variant: Any) -> Any:
    # IAccessible methods take either a child ID (VT_I4) or a child dispatch
    # pointer (VT_DISPATCH); comtypes accepts the VARIANT directly.
    return child_variant


def msaa_hit_test(hwnd: int, x: int, y: int) -> tuple[Any, Any, dict[str, Any]]:
    """Get the MSAA child under a point using AccessibleObjectFromWindow."""
    from comtypes import GUID, POINTER
    from comtypes.automation import VARIANT
    from comtypes.gen import Accessibility

    oleacc = ctypes.WinDLL("oleacc.dll")
    accessible = POINTER(Accessibility.IAccessible)()
    iid = GUID("{618736E0-3C3D-11CF-810C-00AA00389B71}")
    func = oleacc.AccessibleObjectFromWindow
    func.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(POINTER(Accessibility.IAccessible))]
    func.restype = ctypes.c_long
    # OBJID_CLIENT = -4
    hr = func(wintypes.HWND(int(hwnd)), wintypes.DWORD(0xFFFFFFFC), ctypes.byref(iid), ctypes.byref(accessible))
    if hr < 0 or not accessible:
        raise OSError(f"AccessibleObjectFromWindow failed: hr={hr}")
    child = accessible.accHitTest(int(x), int(y))
    info = {"hit_test_type": int(getattr(child, "vt", 0))}
    return accessible, child, info


def msaa_click_at_point(
    x: int,
    y: int,
    labels: tuple[str, ...] = ("进入游戏",),
    hwnd: int = 0,
) -> tuple[bool, dict[str, Any]]:
    info: dict[str, Any] = {"point": {"x": int(x), "y": int(y)}, "labels": list(labels)}
    try:
        accessible, child, hit_info = msaa_accessible_at_point(x, y)
        if int(hwnd):
            try:
                accessible, child, hit_info = msaa_hit_test(int(hwnd), x, y)
            except Exception as hit_error:
                hit_info = {"hit_test_error": repr(hit_error)}
        info.update(hit_info)
        child_token = _child_from_variant(accessible, child)
        try:
            name = _msaa_variant_text(accessible.accName(child_token))
        except Exception:
            name = ""
        try:
            role = int(accessible.accRole(child_token))
        except Exception:
            role = -1
        try:
            default_action = _msaa_variant_text(accessible.accDefaultAction(child_token))
        except Exception:
            default_action = ""
        info.update({"name": name, "role": role, "default_action": default_action})
        # Do not invoke an arbitrary accessible object: the account dialog's
        # custom popup can expose the whole window as role 16 with no name.
        # Only invoke a clear push-button or an object whose name/default action
        # explicitly identifies the login button.
        is_push_button = role == 43  # ROLE_SYSTEM_PUSHBUTTON
        name_matches = name.strip() in labels
        action_matches = "进入游戏" in default_action
        if name_matches or (is_push_button and (default_action or name)):
            accessible.accDoDefaultAction(child_token)
            info["invoked"] = True
            return True, info
        info["error"] = "button_not_found"
        return False, info
    except Exception as error:
        info["error"] = repr(error)
        return False, info
