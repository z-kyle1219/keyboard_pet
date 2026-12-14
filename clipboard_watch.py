"""剪贴板监听与读写：轮询系统序列号，变了才读内容。

为什么是轮询而不是事件（三条路的取舍）：

- `AddClipboardFormatListener` 能得到真正的 `WM_CLIPBOARDUPDATE`，但必须在
  独立线程里自己跑一套 Win32 消息循环，而 tkinter 已经占着主线程，
  两套消息循环并存容易互相饿死，代码量也翻倍。
- 靠 pynput 监听 Ctrl+C 是最省事的，但**抓不到**右键菜单里的「复制」、
  菜单栏的复制、以及程序内部自己写剪贴板，而且拿不到内容。
- `GetClipboardSequenceNumber` 只读一个整数：系统每次剪贴板变更就让它 +1。
  350ms 轮询一次的开销可以忽略，不需要窗口、不需要消息循环、跟 Tk 完全不抢资源。

隐私口径（与 translate / 琥珀一致）：
- 内容**不落库、不写日志**，只在内存栈里短暂存在。
- 识别 Windows 自己的「别记录我」标记，命中就跳过——密码管理器复制密码时
  会设这些标记，这样它们既不会进系统 Win+V，也不会进我们的栈。
- 启动时不接收「本次启动之前」的剪贴板内容，避免把启动瞬间剪贴板里的
  密码悄悄收进栈。
"""

import ctypes
import io
import sys
import threading
from ctypes import wintypes

from logger import logger

# 单张图片超过这个像素数就不收（避免解码/压缩把轮询线程堵住）
MAX_IMAGE_PIXELS = 40_000_000

# 轮询间隔（秒）。剪贴板不是实时协作系统，350ms 的延迟人感觉不到。
POLL_INTERVAL = 0.35

CF_TEXT = 1
CF_DIB = 8
CF_DIBV5 = 17
CF_BITMAP = 2
CF_UNICODETEXT = 13

GMEM_MOVEABLE = 0x0002

# 存在这些格式就表示「别记录我」（密码管理器 / Windows 自己会设）
_PRESENCE_BLOCKS = (
    'ExcludeClipboardContentFromMonitorProcessing',
    'Clipboard Viewer Ignore',
)
# 这些格式的值是 DWORD，值为 0 才表示「别记录我」
_ZERO_BLOCKS = (
    'CanIncludeInClipboardHistory',
    'CanUploadToCloudClipboard',
)


class _Api:
    """Win32 函数签名。

    64 位下 HANDLE 是指针，ctypes 默认把返回值当 int 会截断成 32 位，
    GlobalLock 拿到错地址就会直接崩进程——所以这里必须逐个声明。
    """

    available = False


_api = _Api()

if sys.platform == 'win32':
    try:
        _user32 = ctypes.WinDLL('user32', use_last_error=True)
        _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

        _user32.GetClipboardSequenceNumber.argtypes = []
        _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

        _user32.OpenClipboard.argtypes = [wintypes.HWND]
        _user32.OpenClipboard.restype = wintypes.BOOL
        _user32.CloseClipboard.argtypes = []
        _user32.CloseClipboard.restype = wintypes.BOOL
        _user32.EmptyClipboard.argtypes = []
        _user32.EmptyClipboard.restype = wintypes.BOOL

        _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        _user32.GetClipboardData.argtypes = [wintypes.UINT]
        _user32.GetClipboardData.restype = wintypes.HANDLE
        _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        _user32.SetClipboardData.restype = wintypes.HANDLE
        _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        _user32.RegisterClipboardFormatW.restype = wintypes.UINT

        _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        _kernel32.GlobalAlloc.restype = ctypes.c_void_p
        _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        _kernel32.GlobalLock.restype = ctypes.c_void_p
        _kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
        _kernel32.GlobalSize.restype = ctypes.c_size_t
        _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        _kernel32.GlobalUnlock.restype = wintypes.BOOL
        _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        _kernel32.GlobalFree.restype = ctypes.c_void_p

        _api.available = True
    except Exception:  # pragma: no cover - 非 Windows 环境走这里
        logger.exception('剪贴板 Win32 API 初始化失败')


