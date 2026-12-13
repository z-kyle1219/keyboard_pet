"""左键入口：轨道卡片面板（ORBIT）。

设计来源：八张卡片沿一条弧面前后错位，像环绕桌宠的一圈控制面板——
顶边与底边收窄、中间外扩，卡片靠**错位 + 投影**分层，而不是靠颜色。

为什么整体离屏渲染（Pillow）而不用 tkinter 控件：
- 卡片要圆角 + 柔和投影，tkinter 画不出投影，Canvas 画圆角也很费劲；
- 卡片要沿弧线错位，控件布局做不到这种"半自由"的位置；
- 一次渲染成一张图，tkinter 只负责贴图 + 命中测试，逻辑最简单。

三个工程约束（踩过才这么写）：
1. **不能用半透明像素**：窗口靠 transparentcolor（品红）抠透明，Tk 会把
   半透明像素和品红混在一起，投影会变成粉边。所以投影是先在面板底色上
   混合成不透明像素，最后只用圆角遮罩把面板外的区域置为全透明。
2. **2 倍超采样**：PIL 的直线/圆弧没有抗锯齿，先按 2 倍画再 LANCZOS 缩小，
   圆角和文字才不会毛糙。
3. **静帧缓存**：面板底 + 全部投影与悬停无关，算一次缓存起来；鼠标划过时
   只重画卡片本身，避免每次移动都重算高斯模糊。

交互口径：
- 左键单击桌宠 → 打开；再点桌宠 / 点底部圆钮 / 点面板空白 → 关闭；
- 点中某张卡 → 先关面板再执行该条目（先关是为了不被「一键最小化」最小化掉）；
- 拖拽桌宠时面板跟随（由 app.py 的 `_on_motion` 调 `_place_orbit_menu`）。

作为 Mixin 混入 PetApp，self 语义与其他 Mixin 一致。
"""
import tkinter as tk

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk

from logger import logger
from pet_ui.theme import (
    ORBIT_ACTIVE_BG,
    ORBIT_ACTIVE_BORDER,
    ORBIT_ACTIVE_ICON_BG,
    ORBIT_ACTIVE_ICON_INK,
    ORBIT_ACTIVE_TEXT,
    ORBIT_BG,
    ORBIT_BORDER,
    ORBIT_CARD,
    ORBIT_ICON_BG,
    ORBIT_ICON_INK,
    ORBIT_MUTED,
    ORBIT_SHADOW,
    ORBIT_TEXT,
    TRANSPARENT,
)

# ---------- 尺寸（96 DPI 逻辑像素）----------
PANEL_W = 320
PAD = 22                  # 面板内边距
HEADER_H = 20             # 顶部小标题占用高度
HEADER_GAP = 12
CARD_W = 258              # 卡片基准宽度（弧面处按错位量收窄，右缘更齐）
CARD_H = 48
CARD_GAP = 8
RADIUS = 14               # 卡片圆角
PANEL_RADIUS = 24         # 面板圆角
ICON = 34                 # 图标方块边长
ARROW_R = 17              # 底部圆钮半径
FOOTER_GAP = 10
FOOTER_PAD = 18
SS = 2                    # 超采样倍数

# 弧面错位：中间外扩、上下收窄。索引与条目一一对应。
# 卡片宽度同时按 ARC 收窄一半，两端的左右缘才会同时收拢成月牙弧。
ARC = (0, 8, 15, 20, 20, 16, 9, 0)

ORBIT_TITLE = '快捷入口'

