from __future__ import annotations

from typing import Any


def _uia_module():
    try:
        from comtypes.gen import UIAutomationClient as uia
    except ImportError:
        import comtypes.client

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia
    return uia


def click_named_button(hwnd: int, labels: tuple[str, ...] = ("进入游戏",)) -> tuple[bool, dict[str, Any]]:
    """Invoke a UIA button by accessible name inside a top-level window.

    MPAY_LOGIN is a separate top-level login window. Its visible button is not
    reliably activated by synthetic mouse messages in a child RDP session,
    but UI Automation can address the control directly when the dialog exposes
    an Invoke pattern.
    """
    info: dict[str, Any] = {"hwnd": int(hwnd), "labels": list(labels), "names": []}
    if not hwnd:
        info["error"] = "missing_hwnd"
        return False, info
    try:
        import comtypes.client

        uia = _uia_module()
        automation = comtypes.client.CreateObject(uia.CUIAutomation)
        root = automation.ElementFromHandle(int(hwnd))
        if root is None:
            info["error"] = "no_uia_root"
            return False, info
        info["root_name"] = str(root.GetCurrentPropertyValue(uia.UIA_NamePropertyId))
        info["root_class"] = str(root.GetCurrentPropertyValue(uia.UIA_ClassNamePropertyId))

        for label in labels:
            condition = automation.CreatePropertyCondition(uia.UIA_NamePropertyId, label)
            elements = root.FindAll(uia.TreeScope_Descendants, condition)
            if elements is None or elements.Length == 0:
                continue
            info["matched_label"] = label
            info["matched_count"] = int(elements.Length)
            for index in range(elements.Length):
                element = elements.GetElement(index)
                if element is None:
                    continue
                try:
                    pattern = element.GetCurrentPattern(uia.UIA_InvokePatternId)
                    invoke = pattern.QueryInterface(uia.IUIAutomationInvokePattern)
                    invoke.Invoke()
                    info["invoked"] = True
                    return True, info
                except Exception as error:
                    info["invoke_error"] = repr(error)
        # Record a few accessible names for diagnostics when the exact label
        # is not exposed by the custom MPAY control.
        all_elements = root.FindAll(
            uia.TreeScope_Descendants,
            automation.CreateTrueCondition(),
        )
        names: list[str] = []
        if all_elements is not None:
            for index in range(min(int(all_elements.Length), 80)):
                element = all_elements.GetElement(index)
                if element is None:
                    continue
                try:
                    name = str(element.GetCurrentPropertyValue(uia.UIA_NamePropertyId))
                except Exception:
                    continue
                if name and name not in names:
                    names.append(name)
        info["names"] = names
        info["error"] = "button_not_found"
        return False, info
    except Exception as error:
        info["error"] = repr(error)
        return False, info