# ---------------------------------------------------------------- 基础读取
def sequence_number():
    """当前剪贴板序列号；不可用时返回 0。"""
    if not _api.available:
        return 0
    return int(_user32.GetClipboardSequenceNumber())


def _read_text_locked():
    """剪贴板已打开的前提下读 CF_UNICODETEXT。"""
    handle = _user32.GetClipboardData(CF_UNICODETEXT)
    if not handle:
        return ''
    ptr = _kernel32.GlobalLock(handle)
    if not ptr:
        return ''
    try:
        return ctypes.wstring_at(ptr)
    finally:
        _kernel32.GlobalUnlock(handle)


def _read_dword_locked(fmt_id):
    """读 CF 里存的 4 字节整数（CanIncludeInClipboardHistory 之类）。"""
    handle = _user32.GetClipboardData(fmt_id)
    if not handle:
        return None
    ptr = _kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.c_uint32.from_address(ptr).value
    finally:
        _kernel32.GlobalUnlock(handle)


def _fmt_id(name):
    fid = _user32.RegisterClipboardFormatW(name)
    return int(fid or 0)


def is_excluded_locked():
    """剪贴板已打开的前提下，判断内容是否带「别记录我」标记。"""
    for name in _PRESENCE_BLOCKS:
        fid = _fmt_id(name)
        if fid and _user32.IsClipboardFormatAvailable(fid):
            return True
    for name in _ZERO_BLOCKS:
        fid = _fmt_id(name)
        if not fid or not _user32.IsClipboardFormatAvailable(fid):
            continue
        if _read_dword_locked(fid) == 0:
            return True
    return False


def _read_mime_png():
    fmt = _fmt_id('image/png')
    if not fmt or not _user32.OpenClipboard(None):
        return None
    try:
        if is_excluded_locked():
            return None
        handle = _user32.GetClipboardData(fmt)
        size = _kernel32.GlobalSize(handle) if handle else 0
        if not 0 < size <= MAX_IMAGE_PIXELS * 4:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.string_at(ptr, size)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _grab_image():
    """读剪贴板里的位图，压成 PNG 字节。

    放在锁外调用：PIL 自己会开关剪贴板，套在我们的 OpenClipboard 里会失败。
    """
    try:
        from PIL import Image, ImageGrab
    except Exception:
        return None
    try:
        grabbed = ImageGrab.grabclipboard()
    except Exception:
        # 剪贴板被别的程序占着时 PIL 会抛异常，这很正常，直接跳过
        grabbed = None
    if not isinstance(grabbed, Image.Image):
        data = _read_mime_png()
        if not data:
            return None
        try:
            grabbed = Image.open(io.BytesIO(data), formats=['PNG'])
        except (OSError, Image.DecompressionBombError):
            return None
    width, height = grabbed.size
    if not width or not height:
        return None
    if width * height > MAX_IMAGE_PIXELS:
        logger.info('剪贴板图片过大已跳过：%sx%s', width, height)
        return None
    try:
        buf = io.BytesIO()
        grabbed.save(buf, 'PNG')
        return buf.getvalue(), width, height
    except Exception:
        logger.exception('剪贴板图片转码失败')
        return None


# ---------------------------------------------------------------- 对外读取
def snapshot():
    """读一次剪贴板。

    返回：
        返回 (条目列表, 是否需要重试)。
    """
    if not _api.available:
        return [], False
    if not _user32.OpenClipboard(None):
        return [], True
    items = []
    has_image = False
    try:
        if is_excluded_locked():
            return [], False
        if _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            text = _read_text_locked()
            if text and text.strip():
                items.append(('text', text))
        has_image = any(
            _user32.IsClipboardFormatAvailable(fmt)
            for fmt in (CF_DIB, CF_DIBV5, CF_BITMAP, _fmt_id('PNG'), _fmt_id('image/png'))
            if fmt
        )
    except Exception:
        logger.exception('读取剪贴板失败')
        return [], False
    finally:
        _user32.CloseClipboard()

    if has_image:
        grabbed = _grab_image()
        if grabbed is None:
            return items, True
        items.append(('image', grabbed))
    return items, False


