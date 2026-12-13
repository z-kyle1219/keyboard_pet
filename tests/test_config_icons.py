"""头像选择与选图目录的测试（临时目录，不碰真实 assets/）。

关键行为：默认图与上传能并列列出、显示名可读、记住的选择失效时能优雅回退
（用户删掉图片或换了机器，不该让桌宠起不来），以及选图对话框从「上次目录 /
系统图片库」起步而不是「文档」。
"""
import json

import pytest
from PIL import Image

import config


def _png(path, alpha=True):
    mode = 'RGBA' if alpha else 'RGB'
    Image.new(mode, (20, 20), (255, 0, 0, 255) if alpha else (255, 0, 0)).save(path)
    return str(path)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """把资源目录与状态文件都指到临时目录。"""
    assets = tmp_path / 'assets'
    user = assets / 'user'
    user.mkdir(parents=True)
    monkeypatch.setattr(config, 'ASSETS_DIR', str(assets))
    monkeypatch.setattr(config, 'USER_ICONS_DIR', str(user))
    monkeypatch.setattr(config, 'ICON_STATE_PATH', str(tmp_path / 'icon_state.json'))
    return assets, user


def test_lists_default_then_user_icons(dirs):
    assets, user = dirs
    _png(assets / 'me.png')
    _png(user / 'user_20261213_201500.png')
    labels = [label for label, _ in config.list_icon_choices()]
    assert labels == ['默认头像', '我的头像（user_20261213_201500）']


def test_lists_shipped_cat_presets(dirs):
    """仓库内置猫图排在用户本地图之前。"""
    assets, _ = dirs
    cats = assets / 'clack-clack'
    cats.mkdir()
    _png(cats / 'black.png')
    assert config.list_icon_choices()[0] == ('黑猫', str(cats / 'black.png'))


def test_black_cat_is_first_run_default(dirs):
    assets, _ = dirs
    cats = assets / 'clack-clack'
    cats.mkdir()
    black = _png(cats / 'black.png')
    _png(cats / 'siamese.png')
    assert config.current_icon_path() == black


def test_saved_icon_selection_overrides_black_default(dirs):
    assets, _ = dirs
    cats = assets / 'clack-clack'
    cats.mkdir()
    _png(cats / 'black.png')
    selected = _png(cats / 'siamese.png')
    config.set_current_icon(selected)
    assert config.current_icon_path() == selected


def test_no_icons_returns_empty_choices(dirs):
    assert config.list_icon_choices() == []


def test_user_icons_sorted_by_name(dirs):
    _, user = dirs
    _png(user / 'b.png')
    _png(user / 'a.png')
    names = [label for label, _ in config.list_icon_choices()]
    assert names == ['我的头像（a）', '我的头像（b）']


def test_state_file_wins_when_file_exists(dirs):
    assets, _ = dirs
    p = _png(assets / 'me.png')
    config.set_current_icon(p)
    assert config.current_icon_path() == p


def test_missing_state_target_falls_back(dirs):
    """记住的图被删了，不能返回一个不存在的路径。"""
    assets, _ = dirs
    fallback = _png(assets / 'me.png')
    with open(config.ICON_STATE_PATH, 'w', encoding='utf-8') as f:
        json.dump({'icon': 'assets/gone.png'}, f)
    assert config.current_icon_path() == fallback


def test_broken_state_file_is_ignored(dirs):
    assets, _ = dirs
    fallback = _png(assets / 'me.png')
    with open(config.ICON_STATE_PATH, 'w', encoding='utf-8') as f:
        f.write('{ this is not json')
    assert config.current_icon_path() == fallback


def test_state_file_not_a_dict_is_ignored(dirs):
    """状态文件被人手改成数组/字符串时也不能崩。"""
    assets, _ = dirs
    fallback = _png(assets / 'me.png')
    with open(config.ICON_STATE_PATH, 'w', encoding='utf-8') as f:
        json.dump(['assets/me.png'], f)
    assert config.current_icon_path() == fallback


def test_falls_back_to_uploaded_when_assets_root_empty(dirs):
    _, user = dirs
    p = _png(user / 'only.png')
    assert config.current_icon_path() == p


def test_set_icon_updates_module_and_disk(dirs, monkeypatch):
    assets, _ = dirs
    monkeypatch.setattr(config, 'PET_ICON', None)
    p = _png(assets / 'me.png')
    assert config.set_current_icon(p) is True
    assert config.PET_ICON == p
    with open(config.ICON_STATE_PATH, encoding='utf-8') as f:
        assert json.load(f)['icon'].replace('\\', '/').endswith('assets/me.png')


def test_set_icon_across_drives_round_trips(dirs, monkeypatch):
    assets, _ = dirs
    selected = _png(assets / 'me.png')
    monkeypatch.setattr(config, 'PET_ICON', None)

    def cross_drive_relpath(path, start):
        raise ValueError('different drives')

    with monkeypatch.context() as paths:
        paths.setattr(config.os.path, 'relpath', cross_drive_relpath)
        assert config.set_current_icon(selected)
    assert config.current_icon_path() == selected


def test_set_icon_keeps_pick_dir(dirs, monkeypatch):
    """换头像不能把「上次选图目录」冲掉（两个键写同一个文件）。"""
    assets, _ = dirs
    monkeypatch.setattr(config, 'PET_ICON', None)
    config.remember_pick_dir(str(assets))
    config.set_current_icon(_png(assets / 'me.png'))
    with open(config.ICON_STATE_PATH, encoding='utf-8') as f:
        data = json.load(f)
    assert data['pick_dir'] == str(assets)
    assert data['icon']


def test_no_icons_at_all_returns_none(dirs):
    assert config.current_icon_path() is None


# ---------------------------------------------------------------- 选图目录
def test_remember_pick_dir_accepts_file_path(dirs):
    """传进来的通常是选中的文件，要记它的目录。"""
    assets, user = dirs
    _png(user / 'a.png')
    config.remember_pick_dir(str(user / 'a.png'))
    assert config.pick_start_dir() == str(user)


def test_pick_start_dir_prefers_last_used(dirs, monkeypatch):
    assets, user = dirs
    monkeypatch.setattr(config, 'pictures_dir', lambda: str(assets))
    config.remember_pick_dir(str(user))
    assert config.pick_start_dir() == str(user)


def test_pick_start_dir_ignores_vanished_dir(dirs, monkeypatch, tmp_path):
    """上次的目录被删了，退回图片库，不能把对话框指到不存在的路径。"""
    assets, _ = dirs
    pics = tmp_path / 'pics'
    pics.mkdir()
    monkeypatch.setattr(config, 'pictures_dir', lambda: str(pics))
    config.remember_pick_dir(str(assets / 'user'))
    import shutil
    shutil.rmtree(str(assets))
    assert config.pick_start_dir() == str(pics)


def test_pick_start_dir_defaults_to_pictures(dirs, monkeypatch):
    assets, _ = dirs
    monkeypatch.setattr(config, 'pictures_dir', lambda: str(assets))
    assert config.pick_start_dir() == str(assets)
