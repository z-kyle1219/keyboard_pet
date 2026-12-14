"""左键入口：轨道式 3D 快捷面板。

菜单条目沿轻微弧线排列，滚轮或方向键切换焦点，点击焦点条目执行。
"""
import math
import sys
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk

from logger import logger
from pet_ui.theme import TRANSPARENT

PANEL_W = 244
PANEL_H = 424
SS = 2
CARD_W = 296
CARD_H = 62
CARD_GAP = 76
CENTER_Y = PANEL_H // 2
VISIBLE_RANGE = 2.55
PANEL_RADIUS = 20
PANEL_BG = '#f2faf6'
MUTED = '#6f8780'
FOCUS = '#08785f'

_FONT_PATHS = {
    False: [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\simhei.ttf'],
    True: [r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\msyh.ttc'],
}


def _load_font(size, bold=False):
    for path in _FONT_PATHS[bold]:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


class OrbitMixin:
    """提供轨道入口面板及其滚轮、键盘、点击交互。"""

    _ORBIT_ITEMS = (
        ('日程表', '_show_schedule', 'calendar'),
        ('历史所有', '_show_table', 'list'),
        ('键盘热力图', '_show_heatmap', 'grid'),
        *([('剪贴板夹', '_toggle_clipboard', 'clip'),
           ('琥珀', '_show_vault', 'diamond')] if sys.platform == 'win32' else []),
        ('翻译', '_show_translate', 'text'),
        ('天气', '_open_weather', 'weather'),
        ('API 设置', '_open_api_settings', 'text'),
        ('换头像', '_show_icon_menu', 'face'),
        *([('C 盘体检', '_show_disk_audit', 'disc'),
           ('一键最小化', '_minimize_all', 'collapse')]
          if sys.platform == 'win32' else []),
        ('退出', '_shutdown_prompt', 'close'),
    )

    def _orbit_get_items(self):
        """当前该显示哪一组条目。

        默认是主菜单；点「换头像」后把 `_orbit_items` 换成头像列表，
        复用同一个面板而不另开窗口——换头像是一层浅操作，再弹一个窗口
        只会多一次「该点哪里」的犹豫。
        """
        items = getattr(self, '_orbit_items', None)
        return items if items else self._ORBIT_ITEMS

    def _open_api_settings(self, focus_field=None):
        from pet_ui.api_settings_ui import open_settings
        open_settings(self.root, focus_field)

    def _orbit_metrics(self):
        return PANEL_W, PANEL_H

    def _orbit_font(self, size, bold=False):
        key = (size, bold)
        cache = getattr(self, '_orbit_fonts', None)
        if cache is None:
            cache = self._orbit_fonts = {}
        if key not in cache:
            cache[key] = _load_font(size * SS, bold)
        return cache[key]

    @staticmethod
    def _orbit_mix(a, b, ratio):
        ratio = max(0.0, min(1.0, ratio))
        aa = tuple(int(a[i:i + 2], 16) for i in (1, 3, 5))
        bb = tuple(int(b[i:i + 2], 16) for i in (1, 3, 5))
        return '#%02x%02x%02x' % tuple(
            round(aa[k] + (bb[k] - aa[k]) * ratio) for k in range(3))

    @staticmethod
    def _orbit_row_y(delta):
        lift = 14 * math.sin(math.pi * min(abs(delta), 1.0))
        return CENTER_Y + delta * CARD_GAP - lift

    def _render_orbit_menu(self, position=None):
        """根据连续游标绘制错落排列的条目。"""
        if position is None:
            position = getattr(self, '_orbit_pos', 0.0)
        w, h = PANEL_W * SS, PANEL_H * SS
        img = Image.new('RGBA', (w, h), PANEL_BG)
        items = self._orbit_get_items()
        count = len(items)
        slots = range(math.floor(position) - 3, math.floor(position) + 4)
        order = sorted(slots, key=lambda slot: abs(slot - position),
                       reverse=True)
        for slot in order:
            i = slot % count
            delta = slot - position
            distance = abs(delta)
            if distance > VISIBLE_RANGE:
                continue
            depth = max(0.0, 1.0 - distance / 3.2)
            scale = 0.78 + 0.22 * depth
            cw, ch = round(CARD_W * scale), round(CARD_H * scale)
            curve_x = math.copysign((distance ** 1.35) * 10, delta) if delta else 0
            cx = PANEL_W / 2 + 46 + curve_x
            cy = self._orbit_row_y(delta)
            tilt = max(-9.0, min(9.0, -delta * 4.0))
            active = slot == round(position)
            row = Image.new('RGBA', (cw * SS, ch * SS))
            draw = ImageDraw.Draw(row)
            label, _, icon = items[i]
            ink = FOCUS if active else self._orbit_mix(MUTED, PANEL_BG,
                                                       distance * 0.10)
            self._draw_orbit_icon(draw, icon, 52 * SS, ch * SS // 2, ink)
            draw.text((78 * SS, ch * SS // 2), label,
                      font=self._orbit_font(18 if active else 15, active),
                      fill=ink, anchor='lm')

            rotated = row.rotate(tilt, resample=Image.Resampling.BICUBIC,
                                 expand=True)
            x = round(cx * SS - rotated.width / 2)
            y = round(cy * SS - rotated.height / 2)
            img.alpha_composite(rotated, (x, y))

        img = img.resize((PANEL_W, PANEL_H), Image.Resampling.LANCZOS)
        mask = Image.new('L', (PANEL_W, PANEL_H), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, PANEL_W - 1, PANEL_H - 1],
            radius=PANEL_RADIUS, fill=255)
        img.putalpha(mask)
        return img

    @staticmethod
    def _draw_orbit_icon(d, kind, cx, cy, ink):
        w, u = 2 * SS, SS
        if kind == 'text':
            d.text((cx, cy), '文', font=_load_font(14 * SS),
                   fill=ink, anchor='mm')
        elif kind == 'calendar':
            d.rounded_rectangle([cx - 8*u, cy - 6*u, cx + 8*u, cy + 8*u],
                                radius=2*u, outline=ink, width=w)
            d.line([cx - 8*u, cy - u, cx + 8*u, cy - u], fill=ink, width=w)
            for dx in (-4, 4):
                d.line([cx + dx*u, cy - 9*u, cx + dx*u, cy - 4*u],
                       fill=ink, width=w)
        elif kind == 'list':
            for k, length in enumerate((14, 11, 8)):
                yy = cy + (k - 1) * 5 * u
                d.line([cx - 7*u, yy, cx + (length - 7)*u, yy],
                       fill=ink, width=w)
        elif kind == 'grid':
            for dx, dy in ((-6, -6), (1, -6), (-6, 1), (1, 1)):
                d.rounded_rectangle([cx + dx*u, cy + dy*u,
                                     cx + (dx+5)*u, cy + (dy+5)*u],
                                    radius=u, fill=ink)
        elif kind == 'clip':
            # 剪贴板：一块板 + 顶部小夹子
            d.rounded_rectangle([cx - 7*u, cy - 5*u, cx + 7*u, cy + 8*u],
                                radius=2*u, outline=ink, width=w)
            d.rounded_rectangle([cx - 4*u, cy - 9*u, cx + 4*u, cy - 4*u],
                                radius=u, fill=ink)
            d.line([cx - 5*u, cy + 1*u, cx + 5*u, cy + 1*u], fill=ink, width=w)
            d.line([cx - 5*u, cy + 5*u, cx + 2*u, cy + 5*u], fill=ink, width=w)
        elif kind == 'diamond':            d.line([cx, cy-8*u, cx+8*u, cy, cx, cy+8*u,
                    cx-8*u, cy, cx, cy-8*u], fill=ink, width=w, joint='curve')
        elif kind == 'weather':
            d.ellipse([cx-4*u, cy-4*u, cx+4*u, cy+4*u], outline=ink, width=w)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                d.line([cx+dx*6*u, cy+dy*6*u, cx+dx*9*u, cy+dy*9*u],
                       fill=ink, width=w)
        elif kind == 'disc':
            d.ellipse([cx-8*u, cy-8*u, cx+8*u, cy+8*u], outline=ink, width=w)
            d.ellipse([cx-3*u, cy-3*u, cx+3*u, cy+3*u], fill=ink)
        elif kind == 'face':
            # 头像：圆脸 + 两点眼睛 + 弯嘴
            d.ellipse([cx-8*u, cy-8*u, cx+8*u, cy+8*u], outline=ink, width=w)
            d.ellipse([cx-4*u, cy-3*u, cx-2*u, cy-1*u], fill=ink)
            d.ellipse([cx+2*u, cy-3*u, cx+4*u, cy-1*u], fill=ink)
            d.arc([cx-5*u, cy-1*u, cx+5*u, cy+6*u], 20, 160, fill=ink, width=w)
        elif kind == 'plus':
            d.line([cx-7*u, cy, cx+7*u, cy], fill=ink, width=w)
            d.line([cx, cy-7*u, cx, cy+7*u], fill=ink, width=w)
        elif kind == 'back':
            # 返回：向左的箭头
            d.line([cx+6*u, cy, cx-6*u, cy], fill=ink, width=w)
            d.line([cx-6*u, cy, cx-1*u, cy-5*u], fill=ink, width=w)
            d.line([cx-6*u, cy, cx-1*u, cy+5*u], fill=ink, width=w)
        elif kind == 'collapse':
            d.line([cx-7*u, cy-7*u, cx+4*u, cy+4*u], fill=ink, width=w)
            d.line([cx+5*u, cy-2*u, cx+5*u, cy+5*u, cx-2*u, cy+5*u],
                   fill=ink, width=w, joint='curve')
        elif kind == 'close':
            d.line([cx-6*u, cy-6*u, cx+6*u, cy+6*u], fill=ink, width=w)
            d.line([cx+6*u, cy-6*u, cx-6*u, cy+6*u], fill=ink, width=w)

    def _orbit_hit(self, x, y):
        """仅激活中央主卡；点击其它位置收起，避免误触侧后方卡片。"""
        position = getattr(self, '_orbit_pos', 0.0)
        index = round(position) % len(self._orbit_get_items())
        center_y = self._orbit_row_y(round(position) - position)
        if (PANEL_W * 0.18 <= x <= PANEL_W * 0.82 and
                center_y - CARD_H / 2 <= y <= center_y + CARD_H / 2):
            return index
        return None

    def _toggle_orbit_menu(self):
        if getattr(self, '_orbit_win', None) is not None:
            try:
                if self._orbit_win.winfo_exists():
                    self._close_orbit_menu()
                    return
            except Exception:
                pass
        self._show_orbit_menu()

    def _show_orbit_menu(self):
        top = tk.Toplevel(self.root)
        self._orbit_win = top
        self._orbit_h = PANEL_H
        self._orbit_pos = 0.0
        self._orbit_target = 0
        self._orbit_anim_after = None
        top.withdraw()
        top.overrideredirect(True)
        top.attributes('-topmost', True)
        top.config(bg=TRANSPARENT)
        top.wm_attributes('-transparentcolor', TRANSPARENT)
        top.geometry(f'{PANEL_W}x{PANEL_H}+0+0')
        canvas = tk.Canvas(top, width=PANEL_W, height=PANEL_H,
                           bg=TRANSPARENT, highlightthickness=0, bd=0,
                           takefocus=1)
        canvas.place(x=0, y=0, width=PANEL_W, height=PANEL_H)
        self._orbit_canvas = canvas
        self._orbit_photo = None
        canvas.bind('<Motion>', self._orbit_motion)
        canvas.bind('<Button-1>', self._orbit_click)
        canvas.bind('<MouseWheel>', self._orbit_wheel)
        canvas.bind('<Button-4>', lambda e: self._orbit_step(-1))
        canvas.bind('<Button-5>', lambda e: self._orbit_step(1))
        canvas.bind('<Up>', lambda e: self._orbit_step(-1))
        canvas.bind('<Down>', lambda e: self._orbit_step(1))
        canvas.bind('<Return>', self._orbit_activate)
        canvas.bind('<Escape>', lambda e: self._close_orbit_menu())
        self._orbit_paint()
        self._place_orbit_menu()
        top.deiconify()
        canvas.focus_set()

    def _close_orbit_menu(self):
        top = getattr(self, '_orbit_win', None)
        self._orbit_win = None
        self._orbit_canvas = None
        self._orbit_photo = None
        # 下次打开回到主菜单，别停在「换头像」那一页
        self._orbit_items = None
        job = getattr(self, '_orbit_anim_after', None)
        self._orbit_anim_after = None
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        if top is not None:
            try:
                top.destroy()
            except Exception:
                logger.exception('入口面板关闭失败')

    def _place_orbit_menu(self):
        top = getattr(self, '_orbit_win', None)
        if top is None:
            return
        try:
            if not top.winfo_exists():
                return
            px = self.root.winfo_x() + self._frame_w + 10
            py = self.root.winfo_y() + self._frame_h // 2 - PANEL_H // 2
            sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
            if px + PANEL_W + 8 > sw:
                px = self.root.winfo_x() - PANEL_W - 10
            px = max(8, min(px, sw - PANEL_W - 8))
            py = max(8, min(py, sh - PANEL_H - 8))
            top.geometry(f'+{int(px)}+{int(py)}')
        except Exception:
            logger.exception('入口面板定位失败')

    def _orbit_paint(self):
        canvas = getattr(self, '_orbit_canvas', None)
        if canvas is None:
            return
        try:
            image = ImageTk.PhotoImage(self._render_orbit_menu())
            canvas.delete('all')
            canvas.create_image(0, 0, image=image, anchor='nw')
            self._orbit_photo = image
        except Exception:
            logger.exception('入口面板渲染失败')

    def _orbit_motion(self, e):
        """指针落在侧卡时仅预选，不执行，点击主卡才打开功能。"""
        # 保留指针位置，不让 hover 改变焦点，避免鼠标移动导致卡片漂移。
        return None

    def _orbit_wheel(self, e):
        delta = -1 if e.delta > 0 else 1
        self._orbit_step(delta)
        return 'break'

    def _orbit_step(self, delta):
        self._orbit_target = getattr(self, '_orbit_target', 0) + delta
        if getattr(self, '_orbit_anim_after', None) is None:
            self._orbit_animate()
        return 'break'

    def _orbit_animate(self):
        self._orbit_anim_after = None
        current = getattr(self, '_orbit_pos', 0.0)
        target = getattr(self, '_orbit_target', 0)
        remaining = target - current
        if abs(remaining) < 0.015:
            self._orbit_pos = float(target)
            self._orbit_paint()
            return
        self._orbit_pos = current + remaining * 0.28
        self._orbit_paint()
        self._orbit_anim_after = self.root.after(16, self._orbit_animate)

    def _orbit_activate(self, _e=None):
        index = round(getattr(self, '_orbit_pos', 0.0)) % len(self._orbit_get_items())
        return self._orbit_run(index)

    def _orbit_click(self, e):
        hit = self._orbit_hit(e.x, e.y)
        if hit is None:
            self._close_orbit_menu()
            return
        self._orbit_run(hit)

    def _orbit_run(self, index):
        items = self._orbit_get_items()
        label, method, _ = items[index]
        # method 通常是方法名（主菜单）；头像列表里的每一项要带一个路径参数，
        # 用现成的可调用对象塞进来，省掉一个「按索引反查路径」的中间层。
        handler = method if callable(method) else getattr(self, method, None)
        self._close_orbit_menu()
        if handler is None:
            logger.error('入口面板条目缺少处理函数：%s → %s', label, method)
            return 'break'
        try:
            handler()
        except Exception:
            logger.exception('入口面板执行失败：%s', label)
        return 'break'
