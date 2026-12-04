"""退出时统一释放输入；失败可见，重试不依赖本地虚假清空。"""


def release_inputs(motion, inp, log=print, attempts=2):
    """尽力释放各通道，返回是否已由通道确认成功；一个失败不阻断其他通道。"""
    errors = []
    for attempt in range(max(1, int(attempts))):
        errors = []
        for label, obj, method in (("移动/转向", motion, "stop"),
                                   ("键盘/IPC触点", inp, "release_all")):
            fn = getattr(obj, method, None)
            if fn is None:
                continue
            try:
                fn()
            except Exception as exc:
                errors.append((label, exc))
                log("[退出] %s释放失败（第%d次）：%s: %s"
                    % (label, attempt + 1, type(exc).__name__, exc))
        if not errors:
            log("[退出] 输入通道已确认释放")
            return True
    log("[退出] ⚠️ 输入释放仍未确认，不能记成已松手：%s"
        % "; ".join("%s: %s" % (label, exc) for label, exc in errors))
    return False
