"""桌宠动画状态机：呼吸循环、点击挤压回弹、拖拽拎起。

从原 pet_ui.py 原样迁移。作为 Mixin 混入 PetApp，
所有方法仍以 self 访问窗口与帧缓存，行为与拆分前完全一致。
"""
import math
import os
import time
from bisect import bisect_right
from collections import deque

from PIL import Image, ImageDraw, ImageFont, ImageSequence, ImageTk

import config
from pet_ui.renderer import _compose_frame, _prepare_pet, frame_to_photo
from pet_ui.theme import IDLE_FRAMES, IDLE_INTERVAL, SQUASH_INTERVAL


_KEY_ROWS = ('1234567890', 'qwertyuiop', 'asdfghjkl', 'zxcvbnm')
_BUBBLE_LIFETIME = .7
_MAX_BUBBLES = 5
_KEYCAP_NAMES = {'space': '空格'}


def _keycap_image(text):
    scale = 2
    fonts = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts')
    face = 'msyhbd.ttc' if not text.isascii() else 'seguisb.ttf'
    try:
        font = ImageFont.truetype(os.path.join(fonts, face), 14 * scale)
    except OSError:
        font = ImageFont.load_default(size=14 * scale)
    left, top, right, bottom = font.getbbox(text)
    width = max(28 * scale, right - left + 18 * scale)
    height = 28 * scale
    image = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 3 * scale, width - 1, height - 1),
                           radius=8 * scale, fill='#595459')
    draw.rounded_rectangle((0, 0, width - 1, 25 * scale - 1),
                           radius=8 * scale, fill='#fffdf6',
                           outline='#b0aaab', width=scale)
    draw.text(((width - left - right) / 2, 12 * scale - (top + bottom) / 2),
              text, font=font, fill='#302d32')
    image = image.resize((width // scale, height // scale), Image.LANCZOS)
    image.putalpha(image.getchannel('A').point(lambda alpha: 255 if alpha >= 128 else 0))
    return image


def _cat_name(path):
    if path and os.path.normcase(os.path.dirname(path)) == os.path.normcase(
            os.path.join(config.ASSETS_DIR, 'clack-clack')):
        return os.path.splitext(os.path.basename(path))[0]
    return None


class AnimationMixin:
    """提供 _idle_pose / _stop_anim / _resume_idle / _animate_idle / _play_squash。"""

    def _idle_pose(self):
        """呼吸循环的姿态序列：[(shadow_scale, lift), ...]。

        吸气时人物上浮、阴影略小；呼气时人物下沉、阴影略大。
        """
        poses = []
        for i in range(IDLE_FRAMES):
            phase = 2 * math.pi * i / IDLE_FRAMES
            lift = round(2.5 * (1 - math.cos(phase)))
            shadow_scale = 0.90 + 0.10 * math.cos(phase)
            poses.append((shadow_scale, lift))
        return poses

    def _stop_anim(self):
        """取消当前排队的动画 tick。"""
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None
        self._key_bubbles.clear()
        self._key_events.clear()
        if getattr(self, '_handover_geometry', None) is not None:
            self.root.geometry(self._handover_geometry)
            self._handover_geometry = None

    def _load_cat_typing(self, path):
        self._typing_frames = []
        self._typing_count = self.manager.current_count()
        self._typing_started = 0
        self._typing_side = 0
        name = _cat_name(path)
        if name is None:
            return
        try:
            for side in ('left', 'right'):
                source = os.path.join(os.path.dirname(path), f'{name}-{side}.webp')
                with Image.open(source) as image:
                    self._typing_frames.append([
                        frame_to_photo(_compose_frame(
                            _prepare_pet(frame.convert('RGBA'), config.PET_HEIGHT),
                            1.0, 0))
                        for frame in ImageSequence.Iterator(image)
                    ])
        except OSError:
            self._typing_frames = []

    def _update_key_bubble_listener(self):
        if self._key_bubble_listener is not None:
            self.manager.remove_listener(self._key_bubble_listener)
            self._key_bubble_listener = None
        self._key_events = deque(maxlen=_MAX_BUBBLES)
        self._key_bubbles.clear()
        if self._key_bubbles_enabled and _cat_name(config.PET_ICON):
            events = self._key_events

            def on_key(name):
                events.append((time.monotonic(), name))

            self._key_bubble_listener = on_key
            self.manager.add_listener(on_key)

    def _animate_key_bubbles(self, now):
        for _ in range(_MAX_BUBBLES):
            try:
                pressed, name = self._key_events.popleft()
            except IndexError:
                break
            if now - pressed >= _BUBBLE_LIFETIME or not name.isprintable():
                continue
            text = name.upper() if len(name) == 1 else name.replace('_', ' ').title()
            text = _KEYCAP_NAMES.get(name, text)
            x, y = .52, .78
            for index, row in enumerate(_KEY_ROWS):
                if len(name) == 1 and name.lower() in row:
                    x = .28 + .045 * (row.index(name.lower()) + index / 2)
                    y = .70 + .025 * index
                    break
            if len(self._key_bubbles) == _MAX_BUBBLES:
                self._key_bubbles.pop(0)
            self._key_bubbles.append((_keycap_image(text[:14]), pressed, x, y))

        self._key_bubbles = [bubble for bubble in self._key_bubbles
                             if now - bubble[1] < _BUBBLE_LIFETIME]

    def _compose_key_bubbles(self, photo, now):
        frame = ImageTk.getimage(photo).convert('RGBA')
        for image, pressed, x, y in self._key_bubbles:
            age = max(0, now - pressed)
            left = round(frame.width * x - image.width / 2)
            top = round(frame.height * y - age * 32 - image.height)
            frame.alpha_composite(image, (left, top))
        return frame_to_photo(frame)

    def _play_cat_handover(self, previous, path):
        old, new = _cat_name(previous), _cat_name(path)
        if not old or not new or old == new:
            return
        source = os.path.join(os.path.dirname(path), f'{old}-to-{new}.webp')
        try:
            with Image.open(source) as image:
                scale = config.PET_HEIGHT / 272
                size = tuple(round(edge * scale) for edge in image.size)
                frames = []
                frame_ends = []
                elapsed = 0
                for frame in ImageSequence.Iterator(image):
                    frames.append(frame_to_photo(
                        frame.convert('RGBA').resize(size, Image.LANCZOS)))
                    elapsed += frame.info.get('duration', 50)
                    frame_ends.append(elapsed)
        except OSError:
            return
        self._stop_anim()
        self.root.update_idletasks()
        self._handover_geometry = self.root.geometry()
        x = self.root.winfo_x() + (self._frame_w - size[0]) // 2
        y = self.root.winfo_y() + self._frame_h - size[1] - 12
        self.root.geometry(f'{size[0]}x{size[1]}{x:+d}{y:+d}')
        self._anim_mode = 'handover'
        started = time.monotonic()

        def step():
            index = bisect_right(frame_ends, (time.monotonic() - started) * 1000)
            if index >= len(frames):
                self._stop_anim()
                self._resume_idle()
                return
            self._icon.configure(image=frames[index])
            self._anim_job = self.root.after(25, step)

        step()

    def _resume_idle(self):
        """回到呼吸循环。"""
        self._anim_mode = 'idle'
        self._idle_idx = 0
        self._idle_updated = 0
        self._typing_started = 0
        self._icon.configure(image=self._idle_photos[0])
        self._animate_idle()

    def _animate_idle(self):
        if self._anim_mode != 'idle':
            return
        now = time.monotonic()
        photo = None
        interval = IDLE_INTERVAL
        if self._key_bubble_listener is not None:
            interval = 30
            self._animate_key_bubbles(now)
        if self._typing_frames:
            interval = 30
            count = self.manager.current_count()
            if count != self._typing_count and now - self._typing_started >= .09:
                if count > self._typing_count:
                    self._typing_side ^= 1
                    self._typing_started = now
                self._typing_count = count
            frames = self._typing_frames[self._typing_side]
            index = int((now - self._typing_started) / .03)
            if index < len(frames):
                photo = frames[index]
        if photo is None:
            if now - self._idle_updated >= IDLE_INTERVAL / 1000:
                self._idle_idx = (self._idle_idx + 1) % len(self._idle_photos)
                self._idle_updated = now
            photo = self._idle_photos[self._idle_idx]
        if self._key_bubbles:
            photo = self._compose_key_bubbles(photo, now)
        self._displayed_photo = photo
        self._icon.configure(image=photo)
        self._anim_job = self.root.after(interval, self._animate_idle)

    def _play_squash(self):
        """点击挤压回弹动画（squash & stretch）。"""
        self._anim_mode = 'squash'
        self._stop_anim()
        idx = [0]

        def step():
            if idx[0] >= len(self._squash_photos):
                self._resume_idle()
                return
            self._icon.configure(image=self._squash_photos[idx[0]])
            idx[0] += 1
            self._anim_job = self.root.after(SQUASH_INTERVAL, step)

        step()