_FONT_PATHS = {
    False: [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\simhei.ttf'],
    True: [r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\msyh.ttc'],
}


def _load_font(size, bold=False):
    """加载中文字体，失败退回 Pillow 默认字体（宁可难看，不可崩）。"""
    for path in _FONT_PATHS[bold]:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


class OrbitMixin:
    """提供 _toggle_orbit_menu / _show_orbit_menu / _close_orbit_menu /
    _place_orbit_menu / _render_orbit_menu / _orbit_hit / _orbit_click。
    """

    # (标题, 要调用的方法名, 图标类型)
    _ORBIT_ITEMS = (
        ('日程表', '_show_schedule', 'calendar'),
        ('历史所有', '_show_table', 'list'),
        ('键盘热力图', '_show_heatmap', 'grid'),
        ('琥珀', '_show_vault', 'diamond'),
        ('翻译', '_show_translate', 'text'),
        ('C 盘体检', '_show_disk_audit', 'disc'),
        ('一键最小化', '_minimize_all', 'collapse'),
        ('退出', '_shutdown_prompt', 'close'),
    )

    # ---------- 尺寸与坐标 ----------
    def _orbit_metrics(self):
        """返回 (卡片区顶边, 圆钮顶边, 面板总高)。"""
        n = len(self._ORBIT_ITEMS)
        top = PAD + HEADER_H + HEADER_GAP
        cards_h = n * CARD_H + (n - 1) * CARD_GAP
        footer_top = top + cards_h + FOOTER_GAP
        height = footer_top + 2 * ARROW_R + FOOTER_PAD
        return top, footer_top, height

    def _orbit_card_box(self, i):
        """第 i 张卡片的 (左上 x, 左上 y, 宽)。弧面错位只改横向。"""
        top = PAD + HEADER_H + HEADER_GAP
        step = ARC[i % len(ARC)]
        return (PAD + step,
                top + i * (CARD_H + CARD_GAP),
                CARD_W - step // 2)

    # ---------- 字体 ----------
    def _orbit_font(self, size, bold=False):
        """按（字号, 粗细）缓存字体。字号传逻辑像素，内部乘超采样倍数。"""
        key = (size, bold)
        cache = getattr(self, '_orbit_fonts', None)
        if cache is None:
            cache = self._orbit_fonts = {}
        if key not in cache:
            cache[key] = _load_font(size * SS, bold)
        return cache[key]

    # ---------- 渲染 ----------
    def _orbit_base_image(self):
        """面板底 + 全部卡片投影（与悬停无关），算一次缓存。

        投影必须在这里就和面板底色混成不透明像素——窗口靠抠色透明，
        留着半透明像素的话 Tk 会拿它跟品红混，边上一圈粉。
        """
        if getattr(self, '_orbit_base', None) is not None:
            return self._orbit_base
        _, _, height = self._orbit_metrics()
        size = (PANEL_W * SS, height * SS)
        base = Image.new('RGB', size, ORBIT_BG)

        mask = Image.new('L', size, 0)
        md = ImageDraw.Draw(mask)
        for i in range(len(self._ORBIT_ITEMS)):
            x, y, cw = self._orbit_card_box(i)
            md.rounded_rectangle(
                [x * SS, (y + 5) * SS,
                 (x + cw) * SS, (y + 5 + CARD_H) * SS],
                radius=RADIUS * SS, fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(4 * SS))
        # 0.26 的不透明度：足够把卡片从浅底上托起来，又不至于糊成一片灰
        mask = mask.point(lambda v: int(v * 0.26))
        shadow = Image.new('RGBA', size, ORBIT_SHADOW + (0,))
        shadow.putalpha(mask)
        base = Image.alpha_composite(base.convert('RGBA'), shadow).convert('RGB')

        self._orbit_base = base
        return base

    def _render_orbit_menu(self, hover=-1):
        """画整张面板。hover 为当前指向的卡片下标，-1 表示没有。"""
        top, footer_top, height = self._orbit_metrics()
        img = self._orbit_base_image().copy()
        d = ImageDraw.Draw(img)

        d.text((PAD * SS, (PAD + HEADER_H // 2) * SS), ORBIT_TITLE,
               font=self._orbit_font(11), fill=ORBIT_MUTED, anchor='lm')

        for i, (label, _, icon) in enumerate(self._ORBIT_ITEMS):
            active = (i == hover)
            x, y, cw = self._orbit_card_box(i)
            d.rounded_rectangle(
                [x * SS, y * SS, (x + cw) * SS, (y + CARD_H) * SS],
                radius=RADIUS * SS,
                fill=ORBIT_ACTIVE_BG if active else ORBIT_CARD,
                outline=ORBIT_ACTIVE_BORDER if active else None,
                width=2 * SS if active else 1)

            # 图标方块
            ix = x + 8
            iy = y + (CARD_H - ICON) // 2
            d.rounded_rectangle(
                [ix * SS, iy * SS, (ix + ICON) * SS, (iy + ICON) * SS],
                radius=10 * SS,
                fill=ORBIT_ACTIVE_ICON_BG if active else ORBIT_ICON_BG)
            self._draw_orbit_icon(
                d, icon, (ix + ICON // 2) * SS, (iy + ICON // 2) * SS,
                ORBIT_ACTIVE_ICON_INK if active else ORBIT_ICON_INK)

            d.text(((x + 8 + ICON + 12) * SS, (y + CARD_H // 2) * SS), label,
                   font=self._orbit_font(13, active),
                   fill=ORBIT_ACTIVE_TEXT if active else ORBIT_TEXT,
                   anchor='lm')

        # 底部圆钮：收起
        acx, acy = PANEL_W // 2, footer_top + ARROW_R
        d.ellipse([(acx - ARROW_R) * SS, (acy - ARROW_R) * SS,
                   (acx + ARROW_R) * SS, (acy + ARROW_R) * SS],
                  fill=ORBIT_CARD, outline=ORBIT_BORDER, width=SS)
        stroke = max(1, int(1.6 * SS))
        d.line([(acx - 5) * SS, (acy - 3) * SS, acx * SS, (acy + 3) * SS,
                (acx + 5) * SS, (acy - 3) * SS],
               fill=ORBIT_MUTED, width=stroke, joint='curve')

        # 先缩到最终尺寸，再套圆角遮罩——顺序不能反：
        # 若先套 alpha 再缩放，LANCZOS 会在边缘插值出半透明像素，
        # 而 Tk 会把半透明像素和抠色品红混在一起，边缘就出现一圈粉边。
        # 遮罩在最终尺寸上只有 0/255 两种值，边界干净。
        img = img.resize((PANEL_W, height), Image.LANCZOS).convert('RGBA')
        cut = Image.new('L', (PANEL_W, height), 0)
        ImageDraw.Draw(cut).rounded_rectangle(
            [0, 0, PANEL_W - 1, height - 1], radius=PANEL_RADIUS, fill=255)
        img.putalpha(cut)
        return img

    @staticmethod
    def _draw_orbit_icon(d, kind, cx, cy, ink):
        """在 (cx, cy) 画一个小图标（坐标已乘超采样倍数）。"""
        w = max(1, int(1.8 * SS))
        u = SS  # 一个逻辑像素

        if kind == 'text':
            d.text((cx, cy), '文', font=_load_font(14 * SS),
                   fill=ink, anchor='mm')
        elif kind == 'calendar':
            d.rounded_rectangle(
                [cx - 8 * u, cy - 6 * u, cx + 8 * u, cy + 8 * u],
                radius=2 * u, outline=ink, width=w)
            d.line([cx - 8 * u, cy - 1 * u, cx + 8 * u, cy - 1 * u],
                   fill=ink, width=w)
            for dx in (-4, 4):
                d.line([cx + dx * u, cy - 9 * u, cx + dx * u, cy - 4 * u],
                       fill=ink, width=w)
        elif kind == 'list':
            for k, length in enumerate((14, 11, 8)):
                yy = cy + (k - 1) * 5 * u
                d.line([cx - 7 * u, yy, cx + (length - 7) * u, yy],
                       fill=ink, width=w)
        elif kind == 'grid':
            for dx, dy, side in ((-6, -6, 5), (1, -6, 5), (-6, 1, 5), (1, 1, 5)):
                d.rounded_rectangle(
                    [cx + dx * u, cy + dy * u,
                     cx + (dx + side) * u, cy + (dy + side) * u],
                    radius=1 * u, fill=ink)
        elif kind == 'diamond':
            d.line([cx, cy - 8 * u, cx + 8 * u, cy,
                    cx, cy + 8 * u, cx - 8 * u, cy, cx, cy - 8 * u],
                   fill=ink, width=w, joint='curve')
        elif kind == 'disc':
            d.ellipse([cx - 8 * u, cy - 8 * u, cx + 8 * u, cy + 8 * u],
                      outline=ink, width=w)
            d.ellipse([cx - 3 * u, cy - 3 * u, cx + 3 * u, cy + 3 * u],
                      fill=ink)
        elif kind == 'collapse':
            d.line([cx - 7 * u, cy - 7 * u, cx + 4 * u, cy + 4 * u],
                   fill=ink, width=w)
            d.line([cx + 5 * u, cy - 2 * u, cx + 5 * u, cy + 5 * u,
                    cx - 2 * u, cy + 5 * u],
                   fill=ink, width=w, joint='curve')
        elif kind == 'close':
            d.line([cx - 6 * u, cy - 6 * u, cx + 6 * u, cy + 6 * u],
                   fill=ink, width=w)
            d.line([cx + 6 * u, cy - 6 * u, cx - 6 * u, cy + 6 * u],
                   fill=ink, width=w)

    # ---------- 命中测试 ----------
    def _orbit_hit(self, x, y):
        """把画布坐标翻译成「第几张卡」/ 'footer' / None（空白）。"""
        for i in range(len(self._ORBIT_ITEMS)):
            cx, cy, cw = self._orbit_card_box(i)
            if cy <= y <= cy + CARD_H and cx <= x <= cx + cw:
                return i
            if cy <= y <= cy + CARD_H:
                return None      # 落在这一行的空白里，不算点中
        _, footer_top, _ = self._orbit_metrics()
        acx, acy = PANEL_W // 2, footer_top + ARROW_R
        if (x - acx) ** 2 + (y - acy) ** 2 <= (ARROW_R + 2) ** 2:
            return 'footer'
        return None

    # ---------- 显示 / 关闭 ----------
    def _toggle_orbit_menu(self):
        """左键单击桌宠：开着就收起，没开就打开。"""
        if getattr(self, '_orbit_win', None) is not None:
            try:
                if self._orbit_win.winfo_exists():
                    self._close_orbit_menu()
                    return
            except Exception:
                pass
        self._show_orbit_menu()

    def _show_orbit_menu(self):
        """构建并显示面板（先藏后显，避免闪一下默认浅色空壳）。"""
        _, _, height = self._orbit_metrics()
        self._orbit_h = height

        top = tk.Toplevel(self.root)
        self._orbit_win = top
        top.withdraw()
        top.overrideredirect(True)
        top.attributes('-topmost', True)
        # 圆角镂空：面板四角外是全透明，靠抠底色透出桌面
        top.config(bg=TRANSPARENT)
        top.wm_attributes('-transparentcolor', TRANSPARENT)
        top.geometry(f'{PANEL_W}x{height}+0+0')

        canvas = tk.Canvas(top, width=PANEL_W, height=height,
                           bg=TRANSPARENT, highlightthickness=0, bd=0)
        # 用 place 精确定位：pack 由 Tk 自己算尺寸，偶尔比窗口小 1px，
        # 漏出的那 1px 就是抠色品红（表现为面板边上一条粉线）。
        canvas.place(x=0, y=0, width=PANEL_W, height=height)
        self._orbit_canvas = canvas
        self._orbit_hover = -1
        self._orbit_photo = None

        canvas.bind('<Motion>', self._orbit_motion)
        canvas.bind('<Leave>', self._orbit_leave)
        canvas.bind('<Button-1>', self._orbit_click)

        self._orbit_paint(-1)
        self._place_orbit_menu()
        top.deiconify()

    def _close_orbit_menu(self):
        """关闭面板并清掉缓存引用（缓存随尺寸复用，关窗不清）。"""
        top = getattr(self, '_orbit_win', None)
        self._orbit_win = None
        self._orbit_hover = -1
        self._orbit_photo = None
        self._orbit_canvas = None
        if top is None:
            return
        try:
            top.destroy()
        except Exception:
            logger.exception('入口面板关闭失败')

    def _place_orbit_menu(self):
        """贴在桌宠右侧（右边放不下就翻到左侧），并夹紧在屏幕内。

        面板很高，贴上方会顶出屏幕；横向摆放也更不容易遮住桌宠本身。
        """
        top = getattr(self, '_orbit_win', None)
        if top is None:
            return
        try:
            if not top.winfo_exists():
                return
            px = self.root.winfo_x() + self._frame_w + 10
            py = self.root.winfo_y() - 40
            sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
            if px + PANEL_W + 8 > sw:
                px = self.root.winfo_x() - PANEL_W - 10
            px = max(8, min(px, sw - PANEL_W - 8))
            py = max(8, min(py, sh - self._orbit_h - 8))
            top.geometry(f'+{int(px)}+{int(py)}')
        except Exception:
            logger.exception('入口面板定位失败')

    # ---------- 悬停 / 点击 ----------
    def _orbit_paint(self, hover):
        """按悬停态重画一次面板。悬停没变就不重画。"""
        canvas = getattr(self, '_orbit_canvas', None)
        if canvas is None:
            return
        try:
            photo = ImageTk.PhotoImage(self._render_orbit_menu(hover))
            canvas.delete('all')
            canvas.create_image(0, 0, image=photo, anchor='nw')
            self._orbit_photo = photo          # 防 GC
            self._orbit_hover = hover
        except Exception:
            logger.exception('入口面板渲染失败')

    def _orbit_motion(self, e):
        hit = self._orbit_hit(e.x, e.y)
        hover = hit if isinstance(hit, int) else -1
        if hover != getattr(self, '_orbit_hover', -1):
            self._orbit_paint(hover)

    def _orbit_leave(self, _e=None):
        if getattr(self, '_orbit_hover', -1) != -1:
            self._orbit_paint(-1)

    def _orbit_click(self, e):
        """点卡片 → 先关面板再执行（先关是怕「一键最小化」把面板自己也收掉）。"""
        hit = self._orbit_hit(e.x, e.y)
        if not isinstance(hit, int):
            self._close_orbit_menu()      # 圆钮 / 空白都当「收起」
            return
        label, method, _ = self._ORBIT_ITEMS[hit]
        handler = getattr(self, method, None)
        self._close_orbit_menu()
        if handler is None:
            logger.error('入口面板条目缺少处理函数：%s → %s', label, method)
            return
        try:
            handler()
        except Exception:
            logger.exception('入口面板执行失败：%s', label)
