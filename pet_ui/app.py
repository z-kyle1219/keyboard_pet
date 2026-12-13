"""PetApp 主类：窗口、图标加载、拖拽、右键菜单等粘合层。

拆分说明（2026-10-18）：
本模块只保留「核心窗口与交互」——透明漂浮窗、图标加载与帧预生成、
拖拽/单击/入口菜单。
其余职责由 Mixin 拆分到独立文件，通过多重继承组合：
- AnimationMixin  呼吸 / 挤压 / 拎起动画
- PopupMixin      气泡卡片（瞬态提示）/ 关机提醒
- OrbitMixin      左键入口（轨道卡片面板）
- HeatmapMixin    键盘热力图
- TableMixin      历史表格
- MinimizeMixin   一键最小化
- DiskMixin       C 盘体检（只读：识别 + 报路径，不删不动）
- VaultMixin      琥珀（密码存储：列表全部条目 + 单击解密显示）
- TranslateMixin  翻译（热键快译 + 输入框）
- ClipboardMixin  剪贴板夹（栈：最新在前，选中即粘贴）

对外接口保持 `from pet_ui import PetApp` 不变，UI 行为与拆分前一致。
"""
import os
import sys
import tkinter as tk
from collections import deque

from PIL import Image

import config
from logger import logger
from pet_ui.animations import AnimationMixin
from pet_ui.heatmap import HeatmapMixin
from pet_ui.icon_ui import IconMixin
from pet_ui.orbit_menu import OrbitMixin
from pet_ui.popup import PopupMixin
from pet_ui.renderer import (
    _placeholder_icon,
    _prepare_pet,
    _compose_frame,
    frame_to_photo,
)
from pet_ui.schedule import ScheduleMixin
from pet_ui.table import TableMixin
from pet_ui.translate_ui import TranslateMixin
from pet_ui.weather_popup import WeatherMixin
from pet_ui.theme import TRANSPARENT

if sys.platform == 'win32':
    from pet_ui.disk_ui import DiskMixin
    from pet_ui.minimize import MinimizeMixin
    from pet_ui.vault_ui import VaultMixin
    from pet_ui.clipboard_ui import ClipboardMixin

    _PLATFORM_MIXINS = (MinimizeMixin, DiskMixin, VaultMixin, ClipboardMixin)
else:
    _PLATFORM_MIXINS = ()