# ---------------------------------------------------------------- 对外写入
def write_text(text, hwnd=None):
    """把文本写回系统剪贴板。成功返回 True。"""
    if not _api.available or not isinstance(text, str):
        return False
    data = text.encode('utf-16-le') + b'\x00\x00'
    if not _user32.OpenClipboard(hwnd):
        return False
    handle = None
    try:
        if not _user32.EmptyClipboard():
            return False
        handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _kernel32.GlobalUnlock(handle)
        # SetClipboardData 成功后内存归系统管，不能再 GlobalFree
        if not _user32.SetClipboardData(CF_UNICODETEXT, handle):
            return False
        handle = None
        return True
    finally:
        if handle:
            _kernel32.GlobalFree(handle)
        _user32.CloseClipboard()


def _to_dib(png_bytes):
    """PNG → CF_DIB 数据（BMP 去掉 14 字节文件头）。"""
    from PIL import Image

    with Image.open(io.BytesIO(png_bytes)) as img:
        rgb = img.convert('RGB')
        buf = io.BytesIO()
        rgb.save(buf, 'BMP')
    return buf.getvalue()[14:]


def write_image(png_bytes, hwnd=None):
    """把图片写回系统剪贴板。成功返回 True。"""
    if not _api.available or not png_bytes:
        return False
    try:
        dib = _to_dib(png_bytes)
    except Exception:
        logger.exception('图片转 DIB 失败')
        return False
    if not _user32.OpenClipboard(hwnd):
        return False
    handle = None
    try:
        if not _user32.EmptyClipboard():
            return False
        handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
        if not handle:
            return False
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, dib, len(dib))
        finally:
            _kernel32.GlobalUnlock(handle)
        if not _user32.SetClipboardData(CF_DIB, handle):
            return False
        handle = None
        return True
    finally:
        if handle:
            _kernel32.GlobalFree(handle)
        _user32.CloseClipboard()


# ---------------------------------------------------------------- 监听线程
class ClipboardWatcher(threading.Thread):
    """后台轮询线程：发现剪贴板变了就交给栈。

    on_change(item) 在**本线程**里被调用，碰界面必须先 root.after 甩回主线程。
    """

    def __init__(self, stack, on_change=None, interval=POLL_INTERVAL):
        super().__init__(daemon=True, name='clipboard-watcher')
        self._stack = stack
        self._on_change = on_change
        self._interval = max(0.1, float(interval))
        self._stop_event = threading.Event()
        # 启动时对齐当前序列号：本次启动之前的内容不接收
        self._last_seq = sequence_number()
        # 自己写剪贴板会产生一次序列号变化，要忽略掉，否则会把
        # 「我刚粘出去的内容」当成新复制的内容又压回栈里
        self._ignore_seq = -1

    def mark_self_write(self):
        """在写剪贴板**之后**调用，把这次变化标记为自己的回声。"""
        self._ignore_seq = sequence_number()

    def stop(self):
        self._stop_event.set()

    def run(self):
        if not _api.available:
            return
        retry_seq = None
        attempts = 0
        while not self._stop_event.wait(self._interval):
            try:
                seq = sequence_number()
                if seq == self._last_seq:
                    continue
                if seq == self._ignore_seq:
                    self._last_seq = seq
                    continue
                if seq != retry_seq:
                    retry_seq = seq
                    attempts = 0
                snapshots, should_retry = snapshot()
                if sequence_number() != seq:
                    continue
                if should_retry:
                    attempts += 1
                    if attempts < 3:
                        continue
                self._last_seq = seq
                for snap in snapshots:
                    item = self._absorb(snap)
                    if item is not None and self._on_change is not None:
                        self._on_change(item)
            except Exception:
                # 监听线程绝不能死：一次异常只丢这一轮
                logger.exception('剪贴板轮询异常')

    def _absorb(self, snap):
        kind, payload = snap
        try:
            if kind == 'text':
                return self._stack.push_text(payload)
            if kind == 'image':
                png, width, height = payload
                return self._stack.push_image(png, width, height)
        except Exception:
            logger.exception('剪贴板内容入栈失败')
        return None
