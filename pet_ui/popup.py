"""气泡系统：鎏金国潮提示卡片（玄黑底 + 双层描金外框）+ 关机提醒气泡。

2026-12-13 改版：
- 删除「今日战报」统计气泡（含 MVP 盲盒徽章与冠军登场动画）。统计信息
  改由左键菜单里的「历史所有」查看，左键不再一次弹出两块界面。
- 本模块此后只承担**瞬态提示**：`_toast()` 用的鎏金提示卡片，以及
  退出前的关机提醒气泡。因此卡片不再有标题区与徽章区，只剩正文。

作为 Mixin 混入 PetApp，self 语义保持不变。
"""
import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageTk

from logger import logger
from pet_ui.theme import (
    BUBBLE_BG,
    BUBBLE_BORDER,
    BUBBLE_INNER,
    BUBBLE_TEXT,
    TIP_BG,
    TIP_BTN,
    TIP_BTN_HOVER,
    TIP_BTN_TEXT,
    TIP_GRAD_FROM,
    TIP_GRAD_TO,
    TIP_RADIUS,
    TIP_TEXT,
    TRANSPARENT,
)

# 关机提醒气泡文案与按钮
SHUTDOWN_TIP = '宝宝记得电脑关机哦~'
SHUTDOWN_BTN = '知道啦'


def _hex_to_rgb(color):
    """'#rrggbb' → (r, g, b) 整数三元组。"""
    c = color.lstrip('#')
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


