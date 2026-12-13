"""磁盘体检（只读）：找出 C 盘里的大块占用，并说清「这是什么」。

设计红线（用户定稿 2026-10-30）：
- **只读**：本模块只做 os.scandir / stat / getsize，绝不删除、移动、改名。
  删除权永远在用户手里，我们只负责把话说清楚。
- **不确定就说不确定**：路径不在规则表里就不给结论，绝不猜。
- **每条结论带依据**：`evidence` 是给人看的，不是装饰——用户凭它判断。
- **扫描有时间预算**：宁可少扫几项，也不能让界面卡住。

三层识别（不是拍脑袋，是分层兜底）：

    L1 已知位置  —— 环境变量 + SHGetKnownFolderPath
                    跨用户名、跨机器、还能正确处理 OneDrive 重定向
    L2 名字模式  —— node_modules / __pycache__ / *.vhdx
                    这些名字在任何一台电脑上都一样，泛化能力最强
    L3 内容特征  —— 看同级有什么文件，判断「这是项目还是残骸」
                    孤儿判定：目录还在，主人没了

为什么不硬编码路径表：给别人用的时候用户名、盘符、OneDrive 都可能不一样，
硬编码的路径指向一个不存在的目录，功能就废了。所以路径表只做最后的兜底。
"""
import ctypes
import datetime
import json
import os
import shutil
import time
import uuid
from ctypes import wintypes

# ---------- 扫描参数 ----------
DEFAULT_BUDGET = 40.0              # 整体扫描预算（秒）
ITEM_BUDGET = 15.0                # 单项计量上限：uv/Docker 这类目录能吃掉几十秒
DEPTH_LIMIT = 5                    # 模式扫描最大深度
SYSTEM_ITEM_BUDGET = 6.0           # 系统目录单项上限：实测 <1s，留足余量给慢机器
BIG_FILE_THRESHOLD = 500 * 1024 * 1024   # 大文件门槛（500MB）
BIG_FILE_LIMIT = 30                # 大文件最多列几项
# 盘面盘点（覆盖率核算）：只量「还没被任何规则点到」的顶层区域。
# 独立于主预算——主预算已经花在明细上，覆盖率是另一件事，混在一起会让
# 两者都完成不了。
# 40 秒看着大，其实只对用户目录生效：实测跳过已单列的 uv 之后，
# 整棵 Users 走完 37.7 秒 / 86.0 GB。给不够就会留下「没量完」的悬案，
# 而覆盖率的全部意义就是不留悬案。
COVERAGE_BUDGET = 45.0             # 盘面盘点总预算（秒）
COVERAGE_ITEM_BUDGET = 40.0        # 单个顶层区域上限

# ---------- 分片计量 ----------
# 一个目录几万个小文件，单项预算走不完，报出来的数字就成了「走到哪儿算
# 哪儿」——实测同一个 uv 目录两次报 36.2G 和 42.4G，用户不知道该信哪个。
# 切成片之后，每一片要么数全（数字确定、可缓存）要么明确标成没数完，
# 下一次只补没数完的片，几轮之后自然收敛到真值。
SHARD_BUDGET = 6.0          # 单个分片的时间上限
# 第一层切开还不够。实测 uv 缓存下有个 archive-v0 装着 229 万个文件，
# 它自己就是一个数不完的黑洞，永远写不进缓存、每次都从头数。所以对这种
# 「第一层条目特别多」的分片再往下切一层，切到能数完的粒度。
SHARD_SPLIT_AT = 200        # 第一层条目超过这个数，就再切一层
# 层数要够深：uv 的 L1 路径下只有 1 个 cache 目录，cache 下 12 个，
# 真正的大户在第三层（archive-v0 装着 229 万个文件）。只看第一层条目数
# 会一路漏过去，所以还得靠「数不完就切」兜住。
SHARD_MAX_DEPTH = 2         # 最多再往下切两层
SHARD_MAX_AGE = 7 * 86400   # 分片缓存时间兜底：目录 mtime 看不到深层文件的变动
# mtime 不能拿浮点数比相等：刚写过的文件，scandir 枚举到的 mtime 和紧接着
# stat 出来的能差一两毫秒（延迟写回）。精确比较会让缓存莫名其妙失效。
# 1 秒的容差远小于「内容真的变了」的时间尺度，漏判风险可以忽略。
SHARD_MTIME_TOLERANCE = 1.0
SHARD_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'shard_cache.json')

# ---------- 结果缓存 ----------
# 缓存的问题从来不是「旧」，是「旧而你不知道」。
# 所以判据不看时间，看剩余空间：盘上没进没出，上次的结论就还成立。
# 读一次剩余空间是微秒级，扫一遍是十几秒——用前者给后者做脏检查。
CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'disk_cache.json')
CACHE_MAX_AGE = 6 * 3600            # 时间兜底：慢慢涨的东西会绕过空间判据
# 差 1GB 以内算没变。再小就没意义了：NTFS 的日志、索引、Defender 活动
# 会让剩余空间在几百 MB 内持续微动，阈值设太小等于每次都判脏，缓存白做。
CACHE_FREE_TOLERANCE = 1024 ** 3
CACHE_REASON_TEXT = {
    'missing': '还没有扫描记录',
    'space_changed': '剩余空间有变化',
    'expired': '距上次扫描太久',
    'fresh': '剩余空间没动',
}

FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
# 网盘「仅在线」占位文件：逻辑上有大小，内容其实不在本地盘上。
# Offline | RecallOnOpen | RecallOnDataAccess 三个位任一命中即算。
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_ATTRIBUTES = (FILE_ATTRIBUTE_OFFLINE
                    | FILE_ATTRIBUTE_RECALL_ON_OPEN
                    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)

# 这些目录体量巨大且无分析价值（或会拖死扫描），一律不深入。
# AppData / 微信 / OneDrive 里的重点位置已经由 L1 规则表单独报了，
# 这里再进去遍历只会白耗时间预算，还可能把同一块体积重复算两次。
_PRUNE_DIRS = {
    'winsxs', 'assembly', 'driverstore', 'servicing',
    '$recycle.bin', 'system volume information',
    'installer', 'softwaredistribution',
    'appdata', 'application data', 'local settings',
    'wechat files', 'xwechat_files', 'tencent files',
    'onedrive', '$recycle.bin',
    'node_modules', '__pycache__', '.git', '.venv', 'venv',
    'site-packages', '.cache',
}


