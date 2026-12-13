"""桌宠头像的导入与预处理（纯逻辑，不依赖 tkinter，可单测）。

职责只有两件：
1. 把用户选的图片收进 `assets/user/`，换个不重名的文件名
2. 顺手压一下尺寸（手机照片动辄四千像素，桌宠只显示 160 高）

**不做圆角、不做抠图**：
- 圆角/裁方是渲染层 `_prepare_pet` 的事，对没透明通道的图自动兜底，
  这里再做一遍只会两处逻辑打架。
- 抠背景要 AI 模型，是可选能力，放在 `icon_cutout.py`，没装也不影响导入。
"""
import os
import time

from PIL import Image, ImageOps

import config

# 存下来的头像长边上限。桌宠只显示 160 高，留 800 足够放大看，
# 又不至于让 assets/user/ 里堆一堆几兆的原图。
MAX_SIDE = 800


def _has_alpha(img):
    """判断图片是否带透明通道（与 renderer._has_alpha 同一口径）。"""
    if img.mode in ('RGBA', 'LA'):
        return True
    if img.mode == 'P' and 'transparency' in img.info:
        return True
    return False


def fit(img, max_side=MAX_SIDE):
    """长边缩到 max_side 以内；本来就小的图原样返回（不放大，不糊）。"""
    w, h = img.size
    long_side = max(w, h)
    if long_side <= max_side:
        return img
    scale = max_side / long_side
    return img.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                      Image.LANCZOS)


def _unique_path(dest_dir, stem):
    """同秒内导入两张也不覆盖：撞名就加 -2、-3。"""
    base = os.path.join(dest_dir, stem)
    path = base + '.png'
    n = 2
    while os.path.exists(path):
        path = f'{base}-{n}.png'
        n += 1
    return path


def import_icon(src_path, dest_dir=None, remove_bg=False):
    """把一张图片收进头像目录，返回 (保存后的路径, 是否真的抠了背景)。

    - 手机照片先按 EXIF 转正，否则竖拍的照片会躺着
    - remove_bg=True 时尝试 AI 抠背景；**抠失败就当没要求**，退回原图
      （渲染层会用圆角兜底），不因为缺依赖或没网就让整个导入失败
    """
    dest_dir = dest_dir or config.USER_ICONS_DIR
    os.makedirs(dest_dir, exist_ok=True)

    with Image.open(src_path) as raw:
        img = ImageOps.exif_transpose(raw)
        img.load()

    cut = False
    if remove_bg:
        # 延迟导入：没装 rembg 的项目不该为了这个功能多加载任何东西
        import icon_cutout
        cut_img = icon_cutout.remove_background(img)
        if cut_img is not None:
            img = cut_img
            cut = True

    img = fit(img.convert('RGBA'))
    stem = time.strftime('user_%Y%m%d_%H%M%S')
    path = _unique_path(dest_dir, stem)
    img.save(path, 'PNG')
    return path, cut


def delete_icon(path):
    """删掉一张用户上传的头像。只允许删 `assets/user/` 里的，
    防止传错路径把用户放在 assets/ 根目录的原图删了。返回是否真删了。"""
    if not path:
        return False
    folder = os.path.dirname(os.path.abspath(path))
    if folder != os.path.abspath(config.USER_ICONS_DIR):
        return False
    try:
        os.remove(path)
        return True
    except Exception:
        return False