class PopupMixin:
    """提供 _wrap_text / _render_card / _render_tip_card / _popup /
    _close_popup / _shutdown_prompt / _toast。
    """

    def _wrap_text(self, text, font, wrap):
        """把文本按宽度 wrap 成多行，用于估算气泡尺寸。"""
        result = []
        for para in text.split('\n'):
            words = para.split(' ')
            cur = ''
            for w in words:
                trial = (cur + ' ' + w).strip() if cur else w
                if font.measure(trial) <= wrap:
                    cur = trial
                else:
                    if cur:
                        result.append(cur)
                    cur = w
            if cur:
                result.append(cur)
        return result

    def _render_card(self, w, h, radius=10):
        """绘制玄黑圆角卡片 + 双层描金外框（鎏金国潮）。

        - 外框：主金线（BUBBLE_BORDER）
        - 内框：暗金细线（BUBBLE_INNER）内缩 3px，形成"双线画框"质感
        """
        img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [0, 0, w - 1, h - 1], radius=radius,
            fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=2,
        )
        d.rounded_rectangle(
            [3, 3, w - 4, h - 4], radius=max(0, radius - 2),
            outline=BUBBLE_INNER, width=1,
        )
        return img

    def _close_popup(self):
        """关闭当前气泡并清理状态（取消延迟回调）。

        注意：Python 3.13+ 的 tkinter 在 after_cancel 时会 deletecommand，
        而气泡的延迟回调又经 canvas 注册；随后递归 destroy 会对已删除的
        命令再次 deletecommand，抛出 TclError 令销毁半途中断——画布已毁、
        窗口本体仍映射在屏幕上，留下一个空框（且 _active_popup 已被
        置 None，后续点击永远无法真正关掉它）。因此 destroy 抛 TclError
        时兜底：在 Tcl 层直接销毁窗口本体，确保它从屏幕上消失。
        """
        b = self._active_popup
        self._active_popup = None
        self._active_popup_canvas = None
        if b is None:
            return
        for aid in list(self._popup_after_ids):
            try:
                b.after_cancel(aid)
            except Exception:
                pass
        self._popup_after_ids = []
        try:
            b.destroy()
        except tk.TclError:
            # destroy 半途中断的兜底：先藏起窗口，再于 Tcl 层销毁整个子树
            try:
                b.withdraw()
            except Exception:
                pass
            try:
                b.tk.call('destroy', b._w)
            except Exception:
                pass

    def _popup(self, body, wrap=240, duration=3000):
        """弹出一张自动适配内容的鎏金提示卡片（瞬态，到点淡出）。

        结构只剩正文：标题区、冠军徽章区、描金分隔线随统计气泡一起
        删除（见模块 docstring）。点击卡片本身即可关闭。
        """
        if self._active_popup is not None and self._active_popup.winfo_exists():
            self._close_popup()

        font = tkfont.Font(family='Microsoft YaHei UI', size=11)
        lines = self._wrap_text(body, font, wrap)
        line_h = font.metrics('linespace')
        pad_x, pad_y = 18, 16

        max_w = max((font.measure(l) for l in lines), default=wrap)
        w = max(max_w + pad_x * 2, 200)
        h = max(pad_y * 2 + len(lines) * line_h, 60)
        wrap_final = w - pad_x * 2

        x = self.root.winfo_x() + self._frame_w // 2 - w // 2
        y = self.root.winfo_y() - h - 8
        if y < 0:
            y = self.root.winfo_y() + self._frame_h + 8

        bubble = tk.Toplevel(self.root)
        # 先藏后显：先 withdraw，设好底色/无边框/位置，最后才 deiconify。
        # 否则 overrideredirect 会让窗口在底色还没设好时就先映射，
        # 闪出一下默认浅色底。
        bubble.withdraw()
        bubble.overrideredirect(True)
        bubble.attributes('-topmost', True)
        bubble.attributes('-alpha', 1.0)
        bubble.config(bg=BUBBLE_BG)
        bubble.geometry(f'{w}x{h}+{x}+{y}')

        card = self._render_card(w, h)
        card_tk = ImageTk.PhotoImage(card)

        canvas = tk.Canvas(bubble, width=w, height=h, bg=BUBBLE_BG,
                           highlightthickness=0, bd=0)
        canvas.pack(fill='both', expand=True)
        canvas.create_image(0, 0, image=card_tk, anchor='nw')

        # 正文（卡片现在只剩这一块内容）
        canvas.create_text(
            pad_x, pad_y, text=body, fill=BUBBLE_TEXT,
            font=('Microsoft YaHei UI', 11), justify='center',
            width=wrap_final, anchor='nw',
        )
        canvas._card_img = card_tk
        canvas.bind('<Button-1>', lambda e: self._close_popup())

        self._active_popup = bubble
        self._active_popup_canvas = canvas
        self._popup_offset = (x - self.root.winfo_x(),
                              y - self.root.winfo_y())
        self._popup_after_ids = []

        def _fade_out():
            try:
                for i in range(5, 0, -1):
                    aid = bubble.after(
                        int((5 - i) * 20),
                        lambda v=i / 5: bubble.attributes('-alpha', v))
                    self._popup_after_ids.append(aid)
                aid = bubble.after(110, self._close_popup)
                self._popup_after_ids.append(aid)
            except Exception:
                pass

        self._popup_after_ids.append(bubble.after(duration, _fade_out))

        # 卡片内容全部画好，再一次性显示（避免闪现浅色空窗）
        bubble.deiconify()

    def _render_tip_card(self, w, h, radius=TIP_RADIUS):
        """关机提醒专用：粉→浅紫对角渐变圆角卡片（柔和精致）。

        用 PIL 画一条左上到右下的线性渐变，再用圆角遮罩把四角抠掉，
        避免依赖 Tk 不支持渐变。渐变失败时回退为纯色底，不影响使用。
        """
        img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        try:
            grad = Image.new('RGB', (w, h))
            px = grad.load()
            f = _hex_to_rgb(TIP_GRAD_FROM)
            t = _hex_to_rgb(TIP_GRAD_TO)
            denom = max(1, (w - 1) + (h - 1))
            for yy in range(h):
                for xx in range(w):
                    r = (xx + yy) / denom
                    px[xx, yy] = (
                        int(f[0] + (t[0] - f[0]) * r),
                        int(f[1] + (t[1] - f[1]) * r),
                        int(f[2] + (t[2] - f[2]) * r),
                    )
            mask = Image.new('L', (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, w - 1, h - 1], radius=radius, fill=255,
            )
            img.paste(grad, (0, 0), mask)
        except Exception:
            logger.exception('渐变卡片绘制失败，回退纯色底')
            ImageDraw.Draw(img).rounded_rectangle(
                [0, 0, w - 1, h - 1], radius=radius, fill=TIP_BG,
            )
        return img

    def _shutdown_prompt(self):
        """右键「退出」时的关机提醒气泡：不自动关闭，点「知道啦」才退出。

        与普通气泡不同：
        - 不注册到 self._active_popup，因此点击桌宠不会把它误关掉，
          必须由用户点按钮确认；
        - 不设 duration，永不自动消失，避免提醒一闪而过；
        - 记录到 self._shutdown_win，便于状态判断与防重复弹出。
        """
        # 已有一个在显示就不重复弹
        if self._shutdown_win is not None and self._shutdown_win.winfo_exists():
            return

        font = tkfont.Font(family='Microsoft YaHei UI', size=11)
        btn_font = tkfont.Font(family='Microsoft YaHei UI', size=11,
                               weight='bold')
        line_h = font.metrics('linespace')
        pad_x, pad_y = 22, 18
        gap = 14
        btn_w = btn_font.measure(SHUTDOWN_BTN) + 40
        btn_h = 30

        w = max(font.measure(SHUTDOWN_TIP) + pad_x * 2,
                btn_w + pad_x * 2, 210)
        h = pad_y + line_h + gap + btn_h + pad_y

        x = self.root.winfo_x() + self._frame_w // 2 - w // 2
        y = self.root.winfo_y() - h - 8
        if y < 0:
            y = self.root.winfo_y() + self._frame_h + 8

        bubble = tk.Toplevel(self.root)
        bubble.withdraw()
        bubble.overrideredirect(True)
        bubble.attributes('-topmost', True)
        # 用抠底色实现圆角镂空：圆角外透出桌面而非粉底
        bubble.config(bg=TRANSPARENT)
        bubble.wm_attributes('-transparentcolor', TRANSPARENT)
        bubble.geometry(f'{w}x{h}+{x}+{y}')

        card = self._render_tip_card(w, h)
        card_tk = ImageTk.PhotoImage(card)
        canvas = tk.Canvas(bubble, width=w, height=h, bg=TRANSPARENT,
                           highlightthickness=0, bd=0)
        canvas.pack(fill='both', expand=True)
        canvas.create_image(0, 0, image=card_tk, anchor='nw')
        canvas._card_img = card_tk

        # 正文
        canvas.create_text(
            w // 2, pad_y + line_h // 2, text=SHUTDOWN_TIP,
            fill=TIP_TEXT, font=('Microsoft YaHei UI', 11), anchor='c',
        )

        # 「知道啦」按钮（白底深粉字）
        by1 = pad_y + line_h + gap
        by2 = by1 + btn_h
        bx1 = w // 2 - btn_w // 2
        bx2 = w // 2 + btn_w // 2
        btn_box = canvas.create_rectangle(
            bx1, by1, bx2, by2, fill=TIP_BTN,
            outline=TIP_BTN, width=1,
        )
        btn_txt = canvas.create_text(
            w // 2, (by1 + by2) // 2, text=SHUTDOWN_BTN,
            fill=TIP_BTN_TEXT, font=('Microsoft YaHei UI', 11, 'bold'),
        )

        def _confirm(_e=None):
            # 关键：不能在本回调里直接 destroy 自己所属的 canvas 窗口，
            # 否则 Tk 会中止绑定脚本，后面的 root.destroy() 根本执行不到
            # （气泡消失了、程序却还活着，变成幽灵进程）。
            # 用 after(0) 把退出推迟到当前事件回调返回之后再执行。
            self._shutdown_win = None
            self.root.after(0, self.root.destroy)

        def _hover(_e):
            canvas.itemconfig(btn_box, fill=TIP_BTN_HOVER,
                              outline=TIP_BTN_HOVER)

        def _unhover(_e):
            canvas.itemconfig(btn_box, fill=TIP_BTN, outline=TIP_BTN)

        for item in (btn_box, btn_txt):
            canvas.tag_bind(item, '<Enter>', _hover)
            canvas.tag_bind(item, '<Leave>', _unhover)
            canvas.tag_bind(item, '<Button-1>', _confirm)

        self._shutdown_win = bubble
        bubble.deiconify()

    def _toast(self, msg):
        """在桌宠上方短暂显示一条提示。"""
        self._popup(body=msg, duration=2200)