# ============================================================
# 小工具
# ============================================================
def format_size(n):
    """字节数转人话：0 B / 12.3 KB / 8.2 GB。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return '-'
    if n <= 0:
        return '0 B'
    units = ('B', 'KB', 'MB', 'GB', 'TB')
    value = float(n)
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024
        idx += 1
    if idx == 0:
        return f'{int(value)} B'
    return f'{value:.1f} {units[idx]}'


def human_age(seconds):
    """秒数转「3 天前」这种人话。"""
    if seconds is None:
        return '-'
    days = seconds / 86400.0
    if days >= 365:
        return f'{days / 365:.1f} 年前'
    if days >= 1:
        return f'{int(days)} 天前'
    hours = seconds / 3600.0
    if hours >= 1:
        return f'{int(hours)} 小时前'
    return f'{int(seconds / 60)} 分钟前'


def _expired(deadline):
    return deadline is not None and time.monotonic() > deadline


def _norm_path(path):
    """路径比较前的规范化。

    `os.scandir('C:/')` 返回 `C:/Windows`（正斜杠），而环境变量和
    SHGetKnownFolderPath 给的是 `C:\\Windows`（反斜杠）。直接比字符串永远
    不等——后果是系统目录既被重复计量、又被重复加进合计，盘面加起来
    超过盘容量。normcase 在 Windows 上同时做分隔符统一和转小写。
    """
    try:
        return os.path.normcase(os.path.normpath(path))
    except (TypeError, ValueError):
        return (path or '').lower()


def _is_reparse_stat(st):
    """目录联接 / 符号链接（Docker、OneDrive 常用）。跟着进去会重复计数。"""
    return bool(getattr(st, 'st_file_attributes', 0)
                & FILE_ATTRIBUTE_REPARSE_POINT)


def _is_dir_stat(st):
    return bool(getattr(st, 'st_file_attributes', 0)
                & FILE_ATTRIBUTE_DIRECTORY)


def _is_cloud_stat(st):
    """网盘「仅在线」占位文件：报得出大小，内容却不在本机。

    不单独拎出来的话，一个全是云占位文件的目录会被算成几十 G 本地占用，
    用户照着去删，删掉的是云端的副本（别的设备会一起消失）。
    """
    return bool(getattr(st, 'st_file_attributes', 0) & CLOUD_ATTRIBUTES)


def _on_drive(path, root):
    """这个路径是不是就落在被体检的那个盘上。

    必须有这一关：Known Folder 解析出来的路径可能已经被重定向到别的盘
    （典型是微信「文件管理」改到 D 盘后，文档目录下的 WeChat Files 成了
    D 盘的东西）。不判就直接算进 C 盘体积，用户会照着错误的方向删。
    """
    try:
        here = os.path.splitdrive(os.path.abspath(path))[0]
        want = os.path.splitdrive(os.path.abspath(root))[0]
    except (ValueError, OSError):
        return True                 # 判不出来就按本盘算，宁可多报不漏报
    return not want or here.lower() == want.lower()


# ============================================================
# 判断线索（B/C 级专用：把「你自己判断」换成用户答得出的问题）
# ============================================================
# 普通用户认不出 ext4.vhdx 是什么，也认不出 .pth 和 .ckpt 的区别，
# 但他一定答得出「我最近还用不用它」。所以 C 级不该问「这是什么文件」，
# 该给两个他自己就知道答案的事实：多久没动过、现在有没有程序占着。
#
# B 级也一起给：「删了要重建」的判据同样是「还用不用」，而且盘上最大的
# 那一块 .vhdx 正是 B 级——漏掉它，这套线索就等于没用。
JUDGE_LEVELS = ('B', 'C')

BUSY_TEXT = {
    'busy': '现在有程序正占着它——要用它，得先关掉那个程序',
    'free': '当前没有程序占用它',
    'cloud': '这是网盘「仅在线」文件，本地没有实体，删的是云端的',
    'gone': '扫描这会儿它已经不在了（可能刚被删掉）',
    # 'unknown' 故意不给文案：分不清就说不知道，不编一句像模像样的话
}

# 兜底大文件连类型都说不出来，按后缀粗分一层，比只写「一个大文件」有用。
# 认不出就返回 None，让上层老实说「说不出用途」。
_KIND_BY_EXT = {
    '.mkv': '视频', '.mp4': '视频', '.avi': '视频', '.mov': '视频',
    '.wmv': '视频', '.flv': '视频',
    '.zip': '压缩包', '.7z': '压缩包', '.rar': '压缩包', '.tar': '压缩包',
    '.gz': '压缩包',
    '.bin': '二进制数据', '.dat': '数据', '.bak': '备份', '.old': '备份',
    '.db': '数据库', '.sqlite': '数据库', '.mdb': '数据库',
    '.log': '日志', '.etl': '日志', '.dmp': '崩溃转储',
    '.pak': '游戏资源', '.vpk': '游戏资源', '.bundle': '游戏资源',
    '.img': '磁盘镜像', '.qcow2': '虚拟机磁盘',
    '.gguf': 'AI 模型', '.onnx': 'AI 模型', '.pt': 'AI 模型',
    '.pdf': 'PDF 文档', '.psd': '设计稿', '.ai': '设计稿',
    '.blend': '3D 工程', '.fbx': '3D 资源',
}


def _busy_state(path, st=None):
    """这个文件现在能不能动：busy / free / unknown / cloud / gone。

    只读红线的边界就在这里：借 O_RDWR 打开一次，只为问操作系统一句
    「有人拿着吗」，拿到答案立刻关闭——不写一个字节，不改内容，
    也不改修改时间。

    为什么不用 Restart Manager：它要起 COM 会话、要展开目录，秒级开销
    换来的信息（到底是哪个进程）用户其实用不上。他要知道的只有
    「现在动它会不会出事」，一句「有程序占着」就够他停手了。

    为什么不是一个布尔值：
        共享冲突（WinError 32）→ busy，有进程正占着，此刻动它必然失败
        能打开                → free，当前没有进程独占
        拒绝访问（WinError 5）→ unknown，可能只是只读属性，也可能被占用，
                                错误码分不开这两种原因，就不猜
    还有一个坚决不探的情形：网盘「仅在线」文件一打开就会触发下载，
    为了判断能不能删先拉几十 GB 回本地，比不判断糟得多。所以先看属性。
    """
    if st is not None and _is_cloud_stat(st):
        return 'cloud'
    try:
        if os.path.isdir(path):
            return 'unknown'        # 目录没有「被占用」这个概念，不假装有
        os.close(os.open(path, os.O_RDWR))
        return 'free'
    except OSError as exc:
        if getattr(exc, 'winerror', None) == 32:
            return 'busy'
        if not os.path.exists(path):
            return 'gone'           # 扫描过程中被删了，这本身就是信息
        return 'unknown'


def _guess_kind(name):
    """按后缀粗分类；猜不出返回 None。"""
    ext = os.path.splitext(name or '')[1].lower()
    return _KIND_BY_EXT.get(ext)


def _recent_mtime(path, max_depth=2, max_entries=2000):
    """浅扫目录，找里面最新被改动过的文件的 mtime。

    为什么不看目录自己的 mtime：`AppData\\Local\\Packages` 的 mtime 天天在变
    （别的应用不停在往里加子目录），据此说「它两小时前刚动过」会把用户
    吓住；反过来一个装满旧文件的项目目录，只要没人增删子项，mtime 就永远
    停在很久以前。目录节点的 mtime 只回答「最近有没有人往里加/删东西」，
    不回答「里面的东西还在不在用」——而后者才是用户要的答案。

    为什么不全递归：uv 缓存这种目录能装几十万文件，全扫会把预算吃光，
    而这一步只是为了回答一个问题。深两层、最多看 2000 个条目足够——
    越靠近根的文件越能说明这个目录最近有没有人碰。
    """
    newest = None
    seen = 0
    stack = [(path, 0)]
    while stack and seen < max_entries:
        cur, depth = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for entry in it:
                seen += 1
                if seen >= max_entries:
                    break
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if _is_reparse_stat(st):
                    continue
                if _is_dir_stat(st):
                    if depth < max_depth:
                        stack.append((entry.path, depth + 1))
                    continue
                if _is_cloud_stat(st):
                    continue        # 云占位文件的时间戳不代表本地在用
                if newest is None or st.st_mtime > newest:
                    newest = st.st_mtime
    return newest


def _judge_clues(path, st=None):
    """B/C 级的判断线索：两个用户一定答得出的事实。

    不给「这是什么」的鉴定结论——那需要认识文件格式，普通用户做不到。
    给的是「多久没动过」和「有没有程序占着」，用户凭这两条就能回答
    「我还用不用它」这个他本来就知道答案的问题。

    目录给两个时间，短的比长的有用：
        目录最后增删于 X  —— 最近有没有人往里加过东西
        里面最新改动也在 X —— 里面的东西到底还在不在动
    两个都旧，基本就可以下决心；一新一旧，说明里面还有活物，别动。
    """
    info = st
    if info is None:
        try:
            info = os.stat(path)
        except OSError:
            return []
    try:
        mtime = info.st_mtime
    except AttributeError:
        return []

    clues = []
    if os.path.isdir(path):
        clues.append('目录最后增删于 ' + human_age(time.time() - mtime))
        recent = _recent_mtime(path)
        if recent is not None:
            clues.append('里面最新改动的文件也在 '
                         + human_age(time.time() - recent))
    else:
        clues.append('最后修改于 ' + human_age(time.time() - mtime))
    text = BUSY_TEXT.get(_busy_state(path, st))
    if text:
        clues.append(text)
    return clues


# ============================================================
# L1：已知位置（环境变量 + Known Folder，跨机器可用）
# ============================================================
class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', wintypes.DWORD),
        ('Data2', wintypes.WORD),
        ('Data3', wintypes.WORD),
        ('Data4', ctypes.c_ubyte * 8),
    ]


# 微软文档里的 Known Folder GUID。走这个 API 而不是拼 C:\Users\你\...，
# 是因为用户开了 OneDrive 备份后「文档/下载」会被重定向到别的路径，
# 拼字符串必然指向一个空目录。
_KNOWN_FOLDERS = {
    'documents': 'FDD39AD0-238F-46AF-ADB4-6C85480369C7',
    'downloads': '374DE290-123F-4565-9164-39C4925E467B',
    'desktop': 'B4BFCC3A-DB2C-424C-B029-7FE99A87C641',
    'localappdata': 'F1B32785-6FBA-4FCF-9D55-7B8E7F157091',
    'profile': '5E6C858F-0E22-4760-9AFE-EA3317B67173',
}

_KF_CACHE = {}


def known_folder(name):
    """取系统「已知文件夹」真实路径；失败返回 None（调用方走兜底）。"""
    if name in _KF_CACHE:
        return _KF_CACHE[name]
    path = None
    if os.name == 'nt':
        try:
            raw = uuid.UUID(_KNOWN_FOLDERS[name]).bytes_le
            guid = _GUID()
            ctypes.memmove(ctypes.byref(guid), raw, 16)
            out = ctypes.c_wchar_p()
            proc = ctypes.windll.shell32.SHGetKnownFolderPath
            proc.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD,
                             wintypes.HANDLE,
                             ctypes.POINTER(ctypes.c_wchar_p)]
            proc.restype = ctypes.c_long
            hr = proc(ctypes.byref(guid), 0, None, ctypes.byref(out))
            if hr == 0 and out.value:
                path = out.value
                ctypes.windll.ole32.CoTaskMemFree(
                    ctypes.cast(out, ctypes.c_void_p))
        except Exception:
            path = None
    _KF_CACHE[name] = path
    return path


def _resolve(hint, root='C:/'):
    """把规则里的「位置提示」解析成真实路径。

    root 只给 'rootjoin' 用：回收站这类目录位于「被体检的那个盘的根」下，
    写死 C: 会让换盘扫描时指向错误的盘。
    """
    try:
        kind = hint[0]
        if kind == 'rootjoin':
            return os.path.join(root, hint[1])
        if kind == 'env':
            return os.environ.get(hint[1]) or None
        if kind == 'envjoin':
            base = os.environ.get(hint[1])
            return os.path.join(base, hint[2]) if base else None
        if kind == 'windir':
            return os.path.join(
                os.environ.get('WINDIR', r'C:\Windows'), hint[1])
        if kind == 'known':
            return known_folder(hint[1])
        if kind == 'knownjoin':
            base = known_folder(hint[1])
            return os.path.join(base, hint[2]) if base else None
        if kind == 'home':
            return os.path.join(os.path.expanduser('~'), hint[1])
        if kind == 'literal':
            return hint[1]
    except Exception:
        return None
    return None


# ============================================================
# 规则表
# ============================================================
# 每一级说的是「删了会怎样」，不是「能不能删」：
#   A 随时可删   —— 删了系统/软件自己会重建
#   B 删了要重建 —— 能删，但要等它重新下载/编译一会儿
#   C 看线索定   —— 我们给不出结论，但给得出「多久没动 + 谁占着」；
#                    用户凭这两条回答「还用不用」，不需要认识文件格式
#   D 只能搬或关 —— 删了会出事，正确出路是迁走或关掉那个功能
#   E 动不得     —— 系统本体和已装软件，删不能删、搬也搬不走，只报体积
#
# D 和 E 的区别不是程度，是性质：D 还有出路（搬/关），E 根本没有出路。
# 混在一起会让人以为「Windows 也能搬到 D 盘」。
#
# 等级之外再挂一个 action：用户读完「这是什么」之后，下一步到底该做什么。
# 缺省按等级推，个别条目（微信、休眠文件）由规则表自己指定。
ACTION_BY_LEVEL = {'A': 'clean', 'B': 'clean', 'C': 'judge', 'D': 'move',
                   'E': 'keep'}
ACTION_TEXT = {
    'clean': '清（系统或软件会自己重建）',
    'move': '搬到别的盘（不是删）',
    'disable': '关掉那个功能（随时能开回来）',
    'keep': '不用管',
    'judge': '看下面的线索再定',
}

# ------------------------------------------------------------
# 排序口径：先按「敢不敢动」，同档再按体积
# ------------------------------------------------------------
# 这张表是给「盘红了、想马上腾出地方」的人看的，所以第一行必须是
# 他现在就能动手、动完还不用操心的东西。
LEVEL_ORDER = ('A', 'B', 'C', 'D', 'E')
_LEVEL_RANK = {level: rank for rank, level in enumerate(LEVEL_ORDER)}


def sort_items(items):
    """按动手顺序排明细：A 在前、E 在后，同档大的先看。

    为什么不整体按体积倒序：那样最靠前的两行会是 pagefile.sys（28G，
    D 级只能搬）和 Windows 本体（35G，E 级动不得）——用户打开第一眼
    看到的东西，恰恰是他动不了的。列表的读法应该是「从上往下，一条比
    一条难处理」，而不是「一条比一条大」。

    同档内仍按体积倒序：既然都能删，先删大的效率最高。

    没量到体积（size=None）的排在本档最后，但不会跨档——「没量到 ≠ 0」，
    它不能因为拿不到数字就被挤到别的等级里去。
    """
    return sorted(items, key=lambda x: (
        _LEVEL_RANK.get(x.get('level'), len(LEVEL_ORDER)),
        -(x.get('size') or 0),
    ))


# ------------------------------------------------------------
# 同类合并：同一条规则命中太多次时，并成一行
# ------------------------------------------------------------
# node_modules / dist / build 这些规则是按目录名命中的，盘上项目一多就
# 命中几十次。实测一次扫描里 21 条 B 级有 20 条是 node_modules，多数只有
# 几十 KB——它们占满列表却几乎没有可回收空间，真正的大户被挤到屏幕外。
MERGE_MIN_COUNT = 3           # 少于 3 条不并：两三条并列还看得过来
MERGE_SHOW_PATHS = 5          # 合并行详情里最多列几条具体路径
MERGE_CLUE_FROM_HEAD = True   # 线索只给最大的一处，并注明来源


def merge_similar(items, min_count=MERGE_MIN_COUNT):
    """把同一条规则命中太多次的条目并成一行。

    只并 B/C 级，理由各不相同：
    - A 级不并：A 级每条都要用户逐个动手，并起来就没法一条条点了；
    - D/E 级不并：本来只有三五条，没有噪音问题；
    - L1 点名条目（source='known'）不并：它们天生唯一，同一个标签出现
      两次说明两个路径都被算进来了，那本身就该被看见。

    合并只改展示、不改总量：合并行 size 是各条之和，by_level 与
    group_bytes 的求和结果和合并前完全一致。

    返回 (合并后的条目, 被并掉的路径)。那些路径必须交回调用方——盘面
    盘点靠 items 判断「谁已单列」，路径一消失它就会把同一块空间再量
    一遍，盘面合计立刻超过盘容量。
    """
    buckets = {}
    kept = []
    for it in items:
        level = it.get('level')
        if (level in JUDGE_LEVELS
                and it.get('source') != 'known'
                and it.get('size') is not None):
            buckets.setdefault((it.get('name'), level), []).append(it)
        else:
            kept.append(it)

    dropped = []
    for (_name, _level), bucket in buckets.items():
        if len(bucket) < min_count:
            kept.extend(bucket)
            continue
        bucket.sort(key=lambda x: x['size'] or 0, reverse=True)
        head = bucket[0]
        total = sum(x['size'] or 0 for x in bucket)

        lines = [f'同类共 {len(bucket)} 处，合计 {format_size(total)}']
        for extra in bucket[:MERGE_SHOW_PATHS]:
            lines.append(f'  {format_size(extra["size"])}  {extra["path"]}')
        hidden = bucket[MERGE_SHOW_PATHS:]
        if hidden:
            lines.append(
                f'  另有 {len(hidden)} 处，合计 '
                f'{format_size(sum(x["size"] or 0 for x in hidden))}，'
                '都是更小的同类')
        if MERGE_CLUE_FROM_HEAD:
            clues = _judge_clues(head['path'])
            if clues:
                lines.append('线索按最大的一处给：')
                lines.extend(clues)

        merged = dict(head)
        merged.update({
            'name': f'{head["name"]} × {len(bucket)}',
            'size': total,
            'advice': (f'这是同一类东西的 {len(bucket)} 处，不是一整个目录；'
                       '要清就点开一处一处清'),
            'evidence': lines,
            'merged_count': len(bucket),
            'merged_paths': [x['path'] for x in bucket],
        })
        kept.append(merged)
        dropped.extend(x['path'] for x in bucket[1:])
    return kept, dropped


# ------------------------------------------------------------
# 归属维度：等级回答「删了会怎样」，归属回答「这是哪一类开销」
# ------------------------------------------------------------
# 两个维度互相独立，都要有：
#   等级 → 决定敢不敢动（A 能删 / E 动不得）
#   归属 → 决定值不值得动（开发环境总共 31G，逐条看是看不出来的）
# 缺了归属，「哪类东西在吃我的盘」这个问题就答不了。
GROUP_TEXT = {
    'system': '系统本体',
    'software': '已装软件',
    'develop': '开发环境',
    'cache': '缓存与临时文件',
    'chat': '聊天与社交',
    'personal': '个人文件',
    'unknown': '未分类',
}
GROUP_ORDER = ('system', 'software', 'develop', 'cache', 'chat',
               'personal', 'unknown')

# 按 label 归类。label 是规则对用户显示的名字，也是稳定标识。
# 测试 test_group_map_covers_all_known_rules 会钉住「新增规则必须归类」，
# 所以改了 label 而忘了同步这里，测试会先红，不会静默掉进「未分类」。
_GROUP_BY_LABEL = {
    'uv 包缓存': 'develop',
    'WSL / 商店应用数据': 'software',
    'JetBrains IDE 数据': 'develop',
    '系统临时文件': 'cache',
    'Windows 更新缓存': 'cache',
    'Windows 旧版本残留': 'system',
    '崩溃转储文件': 'cache',
    '浏览器缓存': 'cache',
    'pip 下载缓存': 'develop',
    'npm 下载缓存': 'develop',
    'conda 包缓存': 'develop',
    '微信 / QQ 聊天文件': 'chat',
    'Docker 数据目录': 'develop',
    '回收站': 'personal',
}


def _group_of(item):
    """一条结果属于哪个归属。认不出就是未分类——不猜。"""
    explicit = item.get('group')
    if explicit:
        return explicit
    source = item.get('source')
    if source == 'known':
        return _GROUP_BY_LABEL.get(item.get('name'), 'unknown')
    if source == 'pattern':
        return 'develop'        # node_modules / target / dist 都是构建产物
    if source == 'rootfile':
        return 'system'         # 休眠 / 页面文件 / 应用交换
    return 'unknown'
KNOWN_RULES = [
    # ---- AppData 常驻大户：排在最前，先量最费时的 ----
    # AppData 是 C 盘最集中的大户堆（实测单 uv 一家就能到 80G+），但它既不在
    # 用户目录的浅层、名字也不固定，靠名字模式永远认不出来，只能点名。
    {
        'label': 'uv 包缓存',
        'hints': [('envjoin', 'LOCALAPPDATA', 'uv')],
        'level': 'B',
        'what': 'uv 的包缓存和下载好的 Python：各版本 wheel、解包产物都留着一份',
        'advice': '可删。先 uv cache clean 清缓存（这步最安全），不用的 Python '
                  '版本用 uv python uninstall 卸掉；治本：环境变量 '
                  'UV_CACHE_DIR 指到别的盘',
        'evidence': ['uv 默认缓存目录（AppData\\Local\\uv）',
                     '文件极多，这一项常常量不完'],
    },
    {
        'label': 'WSL / 商店应用数据',
        'hints': [('envjoin', 'LOCALAPPDATA', 'Packages')],
        'level': 'C',
        'what': '应用商店类程序和 WSL 发行版的数据；WSL 的 ext4.vhdx 通常在里面',
        'advice': '别直接删。WSL 走 wsl --export 导出后再 --import 到别的盘；'
                  '商店程序用系统「应用」里的「移动」按钮',
        'evidence': ['AppData\\Local\\Packages（含虚拟磁盘）'],
    },
    {
        'label': 'JetBrains IDE 数据',
        'hints': [('envjoin', 'LOCALAPPDATA', 'JetBrains')],
        'level': 'B',
        'what': 'JetBrains 系列 IDE 的索引、缓存和旧版本残留',
        'advice': '关掉 IDE 后可以删旧版本号的目录；在用的那个走 IDE 内 '
                  'File → Invalidate Caches',
        'evidence': ['AppData\\Local\\JetBrains'],
    },
    {
        'label': '系统临时文件',
        'hints': [('env', 'TEMP'), ('windir', 'Temp')],
        'level': 'A',
        'older_than_days': 7,
        'what': '程序运行时产生的临时文件，装软件、解压、升级都会往这里丢东西',
        'advice': '这里统计的是 7 天前的部分，可以删，系统会自己重建；'
                  '当天的不要动，可能有程序正在用',
        'evidence': ['系统约定的临时目录（%TEMP%）'],
    },
    {
        'label': 'Windows 更新缓存',
        'hints': [('windir', r'SoftwareDistribution\Download')],
        'level': 'A',
        'what': '已经下载完的系统更新包，装完就没用了',
        'advice': '删了系统需要时会重新下载；动手前建议先停 Windows Update 服务',
        'evidence': ['微软更新分发目录（SoftwareDistribution\\Download）'],
    },
    {
        'label': 'Windows 旧版本残留',
        'hints': [('literal', r'C:\Windows.old'),
                  ('literal', r'C:\$WINDOWS.~BT'),
                  ('literal', r'C:\$WINDOWS.~WS')],
        'level': 'A',
        'what': '系统大版本升级时留下的旧系统备份，用于回滚',
        'advice': '升级满 10 天后系统本来也会自动删；'
                  '最稳的做法是「磁盘清理 → 清理系统文件」',
        'evidence': ['系统升级残留目录'],
    },
    {
        'label': '崩溃转储文件',
        'hints': [('envjoin', 'LOCALAPPDATA', 'CrashDumps'),
                  ('literal', r'C:\Windows\MEMORY.DMP')],
        'level': 'A',
        'what': '程序崩溃时写下的内存快照，只在排查崩溃时有用',
        'advice': '可删，不影响任何程序的正常运行',
        'evidence': ['系统崩溃转储目录'],
    },
    {
        'label': '浏览器缓存',
        'hints': [
            ('envjoin', 'LOCALAPPDATA',
             r'Google\Chrome\User Data\Default\Cache'),
            ('envjoin', 'LOCALAPPDATA',
             r'Microsoft\Edge\User Data\Default\Cache'),
            ('envjoin', 'LOCALAPPDATA',
             r'BraveSoftware\Brave-Browser\User Data\Default\Cache'),
        ],
        'level': 'A',
        'what': '网页的图片、脚本缓存，用来让第二次打开变快',
        'advice': '可删，只会让网页第一次打开慢一点点。'
                  '注意：这只清缓存，不动 Cookie 和浏览历史',
        'evidence': ['主流浏览器默认缓存目录'],
    },
    {
        'label': 'pip 下载缓存',
        'hints': [('envjoin', 'LOCALAPPDATA', r'pip\Cache')],
        'level': 'B',
        'what': 'pip 装过的安装包缓存，删了下次装要重新下载',
        'advice': '可删；下次装同一个包会重新走网络',
        'evidence': ['pip 默认缓存目录'],
    },
    {
        'label': 'npm 下载缓存',
        'hints': [('envjoin', 'LOCALAPPDATA', 'npm-cache'),
                  ('envjoin', 'APPDATA', 'npm-cache')],
        'level': 'B',
        'what': 'npm 下载过的包缓存',
        'advice': '可删；也可以直接 npm cache clean --force',
        'evidence': ['npm 默认缓存目录'],
    },
    {
        'label': 'conda 包缓存',
        'hints': [('home', r'anaconda3\pkgs'),
                  ('home', r'miniconda3\pkgs'),
                  ('home', r'.conda\pkgs')],
        'level': 'B',
        'what': 'conda 装环境时留下的解压产物和下载包',
        'advice': '可删；官方命令 conda clean --all 更稳',
        'evidence': ['conda 默认包缓存目录'],
    },
    {
        'label': '微信 / QQ 聊天文件',
        'hints': [('knownjoin', 'documents', 'WeChat Files'),
                  ('knownjoin', 'documents', 'xwechat_files'),
                  ('knownjoin', 'documents', 'Tencent Files')],
        'level': 'C',
        'action': 'move',
        'what': '聊天记录里的图片、视频、文件——真正的聊天数据库也在这里',
        'advice': '别直接删。正确做法是在软件设置里把存储位置改到 D 盘，'
                  '软件会自己迁移；这里删了聊天记录里的图片就没了',
        'evidence': ['微信 / QQ 默认数据目录'],
    },
    {
        'label': 'Docker 数据目录',
        'hints': [('envjoin', 'LOCALAPPDATA', 'Docker')],
        'level': 'B',
        'action': 'move',
        'what': 'Docker Desktop 的数据，镜像层和容器都在这里',
        'advice': '别手动删。用 Docker Desktop 设置里的「清理磁盘镜像」；'
                  '真正的大头通常是一个 .vhdx（见下方条目）',
        'evidence': ['Docker Desktop 默认数据目录'],
    },
    # ---- 便宜项：1 秒能量完，但一直没进表，等于白丢一块 ----
    {
        'label': '回收站',
        'hints': [('rootjoin', '$Recycle.Bin')],
        'level': 'C',
        'what': '你删掉的东西的暂存区。它不是缓存——系统不会重建里面的内容',
        'advice': '可以清空，但清之前先扫一眼有没有误删想找回的。'
                  '清空后普通手段拿不回来，只能靠数据恢复工具碰运气；'
                  '清空方式：桌面上右键回收站 → 清空回收站',
        'evidence': ['盘根的回收站目录（按用户 SID 分开放）',
                     '里面是用户已主动删除的文件，不是系统垃圾'],
    },
]

# 根目录的系统大块头。
# 这三样常年是 C 盘最大的单块（内存越大、它们越大），却都「不能删、只能搬
# 或关」，所以单独成一组给 D 级；也和模式扫描分开——它们躺在盘根，
# 从用户目录出发的遍历永远扫不到，不单列就等于不存在。
ROOT_SYSTEM_FILES = {
    'hiberfil.sys': {
        'label': '休眠文件（hiberfil.sys）',
        'level': 'D',
        'action': 'disable',
        'what': '休眠镜像：把当前内存整份存到硬盘，供「休眠」和「快速启动」使用',
        'advice': '不能直接删。不用休眠就关掉它——管理员终端执行 '
                  'powercfg /h off，这块空间立刻归还；哪天要用再 powercfg /h on',
        'evidence': ['位于系统盘根的休眠镜像文件',
                     '体积通常等于内存的 40%~75%'],
    },
    'pagefile.sys': {
        'label': '虚拟内存页面文件（pagefile.sys）',
        'level': 'D',
        'action': 'move',
        'what': '内存不够时系统用来顶替的磁盘空间，几乎所有程序都依赖它',
        'advice': '不能删。嫌它占地方可以在「系统属性 → 高级 → 性能 → '
                  '虚拟内存」里迁到别的盘，或按内存大小调小上限',
        'evidence': ['位于系统盘根的页面文件', '大小由系统按内存自动管理'],
    },
    'swapfile.sys': {
        'label': '应用交换文件（swapfile.sys）',
        'level': 'D',
        'action': 'keep',
        'what': '给应用商店类程序用的交换文件，由系统自己管',
        'advice': '几十 MB 量级，不用管；删不掉，也不该删',
        'evidence': ['位于系统盘根的应用交换文件'],
    },
}


# ------------------------------------------------------------
# 系统结构占用（E 级）
# ------------------------------------------------------------
# 这一组不是「可清理项」，是「盘为什么满」的底账。
# 没有它，用户看到「已用 244G，报告只解释了 44G」，剩下 200G 全是黑箱。
#
# 量法上有个必须做的取舍：整层跳过硬链接目录（WinSxS / Installer / assembly
# / DriverStore / servicing / SoftwareDistribution / Temp）。
# 这些目录里同一个文件挂多个名字，目录求和会把体积算成好几倍——实测含它们
# 时 C:\Windows 是 44.8G / 30.4 秒，跳过之后是 10.0G / 0.2 秒。
# 时间上快 150 倍，语义上更接近「真正占了多少盘」。
# 代价要说清：这几个目录**确实还占着一些空间**，只是量不出来，
# 所以 evidence 里必须写明「已排除」，不能让用户以为是精确值。
SYSTEM_SKIP_DIRS = frozenset({
    'winsxs', 'installer', 'assembly', 'driverstore', 'servicing',
    'softwaredistribution', 'temp', 'prefetch',
})

# 盘根下「普通权限一定读不到」的目录。这不是故障，是权限边界，所以说法
# 必须和「没量完」分开：一个叫「需要管理员」，一个叫「没量完」。
# 系统还原点就藏在 System Volume Information 里——它不是文件，遍历也
# 数不出来，只能靠 vssadmin 问系统自己。
ADMIN_ONLY_DIRS = frozenset({
    'system volume information',
    'recovery',
})

# 盘面区域的状态。用户看的就是这四个词，别改着玩。
REGION_STATE_TEXT = {
    'item': '已单列',
    'measured': '已量完',
    'partial': '没量完',
    'denied': '需要管理员',
}

SYSTEM_DIRS = [
    {
        'label': 'Windows 本体（C:\\Windows）',
        'hints': [('env', 'SystemRoot'), ('windir', '')],
        'group': 'system',
        'what': '系统本体：System32、驱动、组件库都在这里，占了 C 盘一大块',
        'advice': '不能删、不能搬。想让它变小只有两条路：系统自带的磁盘清理，'
                  '以及 Dism 清理组件存储（管理员权限，清完不能卸载已装更新）',
        'evidence': ['系统盘上的 Windows 目录',
                     '已排除 WinSxS 等硬链接目录，实际占用略高于此数'],
    },
    {
        'label': '已装软件（Program Files）',
        'hints': [('env', 'ProgramFiles')],
        'group': 'software',
        'what': '64 位程序都装在这里，包括浏览器、Office、各种工具',
        'advice': '不能整体删。要减只能卸载不用的软件（设置 → 应用 → 卸载），'
                  '或装新软件时把安装路径改到别的盘',
        'evidence': ['64 位程序的默认安装目录'],
    },
    {
        'label': '已装软件（Program Files (x86)）',
        'hints': [('env', 'ProgramFiles(x86)')],
        'group': 'software',
        'what': '32 位程序装在这里；很多国产软件和旧版工具都在这一份',
        'advice': '同上：卸载不用的，或改安装路径。不要手工删目录，'
                  '会留下卸不干净的注册表残留',
        'evidence': ['32 位程序的默认安装目录'],
    },
    {
        'label': '软件共享数据（ProgramData）',
        'hints': [('env', 'ProgramData')],
        'group': 'software',
        'what': '软件共用的数据：安装包缓存、杀毒病毒库、更新残留都在这里',
        'advice': '不能整体删。可以单独看里面的 Package Cache（装过软件的'
                  '安装包缓存，通常能清几个 G），但别动其他软件的数据目录',
        'evidence': ['所有用户共享的程序数据目录'],
    },
]

# 名字模式：这些目录名在任何一台电脑上都一样，所以可以放心写死
PATTERN_RULES = {
    'node_modules': {
        'label': 'node_modules（JS 依赖）',
        'level': 'B',
        'what': '前端项目装下来的依赖包，动辄几万个文件',
        'advice': '可删，在项目里重新 npm install 就能完整重建',
        'project_marks': ('package.json', 'package-lock.json',
                          'pnpm-lock.yaml', 'yarn.lock'),
        'orphan_note': '同级没有 package.json——项目主体已经不在了，基本是残骸',
    },
    '__pycache__': {
        'label': '__pycache__（Python 字节码缓存）',
        'level': 'B',
        'what': 'Python 导入模块时生成的 .pyc 缓存',
        'advice': '可删，下次运行 Python 会自动重建',
        'sibling_ext': '.py',
        'orphan_note': '同级没有 .py 文件——源码已经删了，只剩缓存',
    },
    '.venv': {
        'label': '.venv（Python 虚拟环境）',
        'level': 'B',
        'what': '项目专用的 Python 环境和装好的依赖',
        'advice': '可删，但项目要重新建环境并重装依赖',
        'project_marks': ('pyproject.toml', 'requirements.txt', 'setup.py'),
    },
    'venv': {
        'label': 'venv（Python 虚拟环境）',
        'level': 'B',
        'what': '项目专用的 Python 环境和装好的依赖',
        'advice': '可删，但项目要重新建环境并重装依赖',
        'project_marks': ('pyproject.toml', 'requirements.txt', 'setup.py'),
    },
    'target': {
        'label': 'target（编译产物）',
        'level': 'B',
        'what': 'Rust / Maven 编译出来的中间文件和可执行文件',
        'advice': '可删，重新编译即可（Rust 重新编译可能较慢）',
        'project_marks': ('Cargo.toml', 'pom.xml', 'build.gradle'),
    },
    '.next': {
        'label': '.next（Next.js 构建缓存）',
        'level': 'B',
        'what': 'Next.js 的构建产物和缓存',
        'advice': '可删，下次 npm run build 会重新生成',
        'project_marks': ('package.json', 'next.config.js', 'next.config.mjs'),
    },
    '.gradle': {
        'label': '.gradle（Gradle 缓存）',
        'level': 'B',
        'what': 'Gradle 依赖和构建缓存',
        'advice': '可删，下次构建会重新下载依赖',
        'project_marks': ('settings.gradle', 'settings.gradle.kts',
                          'build.gradle', 'build.gradle.kts'),
    },
    # build / dist 太通用（有些正版软件自带 build 目录），
    # 所以只在「旁边有工程标记文件」时才认定，且只到 C 级
    'build': {
        'label': 'build（可能是构建输出）',
        'level': 'C',
        'what': '名字叫 build 的目录，绝大多数是编译输出，也可能是软件自带资源',
        'advice': '往下看线索：同一层有工程文件，说明这是某个项目的编译产物，'
                  '删了下次构建会重新生成；看不到工程文件，就别动它',
        'project_marks': ('.git', 'package.json', 'pyproject.toml',
                          'CMakeLists.txt', 'Cargo.toml', 'pom.xml'),
        'require_marks': True,
    },
    'dist': {
        'label': 'dist（可能是打包输出）',
        'level': 'C',
        'what': '打包产物目录，通常是可重新生成的',
        'advice': '往下看线索：同一层有工程文件，说明这是某个项目的打包产物，'
                  '删了下次打包会重新生成；看不到工程文件，就别动它',
        'project_marks': ('.git', 'package.json', 'pyproject.toml',
                          'Cargo.toml', 'setup.py'),
        'require_marks': True,
    },
}

# 后缀规则：按扩展名认，同样跨机器成立
EXT_RULES = {
    '.vhdx': {
        'label': '虚拟磁盘（.vhdx）',
        'level': 'B',
        'group': 'develop',
        'what': 'WSL / Docker 的虚拟硬盘，系统里所有 Linux 数据都装在里面',
        'advice': '不能直接删。它只会涨不会缩——先 compact：'
                  'wsl --manage <发行版名> --set-sparse true；'
                  '或整体搬走：Docker Desktop → Settings → Resources',
        'min_size': 200 * 1024 * 1024,
    },
    '.vhd': {
        'label': '虚拟磁盘（.vhd）',
        'level': 'C',
        'group': 'software',
        'what': '虚拟机硬盘文件',
        'advice': '虚拟机硬盘。往下看线索：如果「很久没动过」且「没有程序占着」，'
                  '基本就是台不用的旧虚拟机；要留就搬到别的盘，别直接删',
        'min_size': 200 * 1024 * 1024,
    },
    '.vmdk': {
        'label': '虚拟机磁盘（.vmdk）',
        'level': 'C',
        'group': 'software',
        'what': 'VMware 虚拟机硬盘',
        'advice': '虚拟机硬盘。往下看线索：如果「很久没动过」且「没有程序占着」，'
                  '基本就是台不用的旧虚拟机；要留就搬到别的盘，别直接删',
        'min_size': 200 * 1024 * 1024,
    },
    '.iso': {
        'label': '系统镜像（.iso）',
        'level': 'C',
        'group': 'cache',
        'what': '光盘镜像，通常是系统安装盘或软件安装盘',
        'advice': '装完就用不上了。打开所在文件夹看一眼文件名，'
                  '通常就知道它是哪一张盘——那一步比看这个数字有用',
        'min_size': 100 * 1024 * 1024,
    },
    '.msi': {
        'label': '安装包（.msi）',
        'level': 'C',
        'group': 'cache',
        'what': '软件安装包，装完通常不再需要',
        'advice': '那软件早就装好、现在用得好好的话，这个包就没用了；'
                  '留着它是为了以后重装省一次下载',
        'min_size': 100 * 1024 * 1024,
    },
    '.safetensors': {
        'label': '模型权重（.safetensors）',
        'level': 'C',
        'group': 'develop',
        'what': 'AI 模型权重文件',
        'advice': 'AI 模型文件。往下看线索：很久没动过、也没有程序占着，'
                  '基本就是不用了；要留就搬到别的盘',
        'min_size': 200 * 1024 * 1024,
    },
    '.ckpt': {
        'label': '模型权重（.ckpt）',
        'level': 'C',
        'group': 'develop',
        'what': 'AI 训练检查点',
        'advice': 'AI 训练过程中存的检查点，通常只为续训用。'
                  '训练都已经结束了的话，它就没用了；要留就搬到别的盘',
        'min_size': 200 * 1024 * 1024,
    },
    '.pth': {
        'label': '模型权重（.pth）',
        'level': 'C',
        'group': 'develop',
        'what': 'PyTorch 模型权重',
        'advice': 'AI 模型文件。往下看线索：很久没动过、也没有程序占着，'
                  '基本就是不用了；要留就搬到别的盘',
        'min_size': 200 * 1024 * 1024,
    },
}


# ============================================================
# 体积计算
# ============================================================
def _walk_size(path, deadline=None, min_age_days=0, skip_names=None,
               skip_paths=None):
    """递归统计目录体积，同时记下「有没有读不到」和「多少在云端」。

    五件事必须做对：
    - 遇到联接/符号链接就跳过，否则 Docker 目录会让计数翻几倍；
    - 没权限、超时都不是 0，是「没量到」——两者混掉会让大户静默消失；
      还要分开记：一个是权限问题，一个是时间不够，说法完全不同；
    - 网盘仅在线文件不算本地占用，但要说出来，不能当成不存在；
    - skip_names 里的目录名整层跳过（小写比较）。给系统目录用：WinSxS、
      Installer 这些里面全是硬链接——同一个文件挂多个名字，沿用目录求和
      会把体积算成好几倍（实测 C:\\Windows 44.8G → 10.0G，且快了 150 倍）；
    - skip_paths 里的完整路径整棵跳过。盘面盘点用它避开「已经单独列过的
      条目」，否则同一份体积会被算两次，盘面加起来就超过盘容量了。
    """
    total = 0
    cloud = 0
    denied = False
    truncated = False
    skip = {n.lower() for n in (skip_names or ())}
    skip_full = skip_paths or ()
    cutoff = (time.time() - min_age_days * 86400) if min_age_days else None
    stack = [path]
    while stack:
        if _expired(deadline):
            truncated = True        # 预算到点：已经统计的部分也不完整
            break
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            denied = True           # 没权限读这一层，不是空目录
            continue
        with it:
            for entry in it:
                if _expired(deadline):
                    truncated = True
                    break
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    denied = True
                    continue
                if _is_reparse_stat(st):
                    continue
                if _is_dir_stat(st):
                    if skip_full and _norm_path(entry.path) in skip_full:
                        continue
                    if entry.name.lower() not in skip:
                        stack.append(entry.path)
                    continue
                if _is_cloud_stat(st):
                    cloud += st.st_size
                    continue
                if cutoff is None or st.st_mtime < cutoff:
                    total += st.st_size
    return {'bytes': total, 'denied': denied, 'truncated': truncated,
            'cloud_bytes': cloud}


def dir_size(path, deadline=None, min_age_days=0, skip_names=None):
    """递归统计目录体积（只要字节数）。"""
    return _walk_size(path, deadline, min_age_days,
                      skip_names)['bytes']


def path_size_ex(path, deadline=None, min_age_days=0, skip_names=None,
                 skip_paths=None):
    """文件/目录的体积，外加「读不到」「没量完」「云占位」三个信号。

    L1 用它：读不到或者没量完都要报出来，不能让一条大户从列表里消失。
    """
    try:
        if os.path.isfile(path):
            st = os.stat(path)
            if min_age_days:
                cutoff = time.time() - min_age_days * 86400
                if st.st_mtime >= cutoff:
                    return {'bytes': 0, 'denied': False, 'truncated': False,
                            'cloud_bytes': 0}
            if _is_cloud_stat(st):
                return {'bytes': 0, 'denied': False, 'truncated': False,
                        'cloud_bytes': st.st_size}
            return {'bytes': st.st_size, 'denied': False, 'truncated': False,
                    'cloud_bytes': 0}
        return _walk_size(path, deadline, min_age_days, skip_names,
                          skip_paths)
    except OSError:
        return {'bytes': 0, 'denied': True, 'truncated': False,
                'cloud_bytes': 0}


def path_size(path, deadline=None, min_age_days=0):
    """文件返回自身大小，目录返回递归体积（只要字节数）。"""
    return path_size_ex(path, deadline, min_age_days)['bytes']


class ShardCache:
    """已完成分片的体积记录：同一个分片不必每轮重数。

    「下次接着数」不是把遍历栈存下来再恢复——目录内容随时在变，存下来的
    位置很快就失效。真正值得复用的是「这一片已经数全了，体积是这么多」
    这个结论，外加它的失效判据：

        mtime 变了  → 这一片的内容动过，结论作废
        age 口径不同 → 「只算 7 天前的文件」和「全算」不能混用
        放太久了    → 目录 mtime 只看直接子项增删，深层改动看不见

    不记「数了一半」的片：半截的体积和半截的目录对不上，存下来只会在
    下次给出一个更歪的数。没数完就下次重来。
    """

    def __init__(self, path=None):
        self.path = path or SHARD_CACHE_PATH
        self.data = {}
        self.dirty = False
        self._loaded = False

    def _ensure(self):
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self.path, 'r', encoding='utf-8') as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return                      # 没有、损坏，都当没缓存
        if isinstance(raw, dict) and raw.get('version') == 1:
            shards = raw.get('shards')
            if isinstance(shards, dict):
                self.data = shards

    def get(self, path, mtime, age_days=0, now=None):
        """命中返回 (本地字节, 云端字节)，否则 None。"""
        self._ensure()
        rec = self.data.get(_norm_path(path))
        if not isinstance(rec, dict):
            return None
        recorded = rec.get('mtime')
        if recorded is None or abs(recorded - mtime) > SHARD_MTIME_TOLERANCE:
            return None
        if rec.get('age') != age_days:
            return None
        now = time.time() if now is None else now
        if now - (rec.get('at') or 0) > SHARD_MAX_AGE:
            return None
        return rec.get('bytes') or 0, rec.get('cloud') or 0

    def put(self, path, mtime, size, cloud=0, age_days=0, now=None):
        self._ensure()
        self.data[_norm_path(path)] = {
            'mtime': mtime,
            'bytes': size,
            'cloud': cloud,
            'age': age_days,
            'at': time.time() if now is None else now,
        }
        self.dirty = True

    def save(self):
        """落盘。失败只返回 False——缓存写不进去大不了下次多数几片。"""
        if not self.dirty:
            return False
        payload = {'version': 1, 'shards': self.data}
        tmp = str(self.path) + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, self.path)
            self.dirty = False
            return True
        except (OSError, TypeError, ValueError):
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False


def _count_entries(path, cap):
    """数目录有几个直接子项；到 cap 就提前收工。

    只用来判断「这一片是不是太大、要不要再往下切」，不需要精确值——
    archive-v0 下面两千多项，数到 201 就够了。
    """
    try:
        with os.scandir(path) as it:
            count = 0
            for _ in it:
                count += 1
                if count > cap:
                    return count
        return count
    except OSError:
        return 0


def path_size_sharded(path, deadline=None, min_age_days=0, shard_cache=None,
                      depth=0):
    """分片计量：按子目录切开，每片单独计时、单独交代。

    要解决的不是「怎么更快」，是「两次报的数为什么不一样」。原来的做法
    是整块量、timeout 一停就交账，于是同一块盘扫两次能差出几个 GB——
    那不是测量误差，是抽到哪儿算哪儿。切开之后，「停在哪」变成了
    「哪几片数全了」，后者是稳定的、可缓存的、能跨轮累积的。

    文件不切片：stat 一个文件是微秒级，为它单独计时没有意义。只有子目录
    才是一个可能数不完的单位。

    已完成的分片不占预算——这是「下次接着数」真正生效的地方：命中缓存的
    片直接读结论，剩下的时间全留给还没数完的片。几轮之后全部命中，一次
    扫描就退化成几次 scandir。

    大分片还要再切一层（depth 最多到 SHARD_MAX_DEPTH）：uv 的 archive-v0
    一个目录装着 229 万个文件，把它当成一片，它永远是「没数完」，也就永远
    进不了缓存、每次从头数——数字会卡在一个数上不动。切到它下面那几千个
    子目录，每个几毫秒就能数完，缓存才攒得起来。
    """
    zero = {'bytes': 0, 'denied': False, 'truncated': False,
            'cloud_bytes': 0, 'shards_total': 0, 'shards_done': 0,
            'shards_cached': 0, 'shards_partial': 0}
    try:
        if not os.path.isdir(path):
            info = path_size_ex(path, deadline, min_age_days)
            info.update({'shards_total': 0, 'shards_done': 0,
                         'shards_cached': 0, 'shards_partial': 0})
            return info
        entries = list(os.scandir(path))
    except OSError:
        return dict(zero, denied=True)

    cutoff = (time.time() - min_age_days * 86400) if min_age_days else None
    total = 0
    cloud = 0
    denied = False
    dirs = []
    for entry in entries:
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            denied = True
            continue
        if _is_reparse_stat(st):
            continue
        if _is_dir_stat(st):
            dirs.append((entry.path, st.st_mtime))
            continue
        if _is_cloud_stat(st):
            cloud += st.st_size
        elif cutoff is None or st.st_mtime < cutoff:
            total += st.st_size

    done = cached = partial = 0
    for shard_path, mtime in dirs:
        hit = None
        if shard_cache is not None:
            hit = shard_cache.get(shard_path, mtime, min_age_days)
        if hit is not None:
            total += hit[0]
            cloud += hit[1]
            done += 1
            cached += 1
            continue
        if _expired(deadline):
            partial += 1
            continue
        # 每片自己一个上限，而不是把剩余时间平均分给剩下的片：片一多，
        # 平均分下来每片只有零点几秒，结果是一片都数不完。
        if (depth < SHARD_MAX_DEPTH
                and _count_entries(shard_path, SHARD_SPLIT_AT)
                > SHARD_SPLIT_AT):
            # 需要切开，说明这一片特别大。这时候不能再给它 6 秒的小限额：
            # uv 的 archive-v0 有 229 万个文件，每轮只推进两千分之一，等到
            # 天荒地老也追不上。让它用父级剩下的预算，一次能推多远推多远。
            info = path_size_sharded(shard_path, deadline, min_age_days,
                                     shard_cache, depth + 1)
        else:
            shard_deadline = None
            if deadline is not None:
                shard_deadline = min(deadline,
                                     time.monotonic() + SHARD_BUDGET)
            info = _walk_size(shard_path, shard_deadline, min_age_days)
            if info['truncated'] and depth < SHARD_MAX_DEPTH:
                # 数不完，说明它比看上去大得多：uv 的 cache 只有 12 个子项，
                # 底下却有两百万个文件，光看第一层条目数根本看不出来。
                # 已经花的几秒算沉没成本，切开重数——换来的是「能缓存」。
                sub = path_size_sharded(shard_path, deadline, min_age_days,
                                        shard_cache, depth + 1)
                if not sub['truncated'] or sub['bytes'] > info['bytes']:
                    info = sub
        total += info['bytes']
        cloud += info['cloud_bytes']
        denied = denied or info['denied']
        if info['truncated']:
            partial += 1            # 没数完，不写缓存：半截的数字不能用
        else:
            done += 1
            if shard_cache is not None:
                shard_cache.put(shard_path, mtime, info['bytes'],
                                info['cloud_bytes'], min_age_days)

    return {
        'bytes': total,
        'denied': denied,
        'truncated': partial > 0,
        'cloud_bytes': cloud,
        'shards_total': len(dirs),
        'shards_done': done,
        'shards_cached': cached,
        'shards_partial': partial,
    }


# ============================================================
# L3：内容特征（判断「有主人还是残骸」）
# ============================================================
def _sibling_names(path):
    parent = os.path.dirname(path)
    try:
        with os.scandir(parent) as it:
            return {e.name for e in it}
    except OSError:
        return set()


def _has_sibling_ext(path, ext):
    parent = os.path.dirname(path)
    try:
        with os.scandir(parent) as it:
            for e in it:
                if e.name.lower().endswith(ext):
                    return True
    except OSError:
        return False
    return False


def _classify_dir(path, name, rule, deadline=None):
    """给一个命中名字模式的目录出结论；返回 None 表示「不算数」。"""
    siblings = _sibling_names(path)
    evidence = [f'它叫 {name} 这个名字']
    orphan = False

    marks = rule.get('project_marks')
    has_marks = bool(marks) and any(m in siblings for m in marks)

    if rule.get('require_marks') and not has_marks:
        # build / dist 这类通用名，旁边没有工程标记就不认定，避免误伤软件目录
        return None

    if marks:
        if has_marks:
            found = [m for m in marks if m in siblings]
            evidence.append('同级存在 ' + '、'.join(found))
        elif rule.get('orphan_note'):
            orphan = True
            evidence.append(rule['orphan_note'])
        else:
            # 没有孤儿说明的规则不去猜“残骸”，只老实说没找到标记
            evidence.append('同级未见工程标记文件（可能是别的项目结构）')

    sibling_ext = rule.get('sibling_ext')
    if sibling_ext:
        if _has_sibling_ext(path, sibling_ext):
            evidence.append(f'同级存在 {sibling_ext} 源文件')
        else:
            orphan = True
            evidence.append(rule.get('orphan_note', f'同级没有 {sibling_ext}'))

    # 时间说法统一走 _judge_clues。A 级不需要「还用不用」这层判断，
    # 浅扫目录纯属浪费预算，跳过。
    if rule['level'] in JUDGE_LEVELS:
        evidence += _judge_clues(path)

    size = dir_size(path, deadline)
    if size <= 0:
        return None

    advice = rule['advice']
    if orphan:
        advice = '看起来是残骸（主人已经不在了），删了基本不影响任何项目；' + advice

    return {
        'path': path,
        'name': rule['label'],
        'size': size,
        'level': rule['level'],
        'what': rule['what'],
        'advice': advice,
        'evidence': evidence,
        'orphan': orphan,
        'source': 'pattern',
    }


# ============================================================
# 扫描
# ============================================================
def _emit(progress, item):
    if progress is not None:
        try:
            progress(item)
        except Exception:
            pass


def scan_known(deadline=None, progress=None, root='C:/', shard_cache=None):
    """L1：按规则表查已知位置。毫秒级，用户先看到的就是这些。

    返回 (本盘条目, 落在别的盘的条目)。
    不在本盘的东西绝不混进体积合计——它不占这个盘，
    但也要说出来，否则用户会以为「我的微信哪去了」。

    shard_cache 传进来时，大目录按分片量（见 path_size_sharded）：已数全
    的片直接读结论，剩下的时间留给没数完的片，几轮之后收敛到真值。
    """
    items = []
    off_drive = []
    for rule in KNOWN_RULES:
        for hint in rule['hints']:
            if _expired(deadline):
                return items, off_drive
            path = _resolve(hint, root)
            if not path or not os.path.exists(path):
                continue
            if not _on_drive(path, root):
                size = path_size(path, deadline)
                if size > 0:
                    off_drive.append({
                        'path': path,
                        'name': rule['label'],
                        'size': size,
                    })
                continue
            age_days = rule.get('older_than_days', 0)
            # 单项上限：uv / Docker 这种目录能吃到几十秒，不设上限会把
            # 后面所有项的时间全吃光。量不完就如实标出来。
            item_deadline = deadline
            if deadline is not None:
                item_deadline = min(deadline, time.monotonic() + ITEM_BUDGET)
            info = path_size_sharded(path, item_deadline, age_days,
                                     shard_cache)
            if info['bytes'] > 0 or info['cloud_bytes'] > 0:
                value = info['bytes']
            elif info['denied'] or info['truncated']:
                value = None        # 没量到 ≠ 0：留一行让人看见，别静默丢掉
            else:
                continue

            advice = rule['advice']
            evidence = list(rule['evidence'])
            if info['denied']:
                advice += '（部分子目录没有访问权限，实际可能更大）'
                evidence.append('有子目录读不到，这个数偏小')
            if info['truncated']:
                advice += '（这次没量完，实际更大）'
                shards = info.get('shards_total') or 0
                if shards > 1:
                    evidence.append(
                        f'分片计量：{info["shards_done"]} / {shards} '
                        f'片已数全，还有 {info["shards_partial"]} 片没数完，'
                        '下次扫描接着数')
                elif shards == 1:
                    evidence.append(
                        '分片计量：这一整块还没数完，已经数到的部分会留着，'
                        '下次扫描接着数')
                else:
                    evidence.append('扫描时间不够，没走完整个目录')
            elif info.get('shards_total', 0) > 1:
                evidence.append(
                    f'分片计量：{info["shards_total"]} 片全部数全'
                    + (f'，其中 {info["shards_cached"]} 片沿用了上轮的结论'
                       if info.get('shards_cached') else ''))
            if info['cloud_bytes'] > 0:
                advice += (f'其中 {format_size(info["cloud_bytes"])} 是网盘'
                           '「仅在线」文件，本来就不占本地')
                evidence.append(
                    f'仅在线文件 {format_size(info["cloud_bytes"])}，未计入本地')
            # B/C 级「要不要留」的答案从来不在这段路径说明里，而在
            # 「多久没动 + 有没有程序占着」——补在后面，一条都别落下
            if rule['level'] in JUDGE_LEVELS:
                evidence += _judge_clues(path)

            item = {
                'path': path,
                'name': rule['label'],
                'size': value,
                'denied': info['denied'],
                'truncated': info['truncated'],
                'cloud_bytes': info['cloud_bytes'],
                'level': rule['level'],
                'action': rule.get('action',
                                   ACTION_BY_LEVEL.get(rule['level'], 'judge')),
                'what': rule['what'],
                'advice': advice,
                'evidence': evidence,
                'orphan': False,
                'source': 'known',
            }
            items.append(item)
            _emit(progress, item)
    return items, off_drive


def scan_root_big(deadline=None, progress=None, root='C:/'):
    """盘根那三个系统大块头（休眠 / 页面文件 / 应用交换）。

    单独成组的原因有两层：一是它们在盘根，从用户目录出发的模式扫描永远
    走不到；二是它们「不能删、只能搬或关」，混进 A/B 级会误导用户去删。
    量不到（无权限或文件不存在）就跳过——没有休眠文件本身就是正常状态。
    """
    items = []
    for name, rule in ROOT_SYSTEM_FILES.items():
        if _expired(deadline):
            break
        path = os.path.join(root, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        size = st.st_size
        if size <= 0:
            continue
        item = {
            'path': path,
            'name': rule['label'],
            'size': size,
            'level': rule['level'],
            'action': rule.get('action',
                               ACTION_BY_LEVEL.get(rule['level'], 'judge')),
            'what': rule['what'],
            'advice': rule['advice'],
            'evidence': list(rule['evidence']),
            'orphan': False,
            'source': 'rootfile',
        }
        items.append(item)
        _emit(progress, item)
    return items


def scan_system_dirs(deadline=None, progress=None, root='C:/'):
    """E 级：系统结构占用。只报体积，不给任何清理出路。

    放最前面扫：这几项剪枝后通常 1 秒内完成，但如果机器上目录特别大，
    也不能让它排在 uv 后面捡剩下的预算——那样会量成 0，比不报更糟。
    """
    items = []
    for rule in SYSTEM_DIRS:
        if _expired(deadline):
            break
        path = None
        for hint in rule['hints']:
            candidate = _resolve(hint, root)
            if candidate and os.path.isdir(candidate):
                path = candidate
                break
        if not path or not _on_drive(path, root):
            continue            # 装到别的盘上的程序目录，不占这个盘
        item_deadline = deadline
        if deadline is not None:
            item_deadline = min(deadline,
                                time.monotonic() + SYSTEM_ITEM_BUDGET)
        info = path_size_ex(path, item_deadline, skip_names=SYSTEM_SKIP_DIRS)
        if info['bytes'] > 0:
            value = info['bytes']
        elif info['denied'] or info['truncated']:
            value = None        # 没量到 ≠ 0
        else:
            continue

        evidence = list(rule['evidence'])
        if info['denied']:
            evidence.append('部分子目录受系统保护读不到，这个数偏小')
        if info['truncated']:
            evidence.append('这次没量完，实际更大')

        item = {
            'path': path,
            'name': rule['label'],
            'size': value,
            'denied': info['denied'],
            'truncated': info['truncated'],
            'cloud_bytes': info['cloud_bytes'],
            'level': 'E',
            'action': 'keep',
            'group': rule.get('group', 'unknown'),
            'what': rule['what'],
            'advice': rule['advice'],
            'evidence': evidence,
            'orphan': False,
            'source': 'system',
        }
        items.append(item)
        _emit(progress, item)
    return items


def default_roots():
    """模式扫描的起点：用户目录。C 盘上的开发垃圾基本都在这儿。"""
    roots = []
    profile = known_folder('profile') or os.environ.get('USERPROFILE')
    if profile and os.path.isdir(profile):
        roots.append(profile)
    return roots


def scan_tree(roots=None, deadline=None, progress=None,
              max_depth=DEPTH_LIMIT):
    """L2 + 大文件：从 roots 往下找「认识的名字」和「特别大的文件」。

    两条关键规则：
    - 命中模式后**立刻停止深入**，否则光一个 node_modules 就能扫到天亮；
    - 联接/符号链接一律不跟，避免 Docker、OneDrive 把计数翻倍。
    """
    if roots is None:
        roots = default_roots()
    items = []
    big_files = []
    stack = [(r, 0) for r in roots if r and os.path.isdir(r)]
    while stack:
        if _expired(deadline):
            break
        cur, depth = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for entry in it:
                if _expired(deadline):
                    break
                try:
                    st = entry.stat(follow_symlinks=False)
                    name = entry.name
                    lower = name.lower()
                except OSError:
                    continue
                if _is_reparse_stat(st):
                    continue

                if _is_dir_stat(st):
                    rule = PATTERN_RULES.get(lower)
                    if rule is not None:
                        try:
                            item = _classify_dir(entry.path, name, rule,
                                                 deadline)
                        except Exception:
                            item = None
                        if item:
                            items.append(item)
                            _emit(progress, item)
                        continue        # 命中即止，别再往里走
                    if lower in _PRUNE_DIRS:
                        continue
                    if depth < max_depth:
                        stack.append((entry.path, depth + 1))
                else:
                    ext = os.path.splitext(lower)[1]
                    rule = EXT_RULES.get(ext)
                    if rule is not None:
                        if st.st_size >= rule.get('min_size', 0):
                            # 「后缀匹配 .pth」对用户等于没说，换成他自己
                            # 答得出的那两条（多久没动、有没有程序占着）
                            evidence = [f'后缀是 {ext} 的文件']
                            if rule['level'] in JUDGE_LEVELS:
                                evidence += _judge_clues(entry.path, st)
                            item = {
                                'path': entry.path,
                                'name': rule['label'],
                                'size': st.st_size,
                                'level': rule['level'],
                                'group': rule.get('group', 'unknown'),
                                'what': rule['what'],
                                'advice': rule['advice'],
                                'evidence': evidence,
                                'orphan': False,
                                'source': 'pattern',
                            }
                            items.append(item)
                            _emit(progress, item)
                    elif st.st_size >= BIG_FILE_THRESHOLD:
                        # 兜底这一层什么都不知道，就别假装在给建议。
                        # 旧文案「要不要留由你自己判断」把「我不知道」说成了
                        # 「你该知道」——用户既没拿到信息，也没拿到动作。
                        kind = _guess_kind(name)
                        big_files.append({
                            'path': entry.path,
                            'name': name,
                            'size': st.st_size,
                            'level': 'C',
                            'what': (f'看不出用途的{kind}文件' if kind
                                     else '说不出用途的大文件'),
                            'advice': '名字和位置都看不出它是干什么用的。'
                                      '最省事的办法是先「打开所在文件夹」'
                                      '看一眼：如果它躺在一个你认识的文件夹里，'
                                      '就按那个东西的规矩处理；'
                                      '完全不认识就先别动。',
                            'evidence': [f'单个文件 {format_size(st.st_size)}']
                                        + _judge_clues(entry.path, st),
                            'orphan': False,
                            'source': 'bigfile',
                        })
    big_files.sort(key=lambda x: x['size'], reverse=True)
    for item in big_files[:BIG_FILE_LIMIT]:
        items.append(item)
        _emit(progress, item)
    return items


# ============================================================
# 盘面盘点（覆盖率核算）
# ============================================================
def scan_top_regions(deadline=None, root='C:/', items=None, extra_skip=None):
    """盘面清单：盘根每个直接子项都点一遍，报出体积和「量到什么程度」。

    存在的意义不是找大户（L1/L2 已经做了），是回答「你到底扫了整个盘吗」。
    每个顶层区域必须落到一个明确状态：

        item     已在明细里单列过，体积直接复用，不重复计
        measured 独立量完了，这个数可信
        partial  超时没量完，这个数只是下限
        denied   读不到，而且普通权限再试也没用（需要管理员）

    四种状态都摆出来，用户才能自己判断「那些没解释的空间在哪」。
    少摆任何一种，报告就退化成「我解释了几个大户」，而不是「我扫了整个盘」。

    量的时候跳过 items 里已有的完整路径：那些体积已经算在明细里了，
    再算一遍会让盘面加起来超过盘容量，一眼就假。
    """
    covered = {}
    for it in (items or []):
        path = it.get('path')
        if path:
            covered[_norm_path(path)] = it
    skip_full = set(covered)
    # 被「同类合并」收进一行的路径已经不在 items 里，但它们确实单独量过；
    # 不补进来，盘面盘点会把同一块空间再量一遍，合计就超过盘容量。
    for path in (extra_skip or ()):
        skip_full.add(_norm_path(path))

    regions = []
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
    except OSError:
        return regions

    for entry in entries:
        if _expired(deadline):
            break
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if _is_reparse_stat(st):
            continue

        listed = covered.get(_norm_path(entry.path))
        if listed is not None:
            regions.append({
                'name': listed.get('name') or entry.name,
                'path': entry.path,
                'size': listed.get('size'),
                'state': 'item',
                'needs_admin': False,
                'level': listed.get('level'),
            })
            continue

        if not _is_dir_stat(st):
            if st.st_size <= 0:
                continue
            regions.append({
                'name': entry.name,
                'path': entry.path,
                'size': st.st_size,
                'state': 'measured',
                'needs_admin': False,
                'level': None,
            })
            continue

        item_deadline = None
        if deadline is not None:
            item_deadline = min(deadline,
                                time.monotonic() + COVERAGE_ITEM_BUDGET)
        info = _walk_size(entry.path, item_deadline, skip_paths=skip_full)

        needs_admin = entry.name.lower() in ADMIN_ONLY_DIRS
        if info['truncated']:
            state = 'partial'
        elif info['denied'] and info['bytes'] <= 0:
            state = 'denied'
        else:
            state = 'measured'
        # 「需要管理员」和「量完了但里面有读不到的」不是一回事：前者一个
        # 字节都没拿到，后者拿到了大部分。混成一句会把能用的数一起否掉。
        regions.append({
            'name': entry.name,
            'path': entry.path,
            'size': info['bytes'] if state != 'denied' else None,
            'state': state,
            'needs_admin': needs_admin,
            'level': None,
        })
    return regions


def coverage_summary(regions, used, explained):
    """把「已用 / 已单列 / 已归区域 / 账上还差」算成一本能对上的账。

    两个数字必须分开说，否则要么自夸要么自贬：

        定位率 = (已单列 + 已归区域) / 已用
            回答「你扫了整个盘吗」——区域名本身就是答案，
            哪怕没细分到具体条目，也知道它属于谁

        明细率 = 已单列 / 已用
            回答「你解释清楚了多少」——这个才是「还有多少说不清」

    账上还差的那部分（residual）就是没量到的：读不到的受保护目录，
    加上文件系统元数据这类本来就不算进「文件体积」的东西。
    """
    used = used or 0
    explained = explained or 0
    in_regions = sum((r['size'] or 0) for r in regions
                     if r['state'] in ('measured', 'partial'))
    located = explained + in_regions
    residual = used - located
    return {
        'used': used,
        'explained': explained,
        'in_regions': in_regions,
        'located': located,
        'residual': residual,
        'regions': regions,
        'denied': [r for r in regions if r['state'] == 'denied'],
        'partial': [r for r in regions if r['state'] == 'partial'],
        'pct_located': (located / used) if used else 0.0,
        'pct_explained': (explained / used) if used else 0.0,
    }


# ============================================================
# 汇总
# ============================================================
def disk_usage(root='C:/'):
    """返回 (总容量, 已用, 剩余)；失败返回 None。"""
    try:
        usage = shutil.disk_usage(root)
        return usage.total, usage.used, usage.free
    except OSError:
        return None


# 剩余比例切档。25 / 15 / 10 是常见口径：
# >25% 宽裕，15~25% 该留意，10~15% 已经紧，<10% 随时可能写不进去。
_HEALTH_STEPS = ((0.25, '健康'), (0.15, '关注'), (0.10, '偏紧'))


def disk_health(total, free):
    """按剩余比例给一句人话结论；量不到就返回 None——不猜。

    只报「A级 3.8G / 剩余 51G」是不够的：普通人看不出 51G 算多还是算少。
    给一个档位，用户才知道今天要不要动手。
    """
    if not total or free is None or total <= 0:
        return None
    pct = free / total
    for threshold, label in _HEALTH_STEPS:
        if pct > threshold:
            return {'pct': pct, 'label': label}
    return {'pct': pct, 'label': '危险'}


def audit(root='C:/', progress=None, budget=DEFAULT_BUDGET,
          coverage_budget=COVERAGE_BUDGET):
    """跑一次完整体检（已知位置 → 模式 → 大文件 → 盘面盘点），返回汇总。

    progress(item) 每发现一项就回调一次，界面据此渐进渲染，
    不用等全部扫完才显示东西。
    """
    deadline = time.monotonic() + budget
    items = []
    # 分片缓存跨轮累积：这次数全的片，下次不必再数。放在这里而不是模块级
    # 是为了让测试能换一个路径，也避免一次扫描的中间状态泄漏到下一次。
    shard_cache = ShardCache()
    # 系统结构占用最先量：剪枝后通常 1 秒内完成，而它一旦排在 uv 这类大户
    # 后面，就可能捡不到预算只剩 0——量成 0 比不报更糟。
    items.extend(scan_system_dirs(deadline, progress, root))
    known_items, off_drive = scan_known(deadline, progress, root,
                                        shard_cache)
    items.extend(known_items)
    items.extend(scan_root_big(deadline, progress, root))
    items.extend(scan_tree(None, deadline, progress))

    # 同一路径可能被两条规则命中（L1 点名 + L2 模式），体积只算一次，
    # 否则 by_level 合计会翻倍，用户看到的「能清多少」就是假的。
    seen = set()
    unique = []
    for it in items:
        if it['path'] in seen:
            continue
        seen.add(it['path'])
        unique.append(it)
    items = unique

    # 等级 → 动作兜底：规则表没显式指定时，按等级推一个「下一步做什么」。
    # 归属同理：没显式写的按来源推，推不出来就是「未分类」，不猜。
    for it in items:
        it.setdefault('action', ACTION_BY_LEVEL.get(it.get('level'), 'judge'))
        if not it.get('group'):
            it['group'] = _group_of(it)

    # 排序是报告的一部分，不是展示细节：用户读这张表的顺序决定了
    # 他先动什么。口径见 sort_items。
    items = sort_items(items)
    # 同类合并放在求和之前：合并行 size 是各条之和，by_level 与
    # group_bytes 不受影响，但列表不会再有 20 行 75KB 的 node_modules。
    items, merged_away = merge_similar(items)
    items = sort_items(items)
    usage = disk_usage(root)
    by_level = {'A': 0, 'B': 0, 'C': 0, 'D': 0, 'E': 0}
    by_group = {}
    for it in items:
        size = it['size'] or 0
        by_level[it['level']] = (by_level.get(it['level'], 0)
                                 + size)
        by_group[it['group']] = by_group.get(it['group'], 0) + size

    # 盘面盘点用独立预算：主预算已经花在明细上，覆盖率是另一件事，
    # 共用一份钱的结果是两件都做不完。放在最后，因为它要拿 items 判「谁已单列」。
    coverage = coverage_summary(
        scan_top_regions(time.monotonic() + coverage_budget, root, items,
                         extra_skip=merged_away),
        usage[1] if usage else None,
        sum(by_level.values()),
    )
    # 写分片缓存：把这次数全的片留给下一次。失败不处理——内部已兜住，
    # 最坏结果就是下次重数。
    shard_cache.save()
    return {
        'root': root,
        'total': usage[0] if usage else None,
        'used': usage[1] if usage else None,
        'free': usage[2] if usage else None,
        'health': disk_health(usage[0], usage[2]) if usage else None,
        'items': items,
        'off_drive': off_drive,
        'level_bytes': by_level,
        'group_bytes': by_group,
        'coverage': coverage,
        'truncated': _expired(deadline),
    }


def summary_line(result):
    """一行人话总结，给标题栏用。"""
    if not result:
        return '体检失败'
    parts = []
    for level in ('A', 'B', 'D'):
        size = result['level_bytes'].get(level, 0)
        if size > 0:
            parts.append(f'{level}级 {format_size(size)}')
    # E 级不是「能清的量」，是「盘被结构性占掉多少」——单独说一句，
    # 免得用户把它和上面的可清理量加在一起算。
    system = result['level_bytes'].get('E', 0)
    if system > 0:
        parts.append(f'系统本体 {format_size(system)}')
    if result.get('free') is not None:
        free = result['free']
        total = result.get('total')
        health = result.get('health') or {}
        if total:
            pct = free / total * 100
            tail = f'，{health["label"]}' if health.get('label') else ''
            parts.append(f'剩余 {format_size(free)} / {format_size(total)}'
                         f'（{pct:.0f}%{tail}）')
        else:
            parts.append(f'剩余 {format_size(free)}')
    cut = sum(1 for it in (result.get('items') or [])
              if isinstance(it, dict) and it.get('truncated'))
    if cut:
        parts.append(f'{cut} 项没量完，实际更大')
    other = sum(x.get('size') or 0 for x in (result.get('off_drive') or []))
    if other > 0:
        parts.append(f'另有 {format_size(other)} 在别的盘')
    return ' · '.join(parts) if parts else '没有发现明显的占用大户'


def group_line(result):
    """按归属汇总一句话（给界面顶部用），只列有体积的类别。"""
    groups = (result or {}).get('group_bytes') or {}
    ranked = sorted(((v, k) for k, v in groups.items() if v > 0),
                    reverse=True)
    if not ranked:
        return ''
    return ' · '.join(f'{GROUP_TEXT.get(k, k)} {format_size(v)}'
                      for v, k in ranked)


def coverage_line(result):
    """覆盖率一句话：回答「你扫了整个盘吗」。

    分三层说，因为这三层对用户的意义完全不同：
      已说清到条目  —— 知道它是什么、在哪、多大
      已归到区域    —— 知道它属于谁，但没细分
      读不到        —— 不是没扫，是权限不允许

    把后两层算进「未解释」会让工具显得无能，踢出去又会让报告撒谎。
    折中办法是分开说：定位率（前三层之和）和明细率（第一层）。
    """
    cov = (result or {}).get('coverage') or {}
    used = cov.get('used') or 0
    if not used:
        return ''
    explained = cov.get('explained') or 0
    located = cov.get('located') or 0
    pct = cov.get('pct_located') or 0

    parts = [f'全盘已定位 {pct * 100:.0f}%'
             f'（{format_size(located)} / {format_size(used)}）']
    if cov.get('in_regions'):
        parts.append(f'其中 {format_size(explained)} 说清到条目，'
                     f'{format_size(cov["in_regions"])} 归到区域未细分')
    else:
        parts.append(f'{format_size(explained)} 说清到条目')

    residual = max(cov.get('residual') or 0, 0)
    if residual >= 1024 ** 3:
        # 「没量完」和「读不到」要说成两件事：一个是时间不够，一个是权限
        # 不够。混成一句，用户会以为全都是权限问题，去提权也没用。
        why = []
        cut = len(cov.get('partial') or [])
        if cut:
            why.append(f'{cut} 个区域没量完')
        need = len(cov.get('denied') or [])
        if need:
            why.append(f'{need} 个需要管理员')
        tail = f'（{"、".join(why)}）' if why else ''
        parts.append(f'还差 {format_size(residual)} 没量到{tail}')
    return ' · '.join(parts)


def coverage_gaps(result):
    """缺口说明：那笔「没量到」的钱花到哪去了。

    这是整个覆盖率功能最该给用户看的一段。不是「我解释了 79%」，
    而是「剩下 21% 分别是这几种情况，其中哪些你能自己解决」。
    """
    cov = (result or {}).get('coverage') or {}
    regions = list(cov.get('regions') or [])
    lines = []

    for r in regions:
        if r['state'] != 'denied':
            continue
        if r['needs_admin']:
            lines.append(f'{r["name"]}：需要管理员权限才能读。'
                         '系统还原点就藏在里面——它不是文件，'
                         '遍历也数不出来，只能用 vssadmin 问系统自己')
        else:
            lines.append(f'{r["name"]}：普通权限读不到')

    for r in regions:
        if r['state'] != 'partial':
            continue
        lines.append(f'{r["name"]}：没量完，'
                     f'{format_size(r["size"])} 只是下限，实际更大')

    # 明细里被预算截断的大项也会钻进 residual：它们出现在列表里、状态是
    # 「没量完」，但缺口没人认领。不说出来，用户就会以为那几十 G 凭空消失。
    cut = [it for it in ((result or {}).get('items') or [])
           if isinstance(it, dict) and it.get('truncated')]
    if cut:
        names = '、'.join((it.get('name') or '?') for it in cut[:3])
        more = f' 等 {len(cut)} 项' if len(cut) > 3 else ''
        lines.append(f'明细里的 {names}{more}没量完，实际比报的更大')

    residual = max(cov.get('residual') or 0, 0)
    if residual >= 1024 ** 3:
        owed = list(cov.get('denied') or []) + list(cov.get('partial') or [])
        if cut or owed:
            # 不要说「无法归到具体区域」——那是在装傻。缺口明明就挂在这些
            # 已知的地方（读不到的目录、没量完的区域、被预算截断的条目），
            # 只是具体数值量不出来。说清归属比说"不知道"有用得多。
            lines.append(
                f'上面这些读不到 / 没量完的部分，实际体积比报出来的大，'
                f'差额合计约 {format_size(residual)}；'
                '另有少量是 NTFS 自身元数据（本来就不算文件体积）')
        else:
            lines.append(f'另有 {format_size(residual)} 无法归到具体区域，'
                         '通常是 NTFS 元数据和系统保留空间')
    return lines


def coverage_detail(result, limit=None):
    """盘面清单：每个顶层区域一行，带状态。给详情区/自测用。

    这才是「整个盘」的形状。少一个区域，用户就会问「那它呢」。
    """
    cov = (result or {}).get('coverage') or {}
    regions = list(cov.get('regions') or [])
    if not regions:
        return []
    regions.sort(key=lambda r: (r.get('size') or 0), reverse=True)
    if limit:
        regions = regions[:limit]
    lines = []
    for r in regions:
        state = REGION_STATE_TEXT.get(r['state'], r['state'])
        size = format_size(r['size']) if r.get('size') is not None else '——'
        lines.append(f'{size:>10}  {state:<5}  {r["name"]}')
    return lines


def _brief(name, limit=11):
    """台账里名字要短：一行装得下才有用。"""
    name = (name or '').replace('（', '(').replace('）', ')')
    return name if len(name) <= limit else name[:limit] + '…'


def ledger_line(result, actions=None, today=None):
    """一条可复制的台账：下次复检的唯一依据。

    没有这条东西，用户每次回来都是零起点——上次清了什么、释放多少、
    哪个目录在反弹，全得重新交代一遍。所以格式必须固定、必须能粘贴进
    备忘录一行装下。

    字段顺序：日期 | 容量 | 已解释 | 归属分布 | 前三大户 | 动作
    """
    if not result:
        return ''
    day = today or datetime.date.today()
    parts = [day.isoformat() if hasattr(day, 'isoformat') else str(day)]

    total = result.get('total')
    free = result.get('free')
    health = result.get('health') or {}
    if total and free is not None:
        pct = free / total * 100
        label = f'，{health["label"]}' if health.get('label') else ''
        parts.append(f'C盘 {format_size(total)} 剩 {format_size(free)}'
                     f'（{pct:.0f}%{label}）')
    elif free is not None:
        parts.append(f'剩 {format_size(free)}')

    explained = sum((result.get('level_bytes') or {}).values())
    if explained > 0:
        parts.append(f'已解释 {format_size(explained)}')

    groups = result.get('group_bytes') or {}
    ranked = sorted(((v, k) for k, v in groups.items() if v > 0),
                    reverse=True)[:4]
    if ranked:
        parts.append(' '.join(f'{GROUP_TEXT.get(k, k)}{format_size(v)}'
                              for v, k in ranked))

    tops = [it for it in (result.get('items') or [])
            if isinstance(it, dict) and (it.get('size') or 0) > 0][:3]
    if tops:
        parts.append('前三 ' + ' / '.join(
            f'{_brief(it.get("name"))} {format_size(it.get("size"))}'
            for it in tops))

    parts.append(f'动作 {actions or "未记录"}')
    return ' | '.join(parts)


# ============================================================
# 结果缓存：让「点开」不再等于「等十几秒」
# ============================================================
def save_cache(result, path=None):
    """把这次体检结果落盘，供下次点开秒显。

    只存渲染要用的字段。落盘失败返回 False 而不抛——缓存只是个加速手段，
    写不进去大不了重扫一遍，不能因为它把体检搞挂。
    """
    if not result:
        return False
    path = path or CACHE_PATH
    payload = {
        'version': 2,               # v1 没有 coverage：旧缓存必须作废重扫
        'scanned_at': time.time(),
        'root': result.get('root'),
        'total': result.get('total'),
        'used': result.get('used'),
        'free': result.get('free'),
        'health': result.get('health'),
        'level_bytes': result.get('level_bytes'),
        'group_bytes': result.get('group_bytes'),
        'coverage': result.get('coverage'),
        'off_drive': result.get('off_drive') or [],
        'truncated': bool(result.get('truncated')),
        'items': result.get('items') or [],
    }
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)       # 先写临时再换，断电不会留半个文件
        return True
    except (OSError, TypeError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def load_cache(path=None):
    """读上次结果。没有、损坏、格式版本对不上，一律返回 None（当没缓存）。"""
    path = path or CACHE_PATH
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('version') != 2:
        return None
    if not data.get('items') or not data.get('scanned_at'):
        return None
    return data


def cache_freshness(cache, free_now=None, now=None, max_age=None,
                    tolerance=None):
    """这份缓存还能不能直接用？返回 (可用, 原因)。

    先看有没有，再看空间，最后看时间兜底。空间判据是主判据而不是时间——
    用户不问「这数字是什么时候的」，只问「它对不对」，而空间变化正是
    「它可能不对」的唯一廉价证据。

    free_now / now 由调用方注入，测试才好控。
    """
    if not cache or not cache.get('items'):
        return False, 'missing'
    now = time.time() if now is None else now
    max_age = CACHE_MAX_AGE if max_age is None else max_age
    tolerance = CACHE_FREE_TOLERANCE if tolerance is None else tolerance

    cached_free = cache.get('free')
    if free_now is not None and cached_free is not None:
        if abs(free_now - cached_free) >= tolerance:
            return False, 'space_changed'
    if now - (cache.get('scanned_at') or 0) >= max_age:
        return False, 'expired'
    return True, 'fresh'


def cache_time_text(cache):
    """把缓存里的时间戳转成「14:05」，状态栏用。无缓存返回空串。"""
    ts = (cache or {}).get('scanned_at')
    if not ts:
        return ''
    try:
        return datetime.datetime.fromtimestamp(ts).strftime('%H:%M')
    except (OSError, ValueError, OverflowError):
        return ''


# ============================================================
# 命令行自测（不启界面）：python -m disk_audit
# ============================================================
if __name__ == '__main__':
    result = audit()
    print(summary_line(result))
    print(group_line(result))
    for item in result['items']:
        print(f'[{item["level"]}] {format_size(item["size"]):>10}  '
              f'{item["name"]}')
        print(f'        {item["path"]}')
    print()
    print('台账（复制存进备忘录，下次贴回来做对比）：')
    print(ledger_line(result))
