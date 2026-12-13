"""剪贴板夹：面板 + 一个热键。

交互口径（已定稿）：全局只留一个热键，其余全靠鼠标。

    Ctrl+Alt+V   不弹面板，从栈顶取一条并直接粘出来 —— V = Paste
    桌宠左键菜单「剪贴板夹」  打开/收起面板

面板里只有鼠标和两个功能键：
    滚轮 / 单击   选中条目
    双击          直接粘贴，面板关闭
    Del           删掉选中那条
    右上角 ✕      只关面板，不粘贴（与 Esc 同义）
    右上角清空     点两下才真清（第二下需在 3 秒内）
    Esc           只关面板，不粘贴

为什么不再给「打开面板」配热键、也不做面板内的方向键导航：
热键一多就得记，还得担心和别的程序撞车（Ctrl+Alt+C 在 Word 里会插 ©）；
面板本身是鼠标驱动的，方向键只是同义的冗余入口，去掉以后规则只剩一条。

栈语义见 clipboard_stack.py：文本、图片、混合一律后进先出，
取用从最新那条开始，条目取过不消失。

隐私：面板只显示预览，内容从不落库、不写日志；关闭面板不清栈，
退出程序时整栈丢弃。
"""

import io
import queue
import threading
import time
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from clipboard_paste import (REASON_MODIFIERS, REASON_OWN, auto_paste,
                             foreground_hwnd, is_own_window)
from clipboard_stack import KIND_IMAGE, ClipboardStack
from clipboard_watch import ClipboardWatcher, write_image, write_text
from logger import logger
from pet_ui.theme import ACC_TODAY, UI_BG, UI_BORDER, UI_MUTED, UI_TEXT, TRANSPARENT

# 唯一的全局热键（撞车就改这一行）
HOTKEY_PASTE = '<ctrl>+<alt>+v'

# 按住不放时 key repeat 会连续触发，只认第一次
HOTKEY_COOLDOWN = 0.35

# 取用即粘贴：选中后直接粘到光标处，不用再补一次 Ctrl+V。
# 改成 False 就退回「只放回剪贴板，你自己按 Ctrl+V」的保守模式。
AUTO_PASTE = True

CLIP_W = 420
CLIP_H = 468
SS = 2                      # 超采样倍数（Pillow 画完再缩，边缘才不毛）
HEADER_H = 54
FOOTER_H = 42
ROW_H = 62
VISIBLE_ROWS = 6
LIST_TOP = HEADER_H
PANEL_RADIUS = 18

SEL_BG = '#16324a'          # 选中行底（深色主题下的淡青）
SEL_EDGE = ACC_TODAY
ROW_BG = '#131b2a'
THUMB_BG = '#1b2537'

# 每行右侧留给垃圾桶的宽度（行内文字要绕开这块）
TRASH_W = 32
# 表头右上角「清空」按钮的占位
CLEAR_W = 58
# 表头最右角的 ✕ 关闭按钮：空面板也得能关，所以它永远在
CLOSE_W = 28
# 「清空」与 ✕ 之间的间隙（点击判定各留 4px 容差，刚好不重叠）
CLEAR_GAP = 8
# 清空要点两下，第二下必须在这个秒数内，防手滑
CLEAR_ARM_SECONDS = 3.0


def _close_box():
    """表头右上角 ✕ 的矩形（逻辑坐标：左/上/右/下）。固定贴最右。"""
    x1 = CLIP_W - 18
    return (x1 - CLOSE_W, 8, x1, 32)


def _clear_box():
    """「清空」按钮矩形：紧挨 ✕ 的左边。空面板上不画，但坐标恒定。"""
    x1 = _close_box()[0] - CLEAR_GAP
    return (x1 - CLEAR_W, 8, x1, 32)


def _fit(draw, font, text, max_width):
    """把文字裁到宽度内，超出补省略号。

    多行内容先压成单行：直接把换行替换成空格会留下「self):····items」
    这种连续空白，看着像乱码，所以用 split 把空白整体归一化。
    """
    text = ' '.join((text or '').split())
    if not text:
        return ''
    if draw.textlength(text, font=font) <= max_width:
        return text
    out = ''
    for ch in text[:80]:
        if draw.textlength(out + ch, font=font) > max_width:
            break
        out += ch
    return out + '…' if out else ''


