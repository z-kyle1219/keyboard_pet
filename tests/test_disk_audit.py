"""disk_audit 纯逻辑单元测试（pytest）。

不扫真实磁盘：所有用例都在 tmp_path 里搭假目录，
秒级跑完，也不会因为机器上有没有 node_modules 而变红。
运行：uv run pytest
"""
import os

import disk_audit


def _touch(path, size=0, mtime=None):
    """写一个指定大小的假文件（内容不必真的有意义）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'x' * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


# ---------------------------------------------------------------- 格式化
def test_format_size():
    assert disk_audit.format_size(0) == '0 B'
    assert disk_audit.format_size(-1) == '0 B'
    assert disk_audit.format_size(512) == '512 B'
    assert disk_audit.format_size(1024) == '1.0 KB'
    assert disk_audit.format_size(1536 * 1024) == '1.5 MB'
    assert disk_audit.format_size(3 * 1024 ** 3) == '3.0 GB'
    assert disk_audit.format_size('bad') == '-'


def test_human_age():
    assert disk_audit.human_age(None) == '-'
    assert disk_audit.human_age(30) == '0 分钟前'
    assert disk_audit.human_age(3 * 3600) == '3 小时前'
    assert disk_audit.human_age(5 * 86400) == '5 天前'
    assert disk_audit.human_age(400 * 86400).endswith('年前')


# ---------------------------------------------------------------- 体积
def test_dir_size_counts_nested_files(tmp_path):
    _touch(tmp_path / 'a' / 'x.bin', 100)
    _touch(tmp_path / 'a' / 'deep' / 'y.bin', 200)
    _touch(tmp_path / 'z.bin', 50)
    assert disk_audit.dir_size(str(tmp_path)) == 350


def test_dir_size_min_age_filters(tmp_path):
    old = tmp_path / 'old.bin'
    new = tmp_path / 'new.bin'
    _touch(old, 100, mtime=1_000_000)          # 2001 年，肯定算「7 天前」
    _touch(new, 300)                            # 刚刚
    assert disk_audit.dir_size(str(tmp_path), min_age_days=7) == 100


def test_dir_size_missing_path_is_zero():
    assert disk_audit.dir_size(r'Z:\这个路径不存在\真的不存在') == 0


def test_path_size_handles_file_and_dir(tmp_path):
    _touch(tmp_path / 'f.bin', 42)
    assert disk_audit.path_size(str(tmp_path / 'f.bin')) == 42
    assert disk_audit.path_size(str(tmp_path)) == 42


# ---------------------------------------------------------------- 模式扫描
def test_scan_tree_finds_node_modules(tmp_path):
    proj = tmp_path / 'proj'
    _touch(proj / 'package.json', 10)
    _touch(proj / 'node_modules' / 'lib' / 'index.js', 2048)

    items = disk_audit.scan_tree([str(tmp_path)])
    targets = [i for i in items if i['path'].endswith('node_modules')]
    assert len(targets) == 1
    item = targets[0]
    assert item['size'] >= 2048
    assert item['level'] == 'B'
    assert item['orphan'] is False
    assert any('package.json' in e for e in item['evidence'])


def test_scan_tree_marks_orphan_node_modules(tmp_path):
    # 只有 node_modules，没有 package.json：项目主体已经不在了
    _touch(tmp_path / 'proj' / 'node_modules' / 'a.js', 1024)

    items = disk_audit.scan_tree([str(tmp_path)])
    item = [i for i in items if i['path'].endswith('node_modules')][0]
    assert item['orphan'] is True
    assert any('残骸' in e or '主体' in e for e in item['evidence'])
    assert '残骸' in item['advice']


def test_scan_tree_skips_generic_build_without_project_marks(tmp_path):
    # 叫 build 但旁边没有任何工程文件 → 不认定，避免误伤软件自带目录
    _touch(tmp_path / 'app' / 'build' / 'data.bin', 4096)

    items = disk_audit.scan_tree([str(tmp_path)])
    assert not [i for i in items if i['path'].endswith('build')]


def test_scan_tree_accepts_build_with_project_marks(tmp_path):
    proj = tmp_path / 'proj'
    _touch(proj / 'package.json', 10)
    _touch(proj / 'build' / 'out.bin', 4096)

    items = disk_audit.scan_tree([str(tmp_path)])
    item = [i for i in items if i['path'].endswith('build')][0]
    assert item['level'] == 'C'      # 通用名只下 C 级结论


def test_scan_tree_finds_pycache_orphan(tmp_path):
    # 没有 .py 的 __pycache__
    _touch(tmp_path / 'pkg' / '__pycache__' / 'x.pyc', 512)
    items = disk_audit.scan_tree([str(tmp_path)])
    item = [i for i in items if i['path'].endswith('__pycache__')][0]
    assert item['orphan'] is True


def test_scan_tree_reports_big_file(tmp_path, monkeypatch):
    # 把门槛调小，避免真的写出 500MB 的测试文件
    monkeypatch.setattr(disk_audit, 'BIG_FILE_THRESHOLD', 1024)
    _touch(tmp_path / 'huge.bin', 4096)
    items = disk_audit.scan_tree([str(tmp_path)])
    hits = [i for i in items if i['path'].endswith('huge.bin')]
    assert len(hits) == 1
    assert hits[0]['source'] == 'bigfile'
    assert hits[0]['level'] == 'C'


def test_scan_tree_does_not_descend_into_matched_dir(tmp_path):
    # node_modules 内部还有一个 __pycache__，不应该被单独列出来
    _touch(tmp_path / 'p' / 'package.json', 10)
    _touch(tmp_path / 'p' / 'node_modules' / 'x' / '__pycache__' / 'a.pyc', 64)
    items = disk_audit.scan_tree([str(tmp_path)])
    assert not [i for i in items if i['path'].endswith('__pycache__')]


def test_scan_tree_respects_deadline(tmp_path):
    _touch(tmp_path / 'proj' / 'node_modules' / 'a.js', 1024)
    # 预算已经耗尽 → 立刻返回空，不卡住界面
    assert disk_audit.scan_tree([str(tmp_path)], deadline=0.0) == []


def test_scan_tree_tolerates_missing_root():
    assert disk_audit.scan_tree([r'Z:\不存在的根目录']) == []


# ---------------------------------------------------------------- 本盘校验
def test_on_drive_recognises_same_and_other_drive():
    assert disk_audit._on_drive(r'C:\Users\x\Documents', 'C:/')
    assert disk_audit._on_drive('C:/Temp', 'C:/')
    assert not disk_audit._on_drive(r'D:\Documents\WeChat Files', 'C:/')


def _one_rule(label, path):
    return [{
        'label': label, 'hints': [('literal', path)], 'level': 'C',
        'what': '测试条目', 'advice': '测试建议', 'evidence': ['测试规则'],
    }]


def test_scan_known_moves_other_drive_items_out_of_total(tmp_path,
                                                         monkeypatch):
    """微信搬到别的盘后，不该再算进这个盘的体积。"""
    moved = tmp_path / 'WeChat Files'
    _touch(moved / 'a.dat', 4096)
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('微信 / QQ 聊天文件', str(moved)))

    # root 指到另一个盘符 —— 这条本该被判成「在别的盘」
    items, off_drive = disk_audit.scan_known(root='Z:/')
    assert items == []
    assert len(off_drive) == 1
    assert off_drive[0]['size'] >= 4096
    assert 'WeChat' in off_drive[0]['path']


def test_scan_known_keeps_same_drive_items(tmp_path, monkeypatch):
    here = tmp_path / 'cache'
    _touch(here / 'a.tmp', 2048)
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('系统临时文件', str(here)))

    root = os.path.splitdrive(str(tmp_path))[0] + '/'
    items, off_drive = disk_audit.scan_known(root=root)
    assert len(items) == 1 and items[0]['size'] >= 2048
    assert off_drive == []


# ---------------------------------------------------------------- 读不到 / 云占位
def test_path_size_ex_flags_unreadable():
    res = disk_audit.path_size_ex(r'Z:\这个路径不存在\真的不存在')
    assert res['bytes'] == 0
    assert res['denied'] is True


def test_path_size_ex_normal_dir(tmp_path):
    _touch(tmp_path / 'a.bin', 100)
    res = disk_audit.path_size_ex(str(tmp_path))
    assert res['bytes'] == 100
    assert res['denied'] is False
    assert res['truncated'] is False
    assert res['cloud_bytes'] == 0


def test_scan_known_keeps_unreadable_entry(tmp_path, monkeypatch):
    """读不到的目录要出现在列表里，不能被当成空目录静默丢掉。"""
    target = tmp_path / 'locked'
    target.mkdir()
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('读不到的目录', str(target)))
    monkeypatch.setattr(
        disk_audit, 'path_size_ex',
        lambda *a, **k: {'bytes': 0, 'denied': True, 'truncated': False,
                         'cloud_bytes': 0})

    items, _ = disk_audit.scan_known(root=str(tmp_path))
    assert len(items) == 1
    assert items[0]['size'] is None          # 不是 0
    assert items[0]['denied'] is True
    assert any('读不到' in e for e in items[0]['evidence'])


def test_scan_known_explains_truncated_walk(tmp_path, monkeypatch):
    """量不完要说「没量完」，不能和「没权限」混成一句话。"""
    target = tmp_path / 'huge'
    target.mkdir()
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('大目录', str(target)))
    monkeypatch.setattr(
        disk_audit, 'path_size_ex',
        lambda *a, **k: {'bytes': 1024, 'denied': False, 'truncated': True,
                         'cloud_bytes': 0})

    items, _ = disk_audit.scan_known(root=str(tmp_path))
    assert items[0]['size'] == 1024
    assert items[0]['truncated'] is True
    assert '没量完' in items[0]['advice']
    assert any('时间不够' in e for e in items[0]['evidence'])
    assert not any('读不到' in e for e in items[0]['evidence'])


def test_scan_known_separates_cloud_placeholders(tmp_path, monkeypatch):
    """网盘仅在线文件不算本地占用，但要单独说出来。"""
    target = tmp_path / 'onedrive'
    target.mkdir()
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('网盘目录', str(target)))
    monkeypatch.setattr(
        disk_audit, 'path_size_ex',
        lambda *a, **k: {'bytes': 0, 'denied': False, 'truncated': False,
                         'cloud_bytes': 8 * 1024 ** 3})

    items, _ = disk_audit.scan_known(root=str(tmp_path))
    assert len(items) == 1
    assert items[0]['size'] == 0
    assert items[0]['cloud_bytes'] == 8 * 1024 ** 3
    assert any('仅在线' in e for e in items[0]['evidence'])


# ---------------------------------------------------------------- 盘根大块头
def test_scan_root_big_reports_system_files(tmp_path):
    _touch(tmp_path / 'hiberfil.sys', 4096)
    _touch(tmp_path / 'pagefile.sys', 2048)
    items = disk_audit.scan_root_big(root=str(tmp_path))

    by_name = {i['path'].rsplit(os.sep, 1)[-1]: i for i in items}
    assert set(by_name) == {'hiberfil.sys', 'pagefile.sys'}
    for item in items:
        assert item['level'] == 'D'
        assert item['source'] == 'rootfile'
        assert item['advice'] and item['evidence']


def test_scan_root_big_skips_absent_files(tmp_path):
    # 没建 swapfile.sys —— 不该凭空出现一条
    assert disk_audit.scan_root_big(root=str(tmp_path)) == []


def test_root_system_files_shape():
    for name, rule in disk_audit.ROOT_SYSTEM_FILES.items():
        assert rule['level'] == 'D', f'{name} 属于「不能删」档'
        assert rule['label'] and rule['what'] and rule['advice']
        assert rule['evidence']


# ---------------------------------------------------------------- 系统结构占用（E 级）
def _system_rule(label, path):
    return [{
        'label': label, 'hints': [('literal', path)],
        'what': '测试条目', 'advice': '测试建议', 'evidence': ['测试规则'],
    }]


def test_scan_system_dirs_reports_level_e(tmp_path, monkeypatch):
    """系统本体要出现在报告里，而且标成「动不得」而不是「可清理」。"""
    win = tmp_path / 'Windows'
    _touch(win / 'System32' / 'a.dll', 4096)
    monkeypatch.setattr(disk_audit, 'SYSTEM_DIRS',
                        _system_rule('Windows 本体', str(win)))

    root = os.path.splitdrive(str(tmp_path))[0] + '/'
    items = disk_audit.scan_system_dirs(root=root)
    assert len(items) == 1
    item = items[0]
    assert item['level'] == 'E'
    assert item['action'] == 'keep'      # 不能删，也不能搬
    assert item['size'] >= 4096
    assert item['source'] == 'system'


def test_scan_system_dirs_skips_hardlink_dirs(tmp_path, monkeypatch):
    """WinSxS / Installer 里是硬链接，算进来体积会虚高好几倍。

    实测同一条目录：含硬链接 44.8G / 30.4 秒，跳过之后 10.0G / 0.2 秒。
    """
    win = tmp_path / 'Windows'
    _touch(win / 'System32' / 'a.dll', 1000)
    _touch(win / 'WinSxS' / 'big.dll', 100_000)
    _touch(win / 'Installer' / 'msi.dat', 50_000)
    monkeypatch.setattr(disk_audit, 'SYSTEM_DIRS',
                        _system_rule('Windows 本体', str(win)))

    root = os.path.splitdrive(str(tmp_path))[0] + '/'
    items = disk_audit.scan_system_dirs(root=root)
    assert items[0]['size'] == 1000      # 只剩 System32 里那一个文件


def test_scan_system_dirs_ignores_other_drive(tmp_path, monkeypatch):
    """Program Files 装在别的盘时，不该算进这个盘的结构占用。"""
    here = tmp_path / 'Program Files'
    _touch(here / 'app.exe', 2048)
    monkeypatch.setattr(disk_audit, 'SYSTEM_DIRS',
                        _system_rule('已装软件', str(here)))

    assert disk_audit.scan_system_dirs(root='Z:/') == []


def test_system_dirs_shape():
    """规则表当数据钉住形状：每项都得说清是什么、为什么动不得。"""
    assert disk_audit.SYSTEM_DIRS
    for rule in disk_audit.SYSTEM_DIRS:
        assert rule['label'] and rule['hints']
        assert rule['what'] and rule['advice'] and rule['evidence']
        assert 'level' not in rule       # 等级由扫描函数统一给 E，不散落在表里


def test_hardlink_dirs_are_excluded():
    """剪枝集合要覆盖已知的硬链接目录，漏一个体积就虚高一截。"""
    for name in ('winsxs', 'installer', 'assembly', 'driverstore'):
        assert name in disk_audit.SYSTEM_SKIP_DIRS


# ---------------------------------------------------------------- 汇总
def test_summary_line_mentions_levels_and_free():
    result = {
        'level_bytes': {'A': 2 * 1024 ** 3, 'B': 1024 ** 3},
        'free': 5 * 1024 ** 3,
    }
    line = disk_audit.summary_line(result)
    assert 'A级' in line and 'B级' in line and '剩余' in line


def test_summary_line_mentions_system_total():
    """系统本体单独说一句，别让用户把它算进「能清多少」。"""
    result = {
        'level_bytes': {'A': 10, 'B': 0, 'C': 0, 'D': 0, 'E': 100},
        'free': 5 * 1024 ** 3,
    }
    line = disk_audit.summary_line(result)
    assert '系统本体' in line
    assert 'E级' not in line


def test_summary_line_flags_truncated_items():
    """没量完的项要在总结里点出来，否则用户会把偏小的数字当真。"""
    result = {
        'level_bytes': {'B': 1024 ** 3}, 'free': None,
        'items': [{'truncated': True}, {'truncated': False}],
    }
    line = disk_audit.summary_line(result)
    assert '没量完' in line


def test_summary_line_empty():
    assert disk_audit.summary_line({'level_bytes': {}, 'free': None}) == \
        '没有发现明显的占用大户'
    assert disk_audit.summary_line(None) == '体检失败'


# ---------------------------------------------------------------- 水位线 / 动作
def test_disk_health_thresholds():
    g = 1024 ** 3
    assert disk_audit.disk_health(100 * g, 30 * g)['label'] == '健康'
    assert disk_audit.disk_health(100 * g, 20 * g)['label'] == '关注'
    assert disk_audit.disk_health(100 * g, 12 * g)['label'] == '偏紧'
    assert disk_audit.disk_health(100 * g, 5 * g)['label'] == '危险'


def test_disk_health_without_numbers_returns_none():
    assert disk_audit.disk_health(None, None) is None
    assert disk_audit.disk_health(0, 0) is None


def test_root_system_files_declare_action():
    """休眠/页面文件不能被建议「清理」，动作只能是关或搬。"""
    acts = {n: r.get('action')
            for n, r in disk_audit.ROOT_SYSTEM_FILES.items()}
    assert acts['hiberfil.sys'] == 'disable'
    assert acts['pagefile.sys'] == 'move'
    assert acts['swapfile.sys'] == 'keep'
    assert 'clean' not in acts.values()


def test_action_table_is_consistent():
    assert disk_audit.ACTION_BY_LEVEL['A'] == 'clean'
    assert disk_audit.ACTION_BY_LEVEL['D'] == 'move'
    assert set(disk_audit.ACTION_BY_LEVEL.values()) <= set(
        disk_audit.ACTION_TEXT)
    for rule in disk_audit.KNOWN_RULES:
        action = rule.get('action')
        if action is not None:
            assert action in disk_audit.ACTION_TEXT, rule['label']


# ---------------------------------------------------------------- 规则表自检
def test_known_rules_shape():
    """规则表是数据，写错了会在运行时静默失效，这里钉住基本形状。"""
    for rule in disk_audit.KNOWN_RULES:
        assert rule['level'] in ('A', 'B', 'C')
        assert rule['label'] and rule['what'] and rule['advice']
        assert rule['hints'], f'{rule["label"]} 没有位置提示'
        for hint in rule['hints']:
            assert hint[0] in ('env', 'envjoin', 'windir', 'known',
                               'knownjoin', 'home', 'literal')


def test_pattern_rules_shape():
    for name, rule in disk_audit.PATTERN_RULES.items():
        assert rule['level'] in ('A', 'B', 'C')
        assert rule['label'] and rule['advice']
        assert name == name.lower(), '模式表的键必须是全小写'