class _PetAppBase(AnimationMixin, PopupMixin, HeatmapMixin, TableMixin,
                  ScheduleMixin, WeatherMixin, TranslateMixin,
                  IconMixin, OrbitMixin):
    def __init__(self, root, manager):
        self.root = root
        self.manager = manager
        self._press_origin = None
        self._moved = False
        self._icon = None
        # 当前显示的浮动气泡（拖拽时跟随）
        self._active_popup = None
        self._active_popup_canvas = None
        self._popup_offset = (0, 0)
        self._popup_after_ids = []
        # ---------- 动画状态 ----------
        self._frame_w = None        # 帧画布宽度
        self._frame_h = None        # 帧画布高度
        self._idle_photos = []      # 呼吸循环帧
        self._squash_photos = []    # 点击挤压帧
        self._lift_photo = None     # 拖拽拎起帧
        self._anim_mode = 'idle'    # idle / squash
        self._anim_job = None       # 当前 after 任务 id
        self._key_bubbles_enabled = True
        self._key_bubble_listener = None
        self._key_events = deque()
        self._key_bubbles = []
        self._idle_idx = 0          # 呼吸帧游标
        self._lifting = False       # 是否处于拖拽拎起态
        # ---------- 日程表状态 ----------
        self._badge_label = None    # 头顶「N 待办」角标 Label
        self._badge_image = None    # 角标图片（防 GC）
        self._schedule_win = None   # 日程窗口（防止叠加多个）
        # ---------- 左键入口面板（轨道卡片）----------
        self._orbit_win = None      # 面板窗口（防止叠加多个）
        self._orbit_h = 0           # 面板高度（点击命中与边界夹紧用）
        self._orbit_hover = -1      # 兼容旧状态；轨道菜单以连续游标驱动
        self._orbit_pos = 4.0       # 当前焦点卡片的连续位置
        self._orbit_target = 4      # 滚轮动画目标条目
        self._orbit_anim_after = None  # 轨道切换动画任务
        self._orbit_photo = None    # 面板图像（防 GC）
        self._orbit_canvas = None   # 面板画布
        self._orbit_base = None     # 兼容旧版静帧缓存
        # ---------- 天气状态 ----------
        self._weather_win = None    # 天气卡片窗口
        self._weather_state = None  # 由 main.py 注入的 WeatherState
        # ---------- 关机提醒 ----------
        self._shutdown_win = None   # 关机提醒气泡（点「知道啦」才退出）
        # ---------- C 盘体检（只读）----------
        self._disk_win = None       # 体检窗口（防叠加）
        self._disk_tree = None      # 结果表格
        self._disk_items = []       # 当前结果（与 iid 下标一一对应）
        self._disk_seen = set()     # 路径去重
        self._disk_queue = None     # 后台扫描 → 主线程的队列
        # ---------- 琥珀（密码存储）----------
        self._vault_win = None      # 琥珀窗口（条目列表 + 单击看密码）
        self._reveal_win = None     # 密码明文显示气泡（自动清屏）
        self._reveal_after_ids = []
        self._vault_w = 380         # 琥珀窗口尺寸缓存（拖拽跟随用）
        self._vault_h = 200
        self._reveal_w = 260        # 密码气泡尺寸缓存
        self._reveal_h = 120
        # ---------- 翻译 ----------
        self._translate_win = None        # 翻译输入窗口
        self._translate_entry = None      # 输入框（Text）
        self._translate_result_win = None # 译文结果卡片
        self._translate_w = 360           # 输入窗口尺寸缓存
        self._translate_h = 180
        self._result_w = 300              # 结果卡尺寸缓存
        self._result_h = 140
        self._translate_pending = 0       # 请求令牌（只认最后一次）
        self._translate_hotkey = None     # pynput GlobalHotKeys 监听器
        self._translate_last_hit = 0.0    # 热键节流时间戳
        # ---------- 剪贴板夹 ----------
        self._clip_win = None             # 面板窗口（防叠加）
        self._clip_canvas = None          # 面板画布
        self._clip_photo = None           # 面板图像（防 GC）
        self._clip_stack = None           # 栈本体（start_clipboard 创建）
        self._clip_watcher = None         # 轮询线程
        self._clip_hotkey = None          # 热键监听
        self._clip_sel = 0                # 当前选中下标（0 = 最新）
        self._clip_offset = 0             # 列表滚动起点
        self._clip_thumbs = {}            # 图片缩略图缓存
        self._setup_window()
        self._load_icon()

    # ---------- 窗口基础 ----------
    def _setup_window(self):
        self.root.overrideredirect(True)               # 去掉标题栏/边框
        self.root.attributes('-topmost', True)         # 始终置顶
        self.root.config(bg=TRANSPARENT)               # 背景设为透明色
        self.root.wm_attributes('-transparentcolor', TRANSPARENT)  # 抠掉该颜色
        # 尺寸依赖图标帧，在 _load_icon 里确定后再 apply

    # ---------- 图标 ----------
    def _load_icon(self):
        # 图标取自 config.PET_ICON：换图既可以在 assets/ 里替换后重启，
        # 也可以运行时调 change_pet_icon() 立刻生效（走的就是这个函数）。
        icon_path = config.PET_ICON
        self._stop_anim()
        # 先记住换图前的窗口几何：换头像不该把桌宠弹回屏幕左上角。
        # 以「底部中心」为锚点，新图站在原来的位置，脚底不跳。
        old_geom = None
        if self._frame_w and self._frame_h:
            try:
                old_geom = (self.root.winfo_x(), self.root.winfo_y(),
                            self._frame_w, self._frame_h)
            except Exception:
                old_geom = None
        try:
            img = Image.open(icon_path) if icon_path else _placeholder_icon()
        except Exception:
            # 图片损坏/路径错误：记录日志并回退到内置占位图标，不崩溃
            logger.exception('图标加载失败，回退到占位图：%s', icon_path)
            img = _placeholder_icon()

        # 基准人物（按高度缩放，透明图保留轮廓）
        pet = _prepare_pet(img, config.PET_HEIGHT)

        # 预生成动画帧
        self._idle_photos = [
            frame_to_photo(_compose_frame(pet, s, l)) for s, l in self._idle_pose()
        ]
        self._squash_photos = [
            frame_to_photo(_compose_frame(pet, 1.0, 0, sq))
            for sq in ((1.0, 1.0), (1.10, 0.88), (0.95, 1.06),
                       (1.04, 0.96), (1.0, 1.0))
        ]
        self._lift_photo = frame_to_photo(_compose_frame(pet, 0.75, 6))
        self._load_cat_typing(icon_path)

        self._frame_w = self._idle_photos[0].width()
        self._frame_h = self._idle_photos[0].height()

        if self._icon is not None:
            self._icon.destroy()
        self._icon = tk.Label(self.root, image=self._idle_photos[0],
                              bg=TRANSPARENT, bd=0)
        self._icon.pack(fill='both', expand=True)

        # 事件挂在图标上（角标在 schedule.py 里绑同一组处理函数）
        self._bind_pet_events(self._icon)

        # 应用窗口尺寸（帧画布大小）并开始呼吸动画
        if old_geom:
            ox, oy, ow, oh = old_geom
            nx = ox + ow // 2 - self._frame_w // 2   # 中心对齐
            ny = oy + oh - self._frame_h             # 底边对齐
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            nx = max(0, min(nx, sw - self._frame_w))
            ny = max(0, min(ny, sh - self._frame_h))
        else:
            nx, ny = 120, 120
        self.root.geometry(f'{self._frame_w}x{self._frame_h}+{nx}+{ny}')
        self._update_key_bubble_listener()
        self._resume_idle()
        # 在图标上叠加头顶角标（「N 待办」，临近截止变红）
        self._setup_badge()

    def change_pet_icon(self, path):
        """运行时换桌宠头像：记住选择 → 重载渲染。返回是否成功。

        换图不动窗口位置（`_load_icon` 以底部中心为锚点重排），
        也不用重启程序。图读不出来时保留原头像、只提示一句。
        """
        if not path or not os.path.isfile(path):
            self._toast('这张图找不到')
            return False
        previous = config.PET_ICON
        # 先记住再重载：写盘失败不影响这次切换，只是下次启动会回到上一张
        if not config.set_current_icon(path):
            logger.warning('头像选择未能保存，下次启动会回到上一个')
        try:
            self._load_icon()
            self._play_cat_handover(previous, path)
        except Exception:
            logger.exception('切换头像失败：%s', path)
            self._toast('这张图读不出来，换一张试试')
            return False
        return True

    # ---------- 拖拽 ----------
    def _on_press(self, e):
        self._press_origin = (e.x_root, e.y_root)
        self._win_origin = (self.root.winfo_x(), self.root.winfo_y())
        self._moved = False

    def _on_motion(self, e):
        if self._press_origin is None:
            return
        dx = e.x_root - self._press_origin[0]
        dy = e.y_root - self._press_origin[1]
        if abs(dx) > 3 or abs(dy) > 3:
            if not self._moved:
                self._moved = True
                # 拖拽开始：切换到拎起帧（阴影缩小、人物上浮）
                self._lifting = True
                self._stop_anim()
                self._icon.configure(image=self._lift_photo)
        self.root.geometry(
            f'+{self._win_origin[0] + dx}+{self._win_origin[1] + dy}')
        # 让悬浮气泡跟随图标一起移动
        if self._active_popup is not None and self._active_popup.winfo_exists():
            try:
                nx = self.root.winfo_x() + self._popup_offset[0]
                ny = self.root.winfo_y() + self._popup_offset[1]
                self._active_popup.geometry(
                    f'+{nx}+{max(0, ny)}')
            except Exception:
                pass
        # 让天气卡片跟随桌宠（并保持置顶不被遮挡）
        if getattr(self, '_weather_win', None) is not None:
            self._place_weather_win()
        # 让左键入口面板跟随桌宠
        if getattr(self, '_orbit_win', None) is not None:
            self._place_orbit_menu()
        # 让琥珀窗口跟随桌宠
        if getattr(self, '_vault_win', None) is not None:
            self._place_vault_win()
        # 让密码显示气泡跟随桌宠
        if getattr(self, '_reveal_win', None) is not None:
            self._place_reveal_win()
        # 让翻译输入窗口 / 结果卡片跟随桌宠
        if getattr(self, '_translate_win', None) is not None:
            self._place_translate_win()
        if getattr(self, '_translate_result_win', None) is not None:
            self._place_result_win()
        # 让剪贴板夹面板跟随桌宠
        if getattr(self, '_clip_win', None) is not None:
            self._place_clipboard_win()
        # 让关机提醒气泡跟随桌宠
        sw = getattr(self, '_shutdown_win', None)
        if sw is not None:
            try:
                if sw.winfo_exists():
                    sw.geometry(
                        f'+{self.root.winfo_x() + self._frame_w // 2 - sw.winfo_width() // 2}'
                        f'+{max(0, self.root.winfo_y() - sw.winfo_height() - 8)}')
            except Exception:
                pass

    def _on_release(self, e):
        # 拖拽结束：从拎起态落回呼吸
        if self._lifting:
            self._lifting = False
            self._resume_idle()
        # 按住未拖动视为"单击" → 挤压回弹 + 开合入口面板
        if not self._moved:
            self._play_squash()
            self._toggle_orbit_menu()
        self._press_origin = None

    # ---------- 事件绑定 ----------
    def _bind_pet_events(self, widget):
        """把拖拽/单击/右键事件绑到给定控件上。

        桌宠图标与头顶角标是两个独立控件。Tk 的事件只发给指针下那个
        控件、不会自动冒泡到父控件，若只在图标上绑定，点击落在角标
        区域时会被角标吞掉，表现为「有时左键点桌宠没反应」。
        故两处都绑定同一组处理函数。
        """
        widget.bind('<ButtonPress-1>', self._on_press)
        widget.bind('<B1-Motion>', self._on_motion)
        widget.bind('<ButtonRelease-1>', self._on_release)


PetApp = type('PetApp', (_PetAppBase,) + _PLATFORM_MIXINS, {})

