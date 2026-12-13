"""桌宠头像的界面部分：换头像子菜单、从本地文件导入。

口径：
- **入口是入口面板的一层子页**：点「换头像」后把同一块面板换成头像列表
  （`orbit_menu._orbit_get_items` 支持切换数据源），不另开窗口——
  换头像是一层浅操作，再弹一个窗口只多一次「该点哪里」的犹豫。
- **导入放后台线程**：可能触发 AI 抠图（首次要下模型，耗时以秒计），
  绝不能在 UI 线程里做，否则整个桌宠连同键盘监听都会卡住。
  线程里只算图、不碰 tkinter，完成后用 `root.after(0, ...)` 回主线程。
- 抠图为可选能力（见 `icon_cutout.py`）：没装就静默跳过，导入照常成功。
"""
import os
import threading
from functools import partial

import config
import pet_icon
from logger import logger


class IconMixin:
    """换头像菜单与导入流程。"""

    def _show_icon_menu(self):
        """把面板切到「头像列表」。

        `_orbit_run` 会先关掉菜单再调处理函数，所以这里要重新开一个面板。
        「返回」放在头像列表末尾。
        """
        items = [('上传照片…', '_pick_icon_file', 'plus')]
        bubble_action = '关闭按键气泡' if self._key_bubbles_enabled else '开启按键气泡'
        items.append((bubble_action, '_toggle_key_bubbles', 'face'))
        choices = config.list_icon_choices()
        if any(os.path.dirname(path) == config.USER_ICONS_DIR for _, path in choices):
            items.append(('删除上传头像…', '_show_icon_delete_menu', 'close'))
        for label, path in choices:
            # 每一项直接绑一个「切换到这个路径」的可调用对象，
            # 省掉在 _orbit_run 里按索引反查路径的中间层
            items.append((label, _IconSwitcher(self, path), 'face'))
        items.append(('返回', '_show_main_menu', 'back'))
        self._orbit_items = items
        self._show_orbit_menu()

    def _toggle_key_bubbles(self):
        self._key_bubbles_enabled = not self._key_bubbles_enabled
        self._update_key_bubble_listener()
        self._show_icon_menu()

    def _show_main_menu(self):
        """从子页回到主菜单。"""
        self._orbit_items = None
        self._show_orbit_menu()

    def _apply_icon(self, path):
        """切换到头像 path。"""
        self.change_pet_icon(path)

    def _pick_icon_file(self):
        """选本地图片当头像：选中后交给后台线程处理。"""
        from tkinter import filedialog
        # 不给 initialdir 时 Windows 会从「文档」起步，照片基本不在那儿；
        # 这里从上次选图的目录起步，第一次则在系统的「图片」库。
        path = filedialog.askopenfilename(
            parent=self.root,
            title='选一张图片当桌宠头像',
            initialdir=config.pick_start_dir(),
            filetypes=[('图片', '*.png *.jpg *.jpeg *.bmp *.gif'),
                       ('所有文件', '*.*')],
        )
        if not path:
            return
        config.remember_pick_dir(path)
        self._toast('正在处理图片…')
        threading.Thread(target=self._import_icon_worker, args=(path,),
                         daemon=True).start()

    def _import_icon_worker(self, src):
        """后台线程：读图、按需抠背景、缩放、落到 assets/user/。

        只做计算，不碰任何 tkinter 对象；结果一律 `root.after` 回主线程。
        """
        try:
            saved, _ = pet_icon.import_icon(src, remove_bg=True)
        except Exception:
            logger.exception('导入头像失败：%s', src)
            self.root.after(0, lambda: self._toast('这张图读不出来，换一张试试'))
            return
        self.root.after(0, lambda: self._after_import(saved))

    def _after_import(self, saved):
        """回到主线程后才切换头像。"""
        self.change_pet_icon(saved)

    def _show_icon_delete_menu(self):
        self._orbit_items = [
            (label, partial(self._delete_uploaded_icon, label, path), 'close')
            for label, path in config.list_icon_choices()
            if os.path.dirname(path) == config.USER_ICONS_DIR
        ]
        self._orbit_items.append(('返回', '_show_icon_menu', 'back'))
        self._show_orbit_menu()

    def _delete_uploaded_icon(self, label, path):
        from tkinter import messagebox

        if not messagebox.askyesno('删除上传头像', f'确定删除「{label}」？',
                                   parent=self.root):
            self._show_icon_delete_menu()
            return
        if not pet_icon.delete_icon(path):
            self._toast('头像删除失败')
        elif config.PET_ICON == path:
            fallback = config.current_icon_path()
            if fallback:
                self.change_pet_icon(fallback)
            else:
                config.set_current_icon(None)
                self._load_icon()
        self._show_icon_menu()


class _IconSwitcher:
    """把「切到某张图」包成可调用对象，供面板条目直接调用。

    面板条目约定是 `(文字, 方法名或可调用对象, 图标名)`；
    头像列表要让每一项携带自己的路径，用这个类比在元组里塞参数更省事。
    """

    def __init__(self, app, path):
        self._app = app
        self._path = path

    def __call__(self):
        self._app._apply_icon(self._path)
