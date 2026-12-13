"""把剪贴板里的内容直接送进目标窗口（自动粘贴）。

这条路上的三个坑都收在这一个文件里，和栈的数据结构、界面完全解耦，
因为它们是 Win32 层面的现实，不是业务逻辑：

1. 修饰键还按着
   Ctrl+Alt+V 触发热键时，Ctrl 和 Alt 还没松。这时候直接发 Ctrl+V，
   系统收到的是 Ctrl+Alt+V —— 在 Word 里就变成「选择性粘贴」菜单。
   所以必须等修饰键全部抬起再发，超时宁可放弃也不硬发。

2. 前台窗口不一定是目标窗口
   热键路径不弹面板、不抢焦点，前台就是目标，直接发即可。
   面板路径会 focus_force 抢走焦点，得先记下原窗口句柄、再按回去，
   而且 SetForegroundWindow 会被系统静默拒绝，必须自己验证真的换过去了。

3. 别把自己的模拟按键算进键盘统计
   pynput 发出去的按键同样会被我们自己的全局监听到。调用方要在发送前
   打开 tracker 的静默窗口（CountManager.mute）。
"""

import ctypes
import os
import time

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12          # Alt

# 粘贴失败的原因码（界面据此给不同的提示）
OK = 'ok'
REASON_MODIFIERS = 'mods'   # Ctrl/Alt 还按着
REASON_FOCUS = 'focus'      # 目标窗口没拿到前台
REASON_OWN = 'own'          # 目标是桌宠自己的窗口（粘到自己身上没意义）
REASON_ERROR = 'error'


def _user32():
    """按需加载 user32，避免在非 Windows 环境导入即崩。"""
    return ctypes.windll.user32


def modifiers_down():
    """Ctrl / Alt / Shift 里是否还有按着没松的。"""
    u = _user32()
    for vk in (VK_CONTROL, VK_MENU, VK_SHIFT):
        if u.GetAsyncKeyState(vk) & 0x8000:
            return True
    return False


def wait_modifiers_released(timeout=1.5, poll=0.02, is_down=None):
    """等修饰键全部抬起。返回 False 表示超时仍是按着的。

    is_down 可注入，测试里用它替代真实键盘状态。
    """
    check = is_down or modifiers_down
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not check():
            return True
        time.sleep(poll)
    return not check()


def foreground_hwnd():
    """当前前台窗口句柄（取不到时返回 0）。"""
    try:
        return _user32().GetForegroundWindow()
    except Exception:
        return 0


def window_pid(hwnd, _u=None):
    """窗口属于哪个进程。取不到返回 0。"""
    if not hwnd:
        return 0
    try:
        u = _user32()
        pid = ctypes.c_ulong(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value
    except Exception:
        return 0


def is_own_window(hwnd):
    """这个窗口是不是桌宠自己的（自己的话就别往里粘）。"""
    return bool(hwnd) and window_pid(hwnd) == os.getpid()


def focus_window(hwnd, timeout=0.35, poll=0.02):
    """把前台还给 hwnd，并验证真的换过去了。

    SetForegroundWindow 在后台进程上会被系统静默拒绝（只返回失败、不抛异常），
    所以这里不信返回值，只信 GetForegroundWindow 的实际结果。
    """
    if not hwnd:
        return False
    u = _user32()
    try:
        if not u.IsWindow(hwnd):
            return False
        if u.GetForegroundWindow() == hwnd:
            return True
        u.SetForegroundWindow(hwnd)
    except Exception:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if u.GetForegroundWindow() == hwnd:
                return True
        except Exception:
            return False
        time.sleep(poll)
    return False


def send_ctrl_v(delay=0.05):
    """发一次 Ctrl+V。delay 用来等剪贴板内容真正就绪。"""
    from pynput import keyboard
    if delay:
        time.sleep(delay)
    kb = keyboard.Controller()
    with kb.pressed(keyboard.Key.ctrl):
        kb.press('v')
        kb.release('v')
    return True


def auto_paste(hwnd=None, mute=None, wait_mods=True, mute_seconds=0.35,
               timeout=1.5, delay=0.05):
    """把剪贴板内容直接粘到焦点处。

    hwnd 传 None 表示「就用当前前台窗口」（热键路径）；
    传具体句柄表示「先按回这个窗口再粘」（面板路径）。
    mute 是回调，发送前调用它开静默窗口，避免污染键盘统计。

    返回 (成功?, 原因码)。
    """
    if wait_mods and not wait_modifiers_released(timeout):
        return False, REASON_MODIFIERS

    target = hwnd if hwnd else foreground_hwnd()
    if not target:
        return False, REASON_FOCUS
    if is_own_window(target):
        return False, REASON_OWN
    if hwnd and not focus_window(hwnd):
        return False, REASON_FOCUS

    # 最后一道闸：真发按键前再看一眼前台。
    # 上面检查的是「要粘的那个窗口」是不是自己的，这一步检查「此刻真正拿到
    # 前台的是不是自己的」——万一还焦点失败、或者用户刚点了桌宠，就不发。
    # 宁可什么都不粘，也绝不在桌宠自己的窗口里打字。
    if is_own_window(foreground_hwnd()):
        return False, REASON_OWN

    try:
        if mute is not None:
            mute(mute_seconds)
        send_ctrl_v(delay=delay)
    except Exception:
        return False, REASON_ERROR
    return True, OK