def _rel_time(ts):
    """相对时间。栈里存的是单调时钟，不能格式化成钟点。"""
    delta = max(0.0, time.monotonic() - ts)
    if delta < 60:
        return '刚刚'
    if delta < 3600:
        return f'{int(delta // 60)} 分钟前'
    if delta < 86400:
        return f'{int(delta // 3600)} 小时前'
    return f'{int(delta // 86400)} 天前'


def _human_size(num):
    if num < 1024:
        return f'{num} B'
    if num < 1024 * 1024:
        return f'{num / 1024:.0f} KB'
    return f'{num / 1024 / 1024:.1f} MB'


class ClipboardMixin:
    """提供剪贴板夹面板、热键与监听生命周期。"""

    # ======================================================
    # 生命周期（main.py 调用）
    # ======================================================
    def start_clipboard(self):
        """创建栈 + 启动监听 + 注册热键。失败只记日志，不影响桌宠。"""
        if getattr(self, '_clip_stack', None) is not None:
            return
        self._clip_stack = ClipboardStack()
        self._clip_sel = 0
        self._clip_offset = 0
        self._clip_thumbs = {}
        self._clip_last_hotkey = 0.0
        self._clip_prev_hwnd = 0      # 最近一个「外来」前台窗口，粘贴前要还回去
        self._clip_paste_q = None     # 自动粘贴的串行队列（懒创建）
        self._clip_clear_until = 0.0  # 「清空」的二次确认窗口截止时刻
        self._clip_fore_stop = False
        try:
            threading.Thread(target=self._clip_fore_loop, daemon=True,
                             name='clip-fore').start()
        except Exception:
            logger.exception('焦点记录线程启动失败（不影响主流程）')
        try:
            self._clip_watcher = ClipboardWatcher(
                self._clip_stack, on_change=self._clip_on_change)
            self._clip_watcher.start()
            logger.info('剪贴板监听已启动')
        except Exception:
            self._clip_watcher = None
            logger.exception('剪贴板监听启动失败（不影响主流程）')
        try:
            from pynput import keyboard
            listener = keyboard.GlobalHotKeys({
                HOTKEY_PASTE: self._clip_hotkey_paste,
            })
            listener.start()
            self._clip_hotkey = listener
            logger.info('剪贴板热键已注册：%s', HOTKEY_PASTE)
        except Exception:
            self._clip_hotkey = None
            logger.exception('剪贴板热键注册失败（不影响主流程）')

    def stop_clipboard(self):
        """退出前停监听、停热键、清栈（内容不落库，清了就没了）。"""
        self._clip_fore_stop = True
        watcher = getattr(self, '_clip_watcher', None)
        self._clip_watcher = None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:
                pass
        listener = getattr(self, '_clip_hotkey', None)
        self._clip_hotkey = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        stack = getattr(self, '_clip_stack', None)
        if stack is not None:
            stack.clear()

    # ======================================================
    # 焦点记录
    # ======================================================
    def _clip_fore_loop(self):
        """持续记下「最近一个不属于桌宠的前台窗口」。

        面板是从桌宠菜单打开的，打开那一刻前台就是桌宠自己。如果只在那一刻
        记一次，双击粘贴时就没有可还回去的窗口——粘到桌宠身上或者哪儿都没粘。
        所以后台一直记：只记录外来的窗口，自己的窗口（桌宠、面板、菜单）跳过。
        """
        while not getattr(self, '_clip_fore_stop', False):
            try:
                hwnd = foreground_hwnd()
                if hwnd and not is_own_window(hwnd):
                    self._clip_prev_hwnd = hwnd
            except Exception:
                pass
            time.sleep(0.4)

    def _clip_remember_foreground(self):
        """立刻刷新一次（开面板前调用），返回是否记到了外来窗口。"""
        try:
            hwnd = foreground_hwnd()
            if hwnd and not is_own_window(hwnd):
                self._clip_prev_hwnd = hwnd
                return True
        except Exception:
            pass
        return False

    # ======================================================
    # 热键
    # ======================================================
    def _clip_throttled(self):
        now = time.monotonic()
        if now - getattr(self, '_clip_last_hotkey', 0.0) < HOTKEY_COOLDOWN:
            return True
        self._clip_last_hotkey = now
        return False

    def _clip_hotkey_paste(self):
        """按栈顺序取一条并直接粘贴，不弹面板。"""
        if self._clip_throttled():
            return
        try:
            self.root.after(0, self._clip_use_next)
        except Exception:
            pass

    # ======================================================
    # 监听回调（watcher 线程）
    # ======================================================
    def _clip_on_change(self, item):
        try:
            self.root.after(0, self._clip_after_change)
        except Exception:
            pass

    def _clip_after_change(self):
        """新内容入栈后：面板开着就重绘，关着就不打扰。"""
        win = getattr(self, '_clip_win', None)
        if win is None:
            return
        try:
            if win.winfo_exists():
                self._clip_paint()
        except Exception:
            pass

    # ======================================================
    # 取用
    # ======================================================
    def _clip_put_back(self, item):
        """把一条内容写回系统剪贴板，并让监听忽略这次自我写入。"""
        if item is None:
            return False
        try:
            if item.kind == KIND_IMAGE:
                ok = write_image(item.png)
            else:
                ok = write_text(item.text)
        except Exception:
            logger.exception('写回剪贴板失败')
            return False
        watcher = getattr(self, '_clip_watcher', None)
        if watcher is not None:
            try:
                watcher.mark_self_write()
            except Exception:
                pass
        return ok

    def _clip_use(self, index=None):
        """面板里取用：写回剪贴板 → 关面板 → 还焦点 → 直接粘贴。"""
        stack = getattr(self, '_clip_stack', None)
        if stack is None:
            return
        if index is None:
            index = getattr(self, '_clip_sel', 0)
        item = stack.get(index)
        if item is None:
            return
        if not self._clip_put_back(item):
            self._toast('写回剪贴板失败，稍后再试')
            return
        where = self._clip_batch_label(index)
        what = '图片' if item.is_image else f'{item.chars} 字'
        # 面板自己占着前台，先记下要还回去的窗口，再关掉它
        prev = getattr(self, '_clip_prev_hwnd', 0)
        self._close_clipboard()
        self._clip_deliver(prev, f'{where}已选中（{what}）')

    def _clip_use_next(self):
        """热键：从栈顶取一条（最新的），直接粘出来。"""
        stack = getattr(self, '_clip_stack', None)
        if stack is None or len(stack) == 0:
            self._toast('剪贴板夹还是空的')
            return
        # 游标为空 = 新一轮开始：锁定本轮总数，免得中途新复制的条目改掉进度
        if stack.cursor_left == 0:
            self._clip_round_total = len(stack)
            self._clip_round_done = 0
        item = stack.next_for_paste()
        if item is None:
            # 一轮走到底：不复位就会让下一次按下悄悄回到第一条
            stack.reset_cursor()
            self._toast('这一轮已经取完了\n再按一次从最新那条重新开始')
            return
        if not self._clip_put_back(item):
            self._toast('写回剪贴板失败，稍后再试')
            return
        self._clip_round_done = getattr(self, '_clip_round_done', 0) + 1
        total = getattr(self, '_clip_round_total', 0) or len(stack)
        # 面板开着时它也占着前台，先关掉，稍后把焦点还给之前的窗口
        prev = 0
        win = getattr(self, '_clip_win', None)
        if win is not None:
            prev = getattr(self, '_clip_prev_hwnd', 0)
            self._close_clipboard()
        self._clip_deliver(prev, f'第 {self._clip_round_done}/{total} 条')

    # ======================================================
    # 自动粘贴
    # ======================================================
    def _clip_deliver(self, hwnd, label):
        """把刚放回剪贴板的那一条直接粘出来；不行就退回手动提示。"""
        if not AUTO_PASTE:
            self._toast(f'{label}\n按 Ctrl+V 粘贴')
            return
        self._clip_enqueue_paste(hwnd, label)

    def _clip_enqueue_paste(self, hwnd, label):
        """排进后台队列：等修饰键松开、还焦点、发按键都不能卡住界面。"""
        q = getattr(self, '_clip_paste_q', None)
        if q is None:
            q = queue.Queue()
            self._clip_paste_q = q
            threading.Thread(target=self._clip_paste_loop, args=(q,),
                             daemon=True, name='clip-paste').start()
        q.put((hwnd or 0, label))

    def _clip_paste_loop(self, q):
        """单线程串行发送：连按热键时顺序不会乱，也不会几条互相抢按键。"""
        while True:
            hwnd, label = q.get()
            try:
                ok, reason = auto_paste(hwnd=hwnd or None,
                                        mute=self._clip_mute_tracker)
            except Exception:
                logger.exception('自动粘贴异常')
                ok, reason = False, 'error'
            if not ok:
                self._clip_paste_fallback(label, reason)

    def _clip_mute_tracker(self, seconds=0.35):
        """发送前打开键盘统计的静默窗口，别把模拟按键算进自己的统计。"""
        mute = getattr(getattr(self, 'manager', None), 'mute', None)
        if callable(mute):
            mute(seconds)

    def _clip_paste_fallback(self, label, reason):
        """粘不进去时把话说清楚，别让功能「看起来成功了」。"""
        why = {
            REASON_MODIFIERS: 'Ctrl/Alt 好像还按着',
            REASON_OWN: '前台是桌宠自己',
        }.get(reason, '没能拿到键盘焦点')
        self._clip_toast_async(f'{label}已放回剪贴板\n{why}，按 Ctrl+V 手动粘贴')

    def _clip_toast_async(self, msg):
        """在 worker 线程里弹提示：甩回主线程，别直接碰 tk。"""
        try:
            self.root.after(0, lambda: self._toast(msg))
        except Exception:
            pass

    def _clip_batch_label(self, index):
        stack = getattr(self, '_clip_stack', None)
        if stack is None:
            return ''
        pos, total = stack.batch_position(index)
        if total <= 1:
            return ''
        return f'第 {pos}/{total} 条'

    def _clip_delete(self, index=None):
        """删掉一条（Del 键删选中行，点垃圾桶删指定行）。"""
        stack = getattr(self, '_clip_stack', None)
        if stack is None:
            return
        if index is None:
            index = getattr(self, '_clip_sel', 0)
        if stack.remove(index):
            self._clip_sel = max(0, min(index, len(stack) - 1))
            self._clip_thumbs.clear()
            self._clip_paint()

    def _clip_clear_armed(self):
        """「清空」是否处在「再点一下就真清」的状态。"""
        return time.monotonic() < getattr(self, '_clip_clear_until', 0.0)

    def _clip_clear_all(self):
        """一键清空：要点两下才真清，避免一笔勾掉整夹。"""
        stack = getattr(self, '_clip_stack', None)
        if stack is None or len(stack) == 0:
            return
        if self._clip_clear_armed():
            stack.clear()
            self._clip_thumbs.clear()
            self._clip_sel = 0
            self._clip_offset = 0
            self._clip_clear_until = 0.0
            self._clip_paint()
            self._toast('剪贴板夹已清空')
            return
        # 第一下：按钮变成「确认清空」，3 秒内不点就自动失效
        self._clip_clear_until = time.monotonic() + CLEAR_ARM_SECONDS
        self._clip_paint()
        try:
            self.root.after(int(CLEAR_ARM_SECONDS * 1000) + 100, self._clip_paint)
        except Exception:
            pass

    # ======================================================
    # 面板
    # ======================================================
    def _toggle_clipboard(self):
        """桌宠菜单入口：没开就开，开着就收起来。"""
        win = getattr(self, '_clip_win', None)
        if win is not None:
            try:
                if win.winfo_exists():
                    self._close_clipboard()
                    return
            except Exception:
                pass
        self._clip_remember_foreground()
        self._show_clipboard()

    def _show_clipboard(self):
        win = getattr(self, '_clip_win', None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
                    return
            except Exception:
                pass
        top = tk.Toplevel(self.root)
        self._clip_win = top
        self._clip_sel = 0
        self._clip_offset = 0
        self._clip_clear_until = 0.0
        top.withdraw()
        top.overrideredirect(True)
        top.attributes('-topmost', True)
        top.config(bg=TRANSPARENT)
        top.wm_attributes('-transparentcolor', TRANSPARENT)
        top.geometry(f'{CLIP_W}x{CLIP_H}+0+0')

        canvas = tk.Canvas(top, width=CLIP_W, height=CLIP_H,
                           bg=TRANSPARENT, highlightthickness=0, bd=0,
                           takefocus=1)
        canvas.place(x=0, y=0, width=CLIP_W, height=CLIP_H)
        self._clip_canvas = canvas
        self._clip_photo = None

        # 面板内只认鼠标 + 两个功能键：方向键/回车没有额外能力，
        # 只会多一套要记的规则，所以不绑。
        canvas.bind('<Button-1>', self._clip_click)
        canvas.bind('<Double-Button-1>', self._clip_double)
        canvas.bind('<MouseWheel>', self._clip_wheel)
        canvas.bind('<Delete>', lambda e: self._clip_delete())
        canvas.bind('<Escape>', lambda e: self._close_clipboard())

        self._clip_paint()
        self._place_clipboard_win()
        top.deiconify()
        canvas.focus_set()

    def _close_clipboard(self):
        top = getattr(self, '_clip_win', None)
        self._clip_win = None
        self._clip_canvas = None
        self._clip_photo = None
        if top is not None:
            try:
                top.destroy()
            except Exception:
                logger.exception('剪贴板面板关闭失败')

    def _place_clipboard_win(self):
        top = getattr(self, '_clip_win', None)
        if top is None:
            return
        try:
            if not top.winfo_exists():
                return
            px = self.root.winfo_x() + self._frame_w + 10
            py = self.root.winfo_y() + self._frame_h // 2 - CLIP_H // 2
            sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
            if px + CLIP_W + 8 > sw:
                px = self.root.winfo_x() - CLIP_W - 10
            px = max(8, min(px, sw - CLIP_W - 8))
            py = max(8, min(py, sh - CLIP_H - 8))
            top.geometry(f'+{int(px)}+{int(py)}')
        except Exception:
            logger.exception('剪贴板面板定位失败')

    def _clip_click(self, e):
        # 右上角 ✕ = 关闭面板（只关不粘，与 Esc 同一语义）
        if self._clip_hit_close(e.x, e.y):
            self._close_clipboard()
            return
        # 右上角「清空」
        if self._clip_hit_clear(e.x, e.y):
            self._clip_clear_all()
            return
        # 行尾垃圾桶
        index = self._clip_hit_trash(e.x, e.y)
        if index is not None:
            self._clip_delete(index)
            return
        hit = self._clip_hit(e.y)
        if hit is None:
            return
        self._clip_sel = hit
        self._clip_paint()

    def _clip_double(self, e):
        # 垃圾桶/清空/✕ 上的双击不算「取用」，否则点按钮会顺手把内容粘出去
        if self._clip_hit_close(e.x, e.y):
            return
        if self._clip_hit_clear(e.x, e.y):
            return
        if self._clip_hit_trash(e.x, e.y) is not None:
            return
        hit = self._clip_hit(e.y)
        if hit is not None:
            self._clip_sel = hit
            self._clip_use(hit)

    def _clip_hit_close(self, x, y):
        """是否点在表头右上角的 ✕ 上。"""
        x0, _y0, x1, _y1 = _close_box()
        return x0 - 4 <= x <= x1 + 4 and y <= HEADER_H

    def _clip_hit_clear(self, x, y):
        """是否点在表头「清空」按钮上。

        ✕ 比它更靠右，点击时先判 ✕；两者的 x 区间按 CLEAR_GAP 留够，
        各留 4px 容差后刚好相接、不重叠。
        """
        x0, _y0, x1, _y1 = _clear_box()
        return x0 - 4 <= x <= x1 + 4 and y <= HEADER_H

    def _clip_hit_trash(self, x, y):
        """是否点在某一行的垃圾桶上，是则返回该行下标。"""
        if y < LIST_TOP or y >= LIST_TOP + VISIBLE_ROWS * ROW_H:
            return None
        if x < CLIP_W - TRASH_W - 12:
            return None
        row = (y - LIST_TOP) // ROW_H
        index = getattr(self, '_clip_offset', 0) + row
        stack = getattr(self, '_clip_stack', None)
        if stack is None or index >= len(stack):
            return None
        return index

    def _clip_hit(self, y):
        if y < LIST_TOP or y >= LIST_TOP + VISIBLE_ROWS * ROW_H:
            return None
        row = (y - LIST_TOP) // ROW_H
        index = getattr(self, '_clip_offset', 0) + row
        stack = getattr(self, '_clip_stack', None)
        if stack is None or index >= len(stack):
            return None
        return index

    def _clip_wheel(self, e):
        self._clip_step(-1 if e.delta > 0 else 1)
        return 'break'

    def _clip_step(self, delta):
        stack = getattr(self, '_clip_stack', None)
        if stack is None or len(stack) == 0:
            return 'break'
        sel = getattr(self, '_clip_sel', 0) + delta
        self._clip_sel = max(0, min(sel, len(stack) - 1))
        self._clip_paint()
        return 'break'

    # ======================================================
    # 绘制
    # ======================================================
    def _clip_font(self, size, bold=False):
        key = (size, bold)
        cache = getattr(self, '_clip_fonts', None)
        if cache is None:
            cache = self._clip_fonts = {}
        if key not in cache:
            from pet_ui.orbit_menu import _load_font
            cache[key] = _load_font(size * SS, bold)
        return cache[key]

    def _clip_thumb(self, item):
        """图片缩略图（缓存在内存里，避免每帧解码整张 PNG）。"""
        key = id(item)
        cache = getattr(self, '_clip_thumbs', None)
        if cache is None:
            cache = self._clip_thumbs = {}
        if key in cache:
            return cache[key]
        try:
            with Image.open(io.BytesIO(item.png)) as raw:
                thumb = raw.convert('RGB')
                thumb.thumbnail((40 * SS, 40 * SS), Image.Resampling.LANCZOS)
        except Exception:
            thumb = None
        cache[key] = thumb
        return thumb

    def _clip_render(self):
        stack = getattr(self, '_clip_stack', None)
        items = stack.items() if stack is not None else []
        total = len(items)
        w, h = CLIP_W * SS, CLIP_H * SS
        img = Image.new('RGBA', (w, h), UI_BG)
        draw = ImageDraw.Draw(img)

        # ---- 头部 ----
        draw.text((18 * SS, 20 * SS), '剪贴板夹',
                  font=self._clip_font(16, True), fill=UI_TEXT, anchor='lm')
        stats = f'{total} 条'
        if stack is not None and total:
            stats += f' · {_human_size(stack.total_bytes)}'
        # ---- 右上角 ✕（永远在：空面板也得能关）----
        cb = _close_box()
        draw.rounded_rectangle([cb[0] * SS, cb[1] * SS, cb[2] * SS, cb[3] * SS],
                               radius=7 * SS, fill=ROW_BG, outline=UI_BORDER,
                               width=max(1, SS // 2))
        # 叉用两条线画，不依赖字体里有没有 ✕ 这个字形
        cx = (cb[0] + cb[2]) / 2 * SS
        cy = (cb[1] + cb[3]) / 2 * SS
        arm = 4.5 * SS
        stroke = max(1, SS)
        draw.line([cx - arm, cy - arm, cx + arm, cy + arm],
                  fill=UI_MUTED, width=stroke)
        draw.line([cx - arm, cy + arm, cx + arm, cy - arm],
                  fill=UI_MUTED, width=stroke)
        right = cb[0] * SS - 10 * SS

        # 有内容才给「清空」，空面板上放个按钮只会误点
        if total:
            armed = self._clip_clear_armed()
            kb = _clear_box()
            draw.rounded_rectangle(
                [kb[0] * SS, kb[1] * SS, kb[2] * SS, kb[3] * SS],
                radius=7 * SS,
                fill='#3a1d22' if armed else ROW_BG,
                outline='#8c3a44' if armed else UI_BORDER,
                width=max(1, SS // 2))
            draw.text(((kb[0] + kb[2]) / 2 * SS, (kb[1] + kb[3]) / 2 * SS),
                      '确认清空' if armed else '清空',
                      font=self._clip_font(10, armed),
                      fill='#e2777f' if armed else UI_MUTED, anchor='mm')
            right = kb[0] * SS - 12 * SS
        draw.text((right, 20 * SS), stats,
                  font=self._clip_font(11), fill=UI_MUTED, anchor='rm')
        draw.line([18 * SS, (HEADER_H - 1) * SS, w - 18 * SS, (HEADER_H - 1) * SS],
                  fill=UI_BORDER, width=1)

        # ---- 空态 ----
        if not total:
            draw.text((w // 2, h // 2 - 20 * SS), '还空着',
                      font=self._clip_font(14, True), fill=UI_MUTED, anchor='mm')
            draw.text((w // 2, h // 2 + 8 * SS), '按 Ctrl+C 复制点什么试试',
                      font=self._clip_font(11), fill=UI_MUTED, anchor='mm')
            return self._clip_finish(img)

        # ---- 滚动窗口 ----
        sel = getattr(self, '_clip_sel', 0)
        sel = max(0, min(sel, total - 1))
        self._clip_sel = sel
        offset = getattr(self, '_clip_offset', 0)
        if sel < offset:
            offset = sel
        if sel >= offset + VISIBLE_ROWS:
            offset = sel - VISIBLE_ROWS + 1
        offset = max(0, min(offset, max(0, total - VISIBLE_ROWS)))
        self._clip_offset = offset

        for row in range(VISIBLE_ROWS):
            index = offset + row
            if index >= total:
                break
            self._clip_draw_row(img, draw, items[index], row,
                                index == sel, index)

        self._clip_draw_footer(draw, total)
        return self._clip_finish(img)

    def _clip_draw_row(self, img, draw, item, row, active, index):
        x0 = 12 * SS
        y0 = (LIST_TOP + row * ROW_H) * SS
        x1 = (CLIP_W - 12) * SS
        y1 = y0 + (ROW_H - 8) * SS
        center = (y0 + y1) / 2

        if active:
            draw.rounded_rectangle([x0, y0, x1, y1], radius=10 * SS,
                                   fill=SEL_BG)
            draw.rounded_rectangle([x0, y0, x0 + 3 * SS, y1], radius=2 * SS,
                                   fill=SEL_EDGE)
        else:
            draw.rounded_rectangle([x0, y0, x1, y1], radius=10 * SS,
                                   fill=ROW_BG)

        # ---- 左侧：图片缩略图 / 类型徽标 ----
        box = 40 * SS
        bx = (22 * SS)
        by = center - box / 2
        if item.is_image:
            thumb = self._clip_thumb(item)
            draw.rounded_rectangle([bx, by, bx + box, by + box],
                                   radius=6 * SS, fill=THUMB_BG)
            if thumb is not None:
                img_x = bx + (box - thumb.width) // 2
                img_y = by + (box - thumb.height) // 2
                img.paste(thumb, (int(img_x), int(img_y)))
        else:
            draw.rounded_rectangle([bx, by, bx + box, by + box],
                                   radius=6 * SS, fill=THUMB_BG)
            draw.text((bx + box / 2, by + box / 2), '文',
                      font=self._clip_font(13, True),
                      fill=SEL_EDGE if active else UI_MUTED, anchor='mm')

        # ---- 右侧：预览 + 元信息（给行尾垃圾桶留出位置）----
        tx = 74 * SS
        max_w = (x1 - TRASH_W * SS) - tx - 8 * SS
        if item.is_image:
            head = f'图片 {item.width}×{item.height}'
        else:
            head = _fit(draw, self._clip_font(13), item.text.strip(), max_w)
        draw.text((tx, center - 10 * SS), head,
                  font=self._clip_font(13, active),
                  fill=UI_TEXT if active else UI_MUTED, anchor='lm')

        meta = [_rel_time(item.ts)]
        if item.is_image:
            meta.append(_human_size(item.size_bytes))
        else:
            meta.append(f'{item.chars} 字')
        label = self._clip_batch_label(index)
        if label:
            meta.append(label)
        draw.text((tx, center + 10 * SS), ' · '.join(meta),
                  font=self._clip_font(10), fill=UI_MUTED, anchor='lm')

        # ---- 行尾：垃圾桶（点它只删这一条）----
        self._clip_draw_trash(draw, x1 - TRASH_W * SS / 2, center, 12 * SS,
                              SEL_EDGE if active else UI_MUTED)

    def _clip_draw_trash(self, draw, cx, cy, size, color):
        """画一个小垃圾桶：盖 + 提手 + 桶身 + 两道竖纹。

        不用 emoji 或图片：emoji 在 tkinter 里字体不一定有，
        图片又要多一份资源，用几条线画出来最稳。
        """
        stroke = max(1, int(size * 0.10))
        w = size * 0.66
        lid_y = cy - size * 0.20
        draw.line([cx - w * 0.60, lid_y, cx + w * 0.60, lid_y],
                  fill=color, width=stroke)
        draw.line([cx - w * 0.24, lid_y - size * 0.16,
                   cx + w * 0.24, lid_y - size * 0.16],
                  fill=color, width=stroke)
        top = lid_y + size * 0.08
        bottom = cy + size * 0.42
        draw.line([cx - w * 0.52, top, cx - w * 0.40, bottom],
                  fill=color, width=stroke)
        draw.line([cx + w * 0.52, top, cx + w * 0.40, bottom],
                  fill=color, width=stroke)
        draw.line([cx - w * 0.40, bottom, cx + w * 0.40, bottom],
                  fill=color, width=stroke)
        for dx in (-w * 0.15, w * 0.15):
            draw.line([cx + dx, top + size * 0.11,
                       cx + dx * 0.84, bottom - size * 0.10],
                      fill=color, width=max(1, stroke - 1))

    def _clip_draw_footer(self, draw, total):
        y = (LIST_TOP + VISIBLE_ROWS * ROW_H + 18) * SS
        # 注意用 ASCII 之外的 '×'（U+00D7），不要用 '✕'（U+2715）：
        # 中文字体里有前者、没有后者，后者会渲染成一个空方块。
        hint = '双击粘贴   Del 删除   右上角清空   Esc/× 关闭'
        draw.text((CLIP_W * SS // 2, y - 10 * SS), hint,
                  font=self._clip_font(10), fill=UI_MUTED, anchor='mm')
        if total > VISIBLE_ROWS:
            pos = f'{getattr(self, "_clip_sel", 0) + 1}/{total}'
            draw.text((CLIP_W * SS - 18 * SS, y - 10 * SS), pos,
                      font=self._clip_font(10), fill=UI_MUTED, anchor='rm')

    def _clip_finish(self, img):
        img = img.resize((CLIP_W, CLIP_H), Image.Resampling.LANCZOS)
        mask = Image.new('L', (CLIP_W, CLIP_H), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, CLIP_W - 1, CLIP_H - 1], radius=PANEL_RADIUS, fill=255)
        img.putalpha(mask)
        return img

    def _clip_paint(self):
        canvas = getattr(self, '_clip_canvas', None)
        if canvas is None:
            return
        try:
            image = ImageTk.PhotoImage(self._clip_render())
            canvas.delete('all')
            canvas.create_image(0, 0, image=image, anchor='nw')
            self._clip_photo = image
        except Exception:
            logger.exception('剪贴板面板渲染失败')
