"""头像导入的纯逻辑测试（不碰 tkinter、不碰真实 assets/）。

只测三件事：尺寸要不要缩、文件落没落对地方、删的时候会不会越界。
「圆角/抠图」不在这里——那分别属于渲染层与可选的 AI 能力。
"""
import os

from PIL import Image

import pet_icon


def _save(path, size=(100, 80), mode='RGB'):
    Image.new(mode, size, (200, 30, 30)).save(path)
    return str(path)


def test_fit_shrinks_only_when_needed(tmp_path):
    big = Image.new('RGB', (4000, 3000))
    out = pet_icon.fit(big, max_side=800)
    assert max(out.size) == 800
    # 宽高比要保住，否则人物会被拉扁
    assert out.size == (800, 600)


def test_fit_leaves_small_image_untouched():
    small = Image.new('RGB', (120, 90))
    assert pet_icon.fit(small, max_side=800).size == (120, 90)


def test_import_saves_png_into_dest(tmp_path):
    src = _save(tmp_path / 'photo.jpg')
    out_dir = tmp_path / 'user'
    saved, cut = pet_icon.import_icon(src, dest_dir=str(out_dir))
    assert cut is False          # 没要求抠图
    assert saved.startswith(str(out_dir))
    with Image.open(saved) as im:
        assert im.format == 'PNG'
        assert im.mode == 'RGBA'


def test_import_respects_size_cap(tmp_path):
    src = _save(tmp_path / 'huge.png', size=(3000, 2000))
    saved, _ = pet_icon.import_icon(src, dest_dir=str(tmp_path / 'user'))
    with Image.open(saved) as im:
        assert max(im.size) <= pet_icon.MAX_SIDE


def test_import_does_not_overwrite_same_second(tmp_path):
    """同一秒导两张，不能互相覆盖（时间戳精确到秒，容易撞）。"""
    src = _save(tmp_path / 'a.png')
    out_dir = str(tmp_path / 'user')
    first, _ = pet_icon.import_icon(src, dest_dir=out_dir)
    second, _ = pet_icon.import_icon(src, dest_dir=out_dir)
    assert first != second


def test_delete_refuses_paths_outside_user_dir(tmp_path):
    """只允许删 assets/user/ 里的；预置素材和原图必须拒绝。"""
    outside = _save(tmp_path / 'preset.png')
    assert pet_icon.delete_icon(outside) is False
    assert Image.open(outside) is not None   # 文件还在


def test_delete_refuses_shipped_cat_asset(tmp_path, monkeypatch):
    """默认猫素材不能通过上传头像删除接口移除。"""
    user_dir = tmp_path / 'user'
    monkeypatch.setattr(pet_icon.config, 'USER_ICONS_DIR', str(user_dir))
    cat = tmp_path / 'clack-clack' / 'black.png'
    cat.parent.mkdir()
    _save(cat)
    assert pet_icon.delete_icon(str(cat)) is False
    assert cat.exists()


def test_delete_removes_imported_icon(tmp_path, monkeypatch):
    """delete_icon 只认 config.USER_ICONS_DIR，测试里把它指到临时目录。"""
    out_dir = tmp_path / 'user'
    monkeypatch.setattr(pet_icon.config, 'USER_ICONS_DIR', str(out_dir))
    src = _save(tmp_path / 'a.png')
    saved, _ = pet_icon.import_icon(src, dest_dir=str(out_dir))
    assert pet_icon.delete_icon(saved) is True
    assert not os.path.exists(saved)
