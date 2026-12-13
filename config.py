"""配置模块：集中管理路径与资源发现。

职责：
- 定义项目目录、数据库、资源目录路径
- 自动发现 assets/ 里的桌宠图标（换图只需替换该目录下的图片）
- 管理「当前用哪一个头像」：assets/ 根目录的默认图 与 用户上传（assets/user）
"""
import json
import os
import sys

FROZEN = bool(getattr(sys, 'frozen', False))
RESOURCE_DIR = (os.path.join(os.path.dirname(sys.executable), '_internal')
                if FROZEN else os.path.dirname(os.path.abspath(__file__)))
if FROZEN:
    RESOURCE_DIR = getattr(sys, '_MEIPASS', RESOURCE_DIR)
if FROZEN:
    if os.name == 'nt':
        data_root = os.environ.get('LOCALAPPDATA', os.path.expanduser('~'))
    else:
        data_root = os.path.join(os.path.expanduser('~'), 'Library',
                                 'Application Support')
    BASE_DIR = os.path.join(data_root, 'KeyboardPet')
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(RESOURCE_DIR, 'assets')

# 用户上传的头像：是用户自己的照片，含个人信息，不入库（见 .gitignore）
USER_ICONS_DIR = os.path.join(BASE_DIR, 'assets', 'user') if FROZEN else os.path.join(
    ASSETS_DIR, 'user')
# 记住上次选了哪个头像、上次从哪个目录选图（存相对 BASE_DIR 的路径，
# 整个目录搬走也不失效）
ICON_STATE_PATH = os.path.join(BASE_DIR, 'icon_state.json')

DB_PATH = os.path.join(BASE_DIR, 'keyboard_stats.db')

# 桌宠显示高度（像素）。人物图标宽度按宽高比自适应；
# 无透明通道的图标按正方形圆角兜底处理。
PET_HEIGHT = 160

# 支持的图片后缀
_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.bmp'}

_CLACK_ICONS = (
    ('black.png', '黑猫'),
    ('siamese.png', '暹罗猫'),
    ('huangzongzi.png', '黄粽子'),
    ('wangcai.png', '旺财'),
    ('tuxedo.png', '奶牛猫'),
    ('ragdoll.png', '布偶猫'),
    ('bengal.png', '豹猫'),
    ('lihua.png', '狸花猫'),
)


def _clack_icon_choices():
    folder = os.path.join(ASSETS_DIR, 'clack-clack')
    choices = [(label, os.path.join(folder, name)) for name, label in _CLACK_ICONS]
    return [(label, path) for label, path in choices if os.path.isfile(path)]


def find_icon():
    """自动在 assets/ 里找一张可用图片作为桌宠图标。

    优先选择带透明通道的 PNG（人物轮廓最适合做桌宠）；
    找不到透明图时回退到任意第一张图片。找不到任何图片返回 None。
    好处：用户直接替换 assets/ 里的图片即可生效，无需改代码、无需改配置。
    """
    if not os.path.isdir(ASSETS_DIR):
        return None
    names = sorted(os.listdir(ASSETS_DIR))
    # 第一轮：优先带透明通道的 PNG
    for name in names:
        if os.path.splitext(name)[1].lower() != '.png':
            continue
        path = os.path.join(ASSETS_DIR, name)
        try:
            from PIL import Image
            with Image.open(path) as im:
                if im.mode in ('RGBA', 'LA') or \
                        (im.mode == 'P' and 'transparency' in im.info):
                    return path
        except Exception:
            continue
    # 第二轮：回退到任意第一张图片
    for name in names:
        if os.path.splitext(name)[1].lower() in _IMAGE_EXTS:
            return os.path.join(ASSETS_DIR, name)
    return None


def _scan(dir_path):
    """按文件名排序返回目录下的图片绝对路径（目录不存在返回空表）。"""
    if not os.path.isdir(dir_path):
        return []
    out = []
    for name in sorted(os.listdir(dir_path)):
        if os.path.splitext(name)[1].lower() not in _IMAGE_EXTS:
            continue
        path = os.path.join(dir_path, name)
        if os.path.isfile(path):
            out.append(path)
    return out


def _icon_label(path):
    """给头像起个显示名：用户上传的带前缀，其余都算默认图。"""
    if os.path.dirname(path) == USER_ICONS_DIR:
        stem = os.path.splitext(os.path.basename(path))[0]
        return f'我的头像（{stem}）'
    return '默认头像'


def list_icon_choices():
    """依次列出仓库猫头像、本机默认图和用户上传头像。"""
    choices = _clack_icon_choices()
    default = find_icon()
    if default:
        choices.append((_icon_label(default), default))
    for path in _scan(USER_ICONS_DIR):
        if path != default:
            choices.append((_icon_label(path), path))
    return choices


def _read_state():
    """读状态文件；缺失/损坏/格式不对都当没记录过。"""
    try:
        with open(ICON_STATE_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_state(**updates):
    """合并写状态文件。失败只返回 False，不影响本次操作。"""
    data = _read_state()
    data.update(updates)
    try:
        with open(ICON_STATE_PATH, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception:
        return False


def current_icon_path():
    """当前该显示哪张图。

    顺序：记住的头像 → 黑猫 → 其他仓库猫 → assets/ 根目录本机头像
    → 第一张用户上传的头像。都没有才返回 None。
    """
    rel = _read_state().get('icon') or ''
    if rel:
        path = os.path.join(BASE_DIR, rel.replace('/', os.sep))
        if os.path.isfile(path):
            return path
    cats = _clack_icon_choices()
    if cats:
        black = next((path for label, path in cats if label == '黑猫'), None)
        return black or cats[0][1]
    found = find_icon()
    if found:
        return found
    uploaded = _scan(USER_ICONS_DIR)
    return uploaded[0] if uploaded else None


def set_current_icon(path):
    """记住选择并更新 PET_ICON。

    写盘失败不影响本次切换（图已经换了，只是下次启动会回到上一张），
    由调用方决定要不要提示，所以这里只返回布尔值、不抛异常。
    """
    global PET_ICON
    PET_ICON = path
    rel = None
    if path:
        try:
            rel = os.path.relpath(path, BASE_DIR)
        except ValueError:
            # Windows 安装目录和用户数据目录可以位于不同盘符。
            rel = os.path.abspath(path)
        rel = rel.replace(os.sep, '/')
    return _write_state(icon=rel)


def pictures_dir():
    """系统的「图片」库位置。

    Windows 上这个目录可能被 OneDrive 重定向，所以走系统接口问一遍，
    拿不到再退回 ~/Pictures。选图对话框从这个目录起步，比从「文档」
    开始少走好几层点击。
    """
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_MYPICTURES = 39
        if ctypes.windll.shell32.SHGetFolderPathW(None, 39, None, 0, buf) == 0:
            if buf.value and os.path.isdir(buf.value):
                return buf.value
    except Exception:
        pass
    cand = os.path.join(os.path.expanduser('~'), 'Pictures')
    if os.path.isdir(cand):
        return cand
    return os.path.expanduser('~')


def pick_start_dir():
    """选图对话框从哪儿开始：上次选图的目录 → 系统的「图片」库。"""
    last = _read_state().get('pick_dir') or ''
    if last and os.path.isdir(last):
        return last
    return pictures_dir()


def remember_pick_dir(path):
    """记住这次选图的目录（传文件路径或目录路径都认）。"""
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if folder and os.path.isdir(folder):
        _write_state(pick_dir=folder)


PET_ICON = current_icon_path()
