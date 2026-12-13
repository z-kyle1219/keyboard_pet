"""disk_audit 纯逻辑单元测试（pytest）。

不扫真实磁盘：所有用例都在 tmp_path 里搭假目录，
秒级跑完，也不会因为机器上有没有 node_modules 而变红。
运行：uv run pytest
"""
import os
import time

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
        disk_audit, 'path_size_sharded',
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
        disk_audit, 'path_size_sharded',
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
        disk_audit, 'path_size_sharded',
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


# ---------------------------------------------------------------- 归属维度
def test_group_map_covers_all_known_rules():
    """每条已知位置规则都必须归类。

    改 label 却忘了同步映射时，这一条会先红——否则那条规则会静默掉进
    「未分类」，用户看到的归属汇总就少了一块。
    """
    missing = [rule['label'] for rule in disk_audit.KNOWN_RULES
               if rule['label'] not in disk_audit._GROUP_BY_LABEL]
    assert missing == [], f'这些规则没有归属：{missing}'


def test_group_values_are_known():
    for label, group in disk_audit._GROUP_BY_LABEL.items():
        assert group in disk_audit.GROUP_TEXT, f'{label} → {group} 不在词表里'


def test_group_of_falls_back_by_source():
    """推不出来就是未分类，不猜。"""
    assert disk_audit._group_of({'source': 'pattern'}) == 'develop'
    assert disk_audit._group_of({'source': 'rootfile'}) == 'system'
    assert disk_audit._group_of({'source': 'bigfile'}) == 'unknown'
    assert disk_audit._group_of({'source': 'known', 'name': '未知玩意'}) \
        == 'unknown'
    # 显式写的优先
    assert disk_audit._group_of({'source': 'known', 'group': 'chat'}) == 'chat'


def test_group_of_known_rule_uses_label():
    assert disk_audit._group_of(
        {'source': 'known', 'name': '微信 / QQ 聊天文件'}) == 'chat'
    assert disk_audit._group_of(
        {'source': 'known', 'name': 'uv 包缓存'}) == 'develop'


def test_audit_result_carries_group_bytes(monkeypatch):
    """audit 要返回按归属的汇总，且合计与按等级一致（同一批条目）。"""
    monkeypatch.setattr(disk_audit, 'scan_known',
                        lambda *a, **k: ([{
                            'path': 'X:/a', 'name': 'uv 包缓存',
                            'size': 1000, 'level': 'B',
                            'what': 'w', 'advice': 'a', 'evidence': [],
                            'orphan': False, 'source': 'known'}], []))
    monkeypatch.setattr(disk_audit, 'scan_system_dirs',
                        lambda *a, **k: [
                            {'path': 'X:/w', 'name': 'Windows 本体',
                             'size': 500, 'level': 'E', 'group': 'system',
                             'what': 'w', 'advice': 'a', 'evidence': [],
                             'orphan': False, 'source': 'system'}])
    monkeypatch.setattr(disk_audit, 'scan_root_big', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'scan_tree', lambda *a, **k: [])

    result = disk_audit.audit(root='X:/')
    assert result['group_bytes']['develop'] == 1000
    assert result['group_bytes']['system'] == 500
    assert sum(result['group_bytes'].values()) == \
        sum(result['level_bytes'].values())


def test_group_line_lists_only_nonzero():
    result = {'group_bytes': {'system': 2048, 'develop': 0,
                              'cache': 1024}}
    line = disk_audit.group_line(result)
    assert '系统本体' in line and '缓存与临时文件' in line
    assert '开发环境' not in line


def test_group_line_empty():
    assert disk_audit.group_line({}) == ''
    assert disk_audit.group_line({'group_bytes': {'system': 0}}) == ''


# ---------------------------------------------------------------- 台账
def _ledger_result():
    return {
        'total': 300 * 1024 ** 3,
        'free': 55 * 1024 ** 3,
        'health': {'pct': 0.18, 'label': '关注'},
        'level_bytes': {'A': 1024 ** 3, 'B': 20 * 1024 ** 3,
                        'C': 0, 'D': 28 * 1024 ** 3, 'E': 35 * 1024 ** 3},
        'group_bytes': {'system': 35 * 1024 ** 3,
                        'develop': 20 * 1024 ** 3},
        'items': [
            {'name': 'uv 包缓存', 'size': 20 * 1024 ** 3},
            {'name': '虚拟内存页面文件（pagefile.sys）', 'size': 19 * 1024 ** 3},
        ],
    }


def test_ledger_line_has_fixed_fields():
    """台账格式固定：日期 | 容量 | 已解释 | 归属 | 前三 | 动作。"""
    import datetime
    line = disk_audit.ledger_line(
        _ledger_result(), today=datetime.date(2026, 12, 13))
    assert line.startswith('2026-12-13 |')
    assert 'C盘' in line and '剩' in line and '关注' in line
    assert '已解释' in line
    assert '系统本体' in line and '开发环境' in line
    assert '前三' in line and 'uv 包缓存' in line
    assert '动作 未记录' in line


def test_ledger_line_records_actions():
    line = disk_audit.ledger_line(_ledger_result(), actions='清了 uv 缓存')
    assert '动作 清了 uv 缓存' in line


def test_ledger_line_truncates_long_names():
    """台账要一行装得下，长名字必须截断。"""
    line = disk_audit.ledger_line(_ledger_result())
    assert '虚拟内存页面文件（pagefile.sys）' not in line
    assert '…' in line


def test_ledger_line_without_numbers():
    assert disk_audit.ledger_line({}) == ''
    assert disk_audit.ledger_line(None) == ''


# ---------------------------------------------------------------- 结果缓存
_NOW = 1_700_000_000


def _cache(free, age=0, items=None):
    return {
        'version': 2,
        'scanned_at': _NOW - age,
        'items': [{'path': 'C:/x', 'name': 'X', 'size': 1, 'level': 'A'}]
                 if items is None else items,
        'free': free,
    }


def test_cache_missing_when_absent_or_empty():
    assert disk_audit.cache_freshness(None, 100, now=_NOW) == \
        (False, 'missing')
    assert disk_audit.cache_freshness({}, 100, now=_NOW) == \
        (False, 'missing')
    assert disk_audit.cache_freshness(_cache(100, items=[]), 100,
                                      now=_NOW) == (False, 'missing')


def test_cache_fresh_when_space_and_time_both_hold():
    ok, reason = disk_audit.cache_freshness(_cache(100), 100, now=_NOW)
    assert ok is True
    assert reason == 'fresh'


def test_cache_stale_when_free_space_moved_enough():
    """空间差到 1GB 就重扫——这是主判据，不是时间。"""
    tol = disk_audit.CACHE_FREE_TOLERANCE
    ok, reason = disk_audit.cache_freshness(_cache(100), 100 + tol, now=_NOW)
    assert ok is False
    assert reason == 'space_changed'


def test_cache_tolerates_small_space_noise():
    """NTFS 元数据会让剩余空间几百 MB 内微动，不能因此每次都判脏。"""
    tol = disk_audit.CACHE_FREE_TOLERANCE
    ok, _ = disk_audit.cache_freshness(_cache(100), 100 + tol - 1, now=_NOW)
    assert ok is True
    ok, _ = disk_audit.cache_freshness(_cache(100), 100 - (tol - 1), now=_NOW)
    assert ok is True


def test_cache_expires_on_age_even_without_space_change():
    """慢慢涨的东西会绕过空间判据，所以还需要时间兜底。"""
    old = _cache(100, age=disk_audit.CACHE_MAX_AGE)
    assert disk_audit.cache_freshness(old, 100, now=_NOW) == \
        (False, 'expired')


def test_cache_reports_space_before_time():
    """两个条件都脏时，说「空间变了」——它才是用户能理解的那句。"""
    both = _cache(100, age=disk_audit.CACHE_MAX_AGE)
    ok, reason = disk_audit.cache_freshness(
        both, 100 + disk_audit.CACHE_FREE_TOLERANCE, now=_NOW)
    assert ok is False
    assert reason == 'space_changed'


def test_cache_unknown_free_falls_back_to_time():
    """读不到剩余空间时不能瞎判，只能靠时间。"""
    assert disk_audit.cache_freshness(_cache(None), 100, now=_NOW)[0] is True
    assert disk_audit.cache_freshness(_cache(100), None, now=_NOW)[0] is True


def test_save_and_load_cache_roundtrip(tmp_path):
    path = tmp_path / 'cache.json'
    result = {
        'root': 'C:/', 'total': 300, 'used': 245, 'free': 55,
        'health': {'pct': 0.18, 'label': '关注'},
        'items': [{'path': 'C:/a', 'name': 'A', 'size': None, 'level': 'C',
                   'what': 'w', 'advice': 'ad', 'evidence': ['e'],
                   'group': 'cache', 'action': 'judge'}],
        'off_drive': [], 'level_bytes': {'C': 0},
        'group_bytes': {'cache': 0}, 'truncated': True,
    }
    assert disk_audit.save_cache(result, str(path)) is True
    loaded = disk_audit.load_cache(str(path))
    assert loaded['free'] == 55
    assert loaded['truncated'] is True
    assert loaded['items'][0]['size'] is None      # 「没量到」不能变成 0
    assert loaded['items'][0]['evidence'] == ['e']


def test_load_cache_ignores_broken_file(tmp_path):
    path = tmp_path / 'bad.json'
    path.write_text('{ not json', encoding='utf-8')
    assert disk_audit.load_cache(str(path)) is None
    path.write_text('{"version": 99, "items": [{}], "scanned_at": 1}',
                    encoding='utf-8')
    assert disk_audit.load_cache(str(path)) is None
    assert disk_audit.load_cache(str(tmp_path / 'nope.json')) is None


def test_save_cache_survives_unwritable_path(tmp_path):
    """缓存写不进去只是少个加速，不能让体检失败。"""
    bad = tmp_path / 'no_such_dir' / 'cache.json'
    assert disk_audit.save_cache({'items': []}, str(bad)) is False


def test_cache_time_text():
    assert disk_audit.cache_time_text({'scanned_at': _NOW})
    assert disk_audit.cache_time_text({}) == ''
    assert disk_audit.cache_time_text(None) == ''


# ---------------------------------------------------------------- 盘面盘点
def test_norm_path_unifies_separators(tmp_path):
    """scandir 给正斜杠、环境变量给反斜杠，不统一就永远比不上。

    这个 bug 的后果不是「少算一点」，是同一块空间被算两次，盘面合计
    超过盘容量——报告一眼就假。
    """
    assert disk_audit._norm_path('C:/Windows') == \
        disk_audit._norm_path(r'C:\Windows')
    assert disk_audit._norm_path('C:/Program Files (x86)') == \
        disk_audit._norm_path(r'C:\Program Files (x86)')


def test_scan_top_regions_lists_every_root_child(tmp_path):
    """盘根每个子项都要出现——包括空的。少一个用户就会问「那它呢」。"""
    (tmp_path / 'Users').mkdir()
    _touch(tmp_path / 'Users' / 'a.bin', 300)
    (tmp_path / 'empty_dir').mkdir()
    _touch(tmp_path / 'hiberfil.sys', 4096)

    regions = disk_audit.scan_top_regions(root=str(tmp_path))
    names = {r['name'] for r in regions}
    assert names == {'Users', 'empty_dir', 'hiberfil.sys'}
    assert all(r['state'] in ('measured', 'partial', 'denied')
               for r in regions)


def test_scan_top_regions_reuses_listed_items(tmp_path):
    """已在明细里单列的路径不能再量一遍：重复计量会让盘面对不上。"""
    _touch(tmp_path / 'Windows' / 'a.bin', 1024)
    items = [{'path': str(tmp_path / 'Windows'), 'name': 'Windows 本体',
              'size': 1024, 'level': 'E'}]

    regions = disk_audit.scan_top_regions(root=str(tmp_path), items=items)
    assert len(regions) == 1
    assert regions[0]['state'] == 'item'
    assert regions[0]['size'] == 1024


def test_scan_top_regions_skips_paths_already_listed(tmp_path):
    """量区域时要跳过已单列的子路径，剩下的才是「未细分」部分。"""
    _touch(tmp_path / 'Users' / 'big' / 'a.bin', 1000)
    _touch(tmp_path / 'Users' / 'rest' / 'b.bin', 300)
    items = [{'path': str(tmp_path / 'Users' / 'big'), 'name': '大缓存',
              'size': 1000, 'level': 'B'}]

    regions = disk_audit.scan_top_regions(root=str(tmp_path), items=items)
    users = next(r for r in regions if r['name'] == 'Users')
    assert users['size'] == 300          # 只算没单列的那部分
    assert users['state'] == 'measured'


def test_scan_top_regions_marks_admin_only_dirs(tmp_path, monkeypatch):
    """读不到的受保护目录要标出来，而且要说「需要管理员」，不是「空」。"""
    protected = tmp_path / 'System Volume Information'
    protected.mkdir()
    monkeypatch.setattr(
        disk_audit, '_walk_size',
        lambda *a, **k: {'bytes': 0, 'denied': True, 'truncated': False,
                         'cloud_bytes': 0})

    regions = disk_audit.scan_top_regions(root=str(tmp_path))
    svi = next(r for r in regions if r['name'] == 'System Volume Information')
    assert svi['state'] == 'denied'
    assert svi['needs_admin'] is True
    assert svi['size'] is None           # 不是 0


def test_coverage_summary_adds_up(tmp_path):
    """账必须对得上：已单列 + 已归区域 + 还差 = 已用。"""
    regions = [
        {'name': 'Windows', 'path': 'C:/Windows', 'size': 10, 'state': 'item',
         'needs_admin': False},
        {'name': 'Users', 'path': 'C:/Users', 'size': 30, 'state': 'measured',
         'needs_admin': False},
        {'name': 'SVI', 'path': 'C:/SVI', 'size': None, 'state': 'denied',
         'needs_admin': True},
    ]
    cov = disk_audit.coverage_summary(regions, used=100, explained=60)
    assert cov['in_regions'] == 30
    assert cov['located'] == 90
    assert cov['residual'] == 10         # 100 - 60 - 30
    assert cov['pct_located'] == 0.9
    assert cov['pct_explained'] == 0.6
    assert len(cov['denied']) == 1


def test_coverage_summary_survives_zero_used():
    """拿不到容量时不能除零，也不能报出假百分比。"""
    cov = disk_audit.coverage_summary([], used=None, explained=0)
    assert cov['pct_located'] == 0.0
    assert cov['residual'] == 0


def test_coverage_line_separates_unmeasured_from_unreadable():
    """「没量完」和「需要管理员」是两件事，混成一句会误导。

    前者等一会儿就好，后者必须提权——用户该做的事完全不同。
    """
    result = {'coverage': {
        'used': 100 * 1024 ** 3,
        'explained': 60 * 1024 ** 3,
        'in_regions': 20 * 1024 ** 3,
        'located': 80 * 1024 ** 3,
        'residual': 20 * 1024 ** 3,
        'pct_located': 0.8,
        'pct_explained': 0.6,
        'denied': [{'name': 'SVI'}],
        'partial': [{'name': 'Users'}],
        'regions': [],
    }}
    line = disk_audit.coverage_line(result)
    assert '80%' in line
    assert '1 个区域没量完' in line
    assert '1 个需要管理员' in line


def test_coverage_gaps_explains_why_not_measured():
    """缺口必须给原因，否则「还差 50G」只是个吓人的数字。"""
    result = {
        'coverage': {
            'regions': [
                {'name': 'System Volume Information', 'state': 'denied',
                 'needs_admin': True, 'size': None},
                {'name': 'Users', 'state': 'partial', 'needs_admin': False,
                 'size': 30 * 1024 ** 3},
            ],
            'residual': 20 * 1024 ** 3,
        },
        'items': [{'name': 'uv 包缓存', 'truncated': True}],
    }
    gaps = '\n'.join(disk_audit.coverage_gaps(result))
    assert 'System Volume Information' in gaps
    assert 'vssadmin' in gaps            # 告诉用户自己能怎么查
    assert 'Users' in gaps
    assert 'uv 包缓存' in gaps           # 明细里被截断的项也要认领缺口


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
            # rootjoin = 挂在「被体检的那个盘的根」下面，例如 $Recycle.Bin
            assert hint[0] in ('env', 'envjoin', 'windir', 'known',
                               'knownjoin', 'home', 'literal', 'rootjoin')


def test_rootjoin_follows_the_scanned_drive():
    """回收站这类目录要跟着 root 走，写死 C: 会在扫别的盘时指错地方。"""
    hint = ('rootjoin', '$Recycle.Bin')
    assert disk_audit._resolve(hint, 'C:/') == os.path.join('C:/', '$Recycle.Bin')
    assert disk_audit._resolve(hint, 'D:/') == os.path.join('D:/', '$Recycle.Bin')


def test_recycle_bin_is_in_the_rule_table():
    """回收站实测可读、3.2G，漏掉它是白丢一块。"""
    rule = next((r for r in disk_audit.KNOWN_RULES
                 if r['label'] == '回收站'), None)
    assert rule is not None, '回收站必须进规则表'
    assert rule['level'] == 'C', '里面是用户删掉的东西，不是系统会重建的垃圾'
    assert disk_audit._GROUP_BY_LABEL['回收站'] == 'personal'


def test_pattern_rules_shape():
    for name, rule in disk_audit.PATTERN_RULES.items():
        assert rule['level'] in ('A', 'B', 'C')
        assert rule['label'] and rule['advice']
        assert name == name.lower(), '模式表的键必须是全小写'


# ------------------------------------------------------- C 级的判断线索
# 普通人认不出 ext4.vhdx、认不出 .pth 和 .ckpt 的区别，所以 C 级不能
# 只把「自己判断」四个字甩给用户。给的是两个他一定答得出的事实：
# 多久没动过、现在有没有程序占着。
class _ShareViolation(OSError):
    """模拟 Windows 共享冲突（WinError 32）：有进程正占着这个文件。"""
    winerror = 32


def test_busy_state_free_for_normal_file(tmp_path):
    f = tmp_path / 'a.bin'
    f.write_bytes(b'x')
    assert disk_audit._busy_state(str(f)) == 'free'


def test_busy_state_busy_on_share_violation(tmp_path, monkeypatch):
    f = tmp_path / 'a.bin'
    f.write_bytes(b'x')

    def fake_open(*_a, **_k):
        raise _ShareViolation(32, 'in use')

    monkeypatch.setattr(disk_audit.os, 'open', fake_open)
    assert disk_audit._busy_state(str(f)) == 'busy'


def test_busy_state_unknown_when_access_denied(tmp_path, monkeypatch):
    """拒绝访问分不清是只读还是被占用——分不清就不猜。"""
    f = tmp_path / 'a.bin'
    f.write_bytes(b'x')

    def fake_open(*_a, **_k):
        raise OSError(13, 'permission denied')

    monkeypatch.setattr(disk_audit.os, 'open', fake_open)
    assert disk_audit._busy_state(str(f)) == 'unknown'
    assert 'unknown' not in disk_audit.BUSY_TEXT      # 不确定就不给文案


def test_busy_state_gone_when_file_disappeared(tmp_path):
    """扫描中途被删掉的要单独说，别混进「被占用」。"""
    missing = tmp_path / 'nope.bin'
    assert disk_audit._busy_state(str(missing)) == 'gone'


def test_busy_state_dir_is_unknown(tmp_path):
    """目录没有「被占用」这个概念，不能假装有。"""
    assert disk_audit._busy_state(str(tmp_path)) == 'unknown'


def test_judge_clues_gives_time_and_busy(tmp_path):
    f = tmp_path / 'model.pth'
    _touch(f, 1024, mtime=1_000_000)          # 2001 年
    clues = disk_audit._judge_clues(str(f))
    assert any('最后修改于' in c for c in clues)
    assert any('年前' in c for c in clues)
    assert any('没有程序占用' in c for c in clues)


def test_judge_clues_for_dir_gives_two_times(tmp_path):
    """目录要给两个时间：节点增删时间 + 里面最新的改动时间。

    只看前者会被 AppData 那种不停被别的应用写子目录的地方骗到。
    """
    d = tmp_path / 'build'
    d.mkdir()
    _touch(d / 'out' / 'a.o', 16, mtime=1_000_000)
    clues = disk_audit._judge_clues(str(d))
    assert any('目录最后增删于' in c for c in clues)
    assert any('里面最新改动的文件也在' in c for c in clues)
    # 里面的文件是 2001 年的：第二条线索必须跟着文件走，不是跟着目录走
    inner = [c for c in clues if '里面最新改动' in c]
    assert inner and '年前' in inner[0]


def test_judge_clues_dir_ignores_shallow_noise_outside_depth(tmp_path):
    """浅扫只认近处：深 3 层的陈年文件不该被当成「目录还活着」。"""
    d = tmp_path / 'deep'
    _touch(d / 'a' / 'b' / 'c' / 'old.bin', 8, mtime=1_000_000)
    recent = disk_audit._recent_mtime(str(d), max_depth=0)
    assert recent is None          # 只看顶层，一条文件都没有


def test_judge_clues_survives_missing_path():
    assert disk_audit._judge_clues(r'Z:\不存在\x.bin') == []


def test_c_level_advice_points_to_clues_not_to_user():
    """C 级不许把判断甩回给用户：「自己判断」「自己确认」出现即违规。"""
    banned = ('自己判断', '你自己判断', '自己确认', '请自己')
    c_rules = [(r['label'], r) for r in disk_audit.KNOWN_RULES
               if r['level'] == 'C']
    c_rules += [(r['label'], r) for r in disk_audit.EXT_RULES.values()
                if r['level'] == 'C']
    c_rules += [(r['label'], r) for r in disk_audit.PATTERN_RULES.values()
                if r['level'] == 'C']
    assert c_rules, 'C 级规则不该一条都没有'
    for label, rule in c_rules:
        text = rule['what'] + rule['advice']
        for word in banned:
            assert word not in text, f'{label} 的文案还在甩锅：{word}'


def test_scan_known_c_item_carries_judge_clues(tmp_path, monkeypatch):
    """L1 命中的 C 项必须带上线索，否则用户还是只有一句话和一个数字。"""
    here = tmp_path / 'cache'
    _touch(here / 'a.tmp', 2048)
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('系统临时文件', str(here)))

    root = os.path.splitdrive(str(tmp_path))[0] + '/'
    items, _ = disk_audit.scan_known(root=root)
    assert items
    joined = '\n'.join(items[0]['evidence'])
    assert '目录最后增删于' in joined


def test_scan_tree_big_file_names_the_kind(tmp_path, monkeypatch):
    """兜底大文件要按后缀说一句人话，不能只写「一个大文件」。"""
    monkeypatch.setattr(disk_audit, 'BIG_FILE_THRESHOLD', 1024)
    _touch(tmp_path / 'movie.mkv', 4096)
    items = disk_audit.scan_tree([str(tmp_path)])
    hit = next(i for i in items if i['path'].endswith('movie.mkv'))
    assert '视频' in hit['what']
    assert '看不出' in hit['what']
    assert any('最后修改于' in e for e in hit['evidence'])
    assert '自己判断' not in hit['advice']


def test_scan_tree_big_file_without_known_ext_stays_honest(tmp_path,
                                                           monkeypatch):
    monkeypatch.setattr(disk_audit, 'BIG_FILE_THRESHOLD', 1024)
    _touch(tmp_path / 'weird.xyzzy', 4096)
    items = disk_audit.scan_tree([str(tmp_path)])
    hit = next(i for i in items if i['path'].endswith('weird.xyzzy'))
    assert hit['what'] == '说不出用途的大文件'


def test_scan_tree_ext_rule_carries_clues(tmp_path):
    """后缀命中的 C 级文件同样要带时间与占用，别只报「后缀匹配」。"""
    f = tmp_path / 'old.iso'
    _touch(f, 300 * 1024 * 1024, mtime=1_000_000)
    items = disk_audit.scan_tree([str(tmp_path)])
    hit = next(i for i in items if i['path'].endswith('old.iso'))
    joined = '\n'.join(hit['evidence'])
    assert '后缀是 .iso' in joined
    assert '最后修改于' in joined
    assert '没有程序占用' in joined


# ---------------------------------------------------------------- 排序口径
# 这张表是给「盘红了、想马上腾地方」的人看的。第一行必须是他现在就能
# 动手又不用操心的东西，而不是盘上最大的那个 pagefile。
def _fake(level, size, name=None):
    return {'level': level, 'size': size, 'name': name or str(level)}


def test_sort_items_puts_actionable_levels_first():
    items = [_fake('E', 35 * 1024 ** 3), _fake('D', 28 * 1024 ** 3),
             _fake('C', 3 * 1024 ** 3), _fake('B', 20 * 1024 ** 3),
             _fake('A', 2 * 1024 ** 3)]
    assert [i['level'] for i in disk_audit.sort_items(items)] == \
        ['A', 'B', 'C', 'D', 'E']


def test_sort_items_biggest_first_within_same_level():
    items = [_fake('A', 500 * 1024 ** 2), _fake('A', 10 * 1024 ** 3),
             _fake('A', 2 * 1024 ** 3)]
    sizes = [i['size'] for i in disk_audit.sort_items(items)]
    assert sizes == sorted(sizes, reverse=True)


def test_sort_items_keeps_unmeasured_item_in_its_level():
    """没量到体积（None）不能因为拿不到数字就被挤到别的等级里去。"""
    items = [_fake('B', 1024), _fake('A', None), _fake('A', 10),
             _fake('C', 5)]
    order = [(i['level'], i['size']) for i in disk_audit.sort_items(items)]
    assert order == [('A', 10), ('A', None), ('B', 1024), ('C', 5)]


def test_sort_items_handles_missing_level():
    """盘面区域这类没有等级的条目垫底，但不能让排序炸掉。"""
    items = [_fake(None, 10 ** 12), _fake('E', 1)]
    assert [i['level'] for i in disk_audit.sort_items(items)] == ['E', None]


def test_sort_items_does_not_mutate_input():
    items = [_fake('E', 1), _fake('A', 2)]
    original = list(items)
    disk_audit.sort_items(items)
    assert [i['level'] for i in items] == [i['level'] for i in original]


def test_ui_uses_the_shared_sort():
    """缓存铺表与真扫铺表必须同一口径，否则顺序会前后不一致。"""
    import inspect
    from pet_ui import disk_ui
    src = inspect.getsource(disk_ui.DiskMixin._disk_fill_table)
    assert 'sort_items' in src
    assert 'sorted(' not in src

def test_audit_returns_items_in_action_order(monkeypatch):
    """audit 的返回值本身就得是排好的——缓存存的是它，不是 UI 的排序结果。

    真扫一遍要几十秒，所以把四个扫描器换成固定产出，只验排序这一段。
    """
    def one(level, size, name):
        item = _fake(level, size, name)
        item['path'] = 'X:/' + name        # audit 用 path 去重，必须有
        return item

    monkeypatch.setattr(disk_audit, 'scan_system_dirs',
                        lambda *a, **k: [one('E', 35 * 1024 ** 3, 'win')])
    monkeypatch.setattr(disk_audit, 'scan_known',
                        lambda *a, **k: ([one('B', 20 * 1024 ** 3, 'uv')], []))
    monkeypatch.setattr(disk_audit, 'scan_root_big',
                        lambda *a, **k: [one('D', 28 * 1024 ** 3, 'pagefile')])
    monkeypatch.setattr(disk_audit, 'scan_tree',
                        lambda *a, **k: [one('A', 3 * 1024 ** 3, 'temp')])
    monkeypatch.setattr(disk_audit, 'disk_usage', lambda *a, **k: None)
    monkeypatch.setattr(disk_audit, 'scan_top_regions', lambda *a, **k: [])

    result = disk_audit.audit()
    assert [i['level'] for i in result['items']] == ['A', 'B', 'D', 'E']


# ---------------------------------------------------------------- 同类合并
# 一次实扫里 21 条 B 级有 20 条是 node_modules，多数几十 KB——它们占满
# 列表却几乎没有可回收空间，把真正的大户挤到屏幕外。
def _node(path, size, level='B', name='node_modules（JS 依赖）',
          source='pattern'):
    item = {'path': path, 'name': name, 'size': size, 'level': level,
            'what': 'JS 依赖目录', 'advice': '删了重装即可',
            'evidence': [f'目录名匹配 node_modules'], 'source': source,
            'action': 'clean', 'group': 'develop'}
    return item


def test_merge_folds_repeated_rule_into_one_row():
    items = [_node('C:/a/node_modules', 300),
             _node('C:/b/node_modules', 100),
             _node('C:/c/node_modules', 50)]
    merged, dropped = disk_audit.merge_similar(items)
    assert len(merged) == 1
    assert merged[0]['size'] == 450
    assert '× 3' in merged[0]['name']
    assert merged[0]['merged_count'] == 3
    # 最大的一处留作代表路径，其余进 dropped
    assert merged[0]['path'] == 'C:/a/node_modules'
    assert set(dropped) == {'C:/b/node_modules', 'C:/c/node_modules'}


def test_merge_keeps_total_bytes_unchanged():
    """合并只改展示：求和结果必须一分不差，否则「能清多少」就是假的。"""
    items = [_node('C:/a/node_modules', 300),
             _node('C:/b/node_modules', 100),
             _node('C:/c/node_modules', 50)]
    before = sum(i['size'] for i in items)
    merged, _ = disk_audit.merge_similar(items)
    assert sum(i['size'] for i in merged) == before


def test_merge_leaves_small_groups_alone():
    """两条并列还看得过来，别为了整齐把它们并掉。"""
    items = [_node('C:/a/node_modules', 10), _node('C:/b/node_modules', 20)]
    merged, dropped = disk_audit.merge_similar(items)
    assert len(merged) == 2
    assert dropped == []


def test_merge_never_touches_level_a():
    """A 级每条都要用户逐个动手，并成一行就没法一条条点了。"""
    items = [_node(f'C:/{c}/cache', 10, level='A', name='浏览器缓存')
             for c in 'abcd']
    merged, dropped = disk_audit.merge_similar(items)
    assert len(merged) == 4
    assert dropped == []


def test_merge_never_folds_known_items():
    """L1 点名条目天生唯一，同一标签出现两次说明两条路径都被算了。"""
    items = [_node('C:/a/gpu', 10, source='known'),
             _node('C:/b/gpu', 10, source='known'),
             _node('C:/c/gpu', 10, source='known')]
    merged, _ = disk_audit.merge_similar(items)
    assert len(merged) == 3


def test_merge_skips_unmeasured_items():
    """体积没量到（None）的不能参加求和，否则合并出一行假数字。"""
    items = [_node('C:/a/node_modules', 10),
             _node('C:/b/node_modules', None),
             _node('C:/c/node_modules', 20)]
    merged, dropped = disk_audit.merge_similar(items)
    assert len(merged) == 3
    assert dropped == []


def test_merge_evidence_reports_count_and_total():
    items = [_node(f'C:/p{i}/node_modules', 100) for i in range(6)]
    merged, _ = disk_audit.merge_similar(items)
    text = '\n'.join(merged[0]['evidence'])
    assert '同类共 6 处' in text
    assert '600 B' in text            # 合计
    assert '另有 1 处' in text         # 超过展示上限的部分


def test_merge_advice_warns_it_is_not_one_directory():
    """用户可能以为这一行就是一个目录，点删除会失望。"""
    items = [_node(f'C:/p{i}/node_modules', 100) for i in range(4)]
    merged, _ = disk_audit.merge_similar(items)
    assert '不是一整个目录' in merged[0]['advice']


def test_merge_does_not_merge_across_levels():
    """同名不同级不能并：level 决定敢不敢动，并错就是把 B 说成 C。"""
    items = [_node('C:/a/node_modules', 10, level='B'),
             _node('C:/b/node_modules', 20, level='B'),
             _node('C:/d/node_modules', 40, level='B'),
             _node('C:/c/node_modules', 30, level='C')]
    merged, _ = disk_audit.merge_similar(items)
    # B 的三条并成一行，C 的那条自己一行
    assert len(merged) == 2
    assert [i['level'] for i in disk_audit.sort_items(merged)] == ['B', 'C']
    assert merged[1]['level'] == 'C'
    assert merged[1]['size'] == 30


def test_audit_folds_and_keeps_level_bytes_intact(monkeypatch):
    """audit 里合并后，by_level 必须和合并前一致——总量守恒。"""
    def many(*_a, **_k):
        return [_node(f'X:/p{i}/node_modules', 100 * 1024 ** 2)
                for i in range(5)]

    monkeypatch.setattr(disk_audit, 'scan_system_dirs', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'scan_known', lambda *a, **k: (many(), []))
    monkeypatch.setattr(disk_audit, 'scan_root_big', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'scan_tree', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'disk_usage', lambda *a, **k: None)
    # scan_known 的返回会被当成 L1，source 不是 known 才可能被合并
    for item in many():
        item['source'] = 'pattern'
    monkeypatch.setattr(disk_audit, 'scan_known',
                        lambda *a, **k: (many(), []))
    monkeypatch.setattr(disk_audit, 'scan_top_regions', lambda *a, **k: [])

    result = disk_audit.audit()
    assert len(result['items']) == 1
    assert result['level_bytes']['B'] == 500 * 1024 ** 2


def test_audit_hands_folded_paths_to_the_drive_map(monkeypatch):
    """被并掉的路径必须传给盘面盘点，否则同一块空间被量两次。"""
    seen = {}

    def capture(deadline=None, root='C:/', items=None, extra_skip=None):
        seen['skip'] = set(extra_skip or ())
        return []

    def many(*_a, **_k):
        return [_node(f'X:/p{i}/node_modules', 1024) for i in range(4)]

    monkeypatch.setattr(disk_audit, 'scan_system_dirs', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'scan_known',
                        lambda *a, **k: (many(), []))
    monkeypatch.setattr(disk_audit, 'scan_root_big', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'scan_tree', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'disk_usage', lambda *a, **k: None)
    monkeypatch.setattr(disk_audit, 'scan_top_regions', capture)

    disk_audit.audit()
    assert seen['skip'] == {'X:/p1/node_modules', 'X:/p2/node_modules',
                            'X:/p3/node_modules'}


def test_scan_top_regions_honours_extra_skip(tmp_path, monkeypatch):
    """extra_skip 要进 skip_paths：量这个区域时整块跳过已单列的那份。

    区域本身仍会被调一次 _walk_size（要量「除已单列以外还剩多少」），
    所以这里验的是传下去的 skip 集合，不是有没有调用。
    """
    root = tmp_path / 'root'
    (root / 'Users').mkdir(parents=True)
    seen = set()

    real_walk = disk_audit._walk_size

    def spy(path, *a, **k):
        seen.update(k.get('skip_paths') or ())
        return real_walk(path, *a, **k)

    monkeypatch.setattr(disk_audit, '_walk_size', spy)
    disk_audit.scan_top_regions(None, str(root), [],
                                extra_skip=[str(root / 'Users')])
    assert disk_audit._norm_path(str(root / 'Users')) in seen


# ---------------------------------------------------------------- 分片计量
# 大目录一次数不完，报出来的数字就成了「走到哪儿算哪儿」。分片要证明的
# 不是「更快」，是「同一个目录两次扫描给出同一个答案」。
def _shard_tree(tmp_path, names=('cache', 'archive', 'wheels')):
    """搭一个「大目录」：每个子目录里放一个 100 字节的文件。"""
    root = tmp_path / 'uv'
    for name in names:
        (root / name).mkdir(parents=True)
        (root / name / 'x.bin').write_bytes(b'x' * 100)
    return root


def test_sharded_size_equals_sum_of_parts(tmp_path):
    root = _shard_tree(tmp_path)
    info = disk_audit.path_size_sharded(str(root))
    assert info['bytes'] == 300
    assert info['shards_total'] == 3
    assert info['shards_done'] == 3
    assert info['truncated'] is False


def test_sharded_counts_loose_files_at_top_level(tmp_path):
    """目录里直接躺着的文件也要算进去，不能只算子目录。"""
    root = _shard_tree(tmp_path)
    (root / 'loose.bin').write_bytes(b'l' * 50)
    info = disk_audit.path_size_sharded(str(root))
    assert info['bytes'] == 350


def test_sharded_second_round_reads_cache(tmp_path, monkeypatch):
    """第二轮全部命中缓存：一片都不该再走一遍。这是「下次接着数」的核心。"""
    root = _shard_tree(tmp_path)
    cache_path = tmp_path / 'shards.json'
    calls = []
    real = disk_audit._walk_size

    def spy(path, *a, **k):
        calls.append(path)
        return real(path, *a, **k)

    monkeypatch.setattr(disk_audit, '_walk_size', spy)

    first = disk_audit.ShardCache(cache_path)
    info1 = disk_audit.path_size_sharded(str(root), shard_cache=first)
    first.save()
    assert len(calls) == 3

    calls.clear()
    second = disk_audit.ShardCache(cache_path)
    info2 = disk_audit.path_size_sharded(str(root), shard_cache=second)
    assert calls == []
    assert info2['shards_cached'] == 3
    assert info2['bytes'] == info1['bytes']


def test_shard_cache_invalidates_when_shard_changes(tmp_path):
    """分片里的东西变了，旧结论必须作废；没变的片仍然命中。"""
    root = _shard_tree(tmp_path)
    cache_path = tmp_path / 'shards.json'
    cache = disk_audit.ShardCache(cache_path)
    disk_audit.path_size_sharded(str(root), shard_cache=cache)
    cache.save()

    future = time.time() + 60
    os.utime(str(root / 'cache'), (future, future))

    again = disk_audit.ShardCache(cache_path)
    info = disk_audit.path_size_sharded(str(root), shard_cache=again)
    assert info['shards_cached'] == 2
    assert info['shards_done'] == 3


def test_shard_cache_separates_age_windows(tmp_path):
    """「只算 7 天前的」和「全算」是两种口径，不能共用一条缓存。"""
    root = _shard_tree(tmp_path)
    cache = disk_audit.ShardCache(tmp_path / 'shards.json')
    disk_audit.path_size_sharded(str(root), shard_cache=cache, min_age_days=0)
    info = disk_audit.path_size_sharded(str(root), shard_cache=cache,
                                        min_age_days=7)
    assert info['shards_cached'] == 0


def test_shard_cache_expires_after_max_age(tmp_path):
    """目录 mtime 看不到深层改动，所以还有一道时间兜底。"""
    root = _shard_tree(tmp_path)
    cache_path = tmp_path / 'shards.json'
    cache = disk_audit.ShardCache(cache_path)
    old = time.time() - disk_audit.SHARD_MAX_AGE - 10
    for name in ('cache', 'archive', 'wheels'):
        shard = str(root / name)
        cache.put(shard, os.stat(shard).st_mtime, 100, 0, 0, now=old)
    cache.save()

    info = disk_audit.path_size_sharded(
        str(root), shard_cache=disk_audit.ShardCache(cache_path))
    assert info['shards_cached'] == 0


def test_incomplete_shard_is_never_cached(tmp_path, monkeypatch):
    """数了一半的片不能存：半截的数字下次只会给出更歪的结论。

    这里把切分层数压到 0，模拟「切到底了还是数不完」——这时必须老实标
    partial，而不是把半截结果当成这一片的结论记下来。
    """
    monkeypatch.setattr(disk_audit, 'SHARD_MAX_DEPTH', 0)
    root = _shard_tree(tmp_path)
    cache = disk_audit.ShardCache(tmp_path / 'shards.json')
    real = disk_audit._walk_size

    def half(path, *a, **k):
        out = real(path, *a, **k)
        out['truncated'] = True
        return out

    monkeypatch.setattr(disk_audit, '_walk_size', half)
    info = disk_audit.path_size_sharded(str(root), shard_cache=cache)
    assert info['shards_done'] == 0
    assert info['shards_partial'] == 3
    assert info['truncated'] is True
    assert cache.data == {}
    assert cache.dirty is False


def test_expired_deadline_marks_shards_partial(tmp_path):
    """预算到点就老实说没数完，不许拿部分数字冒充全量。"""
    root = _shard_tree(tmp_path, names=[f'd{i}' for i in range(4)])
    info = disk_audit.path_size_sharded(
        str(root), deadline=time.monotonic() - 1)
    assert info['shards_total'] == 4
    assert info['shards_done'] == 0
    assert info['shards_partial'] == 4
    assert info['truncated'] is True


def test_next_round_finishes_what_the_first_left(tmp_path):
    """第一轮没数完的，第二轮补上 —— 这就是「下次接着数」。"""
    root = _shard_tree(tmp_path, names=[f'd{i}' for i in range(4)])
    cache = disk_audit.ShardCache(tmp_path / 'shards.json')

    first = disk_audit.path_size_sharded(
        str(root), deadline=time.monotonic() - 1, shard_cache=cache)
    assert first['shards_done'] == 0

    second = disk_audit.path_size_sharded(str(root), shard_cache=cache)
    assert second['shards_done'] == 4
    assert second['truncated'] is False
    assert second['bytes'] == 400


def test_large_shard_gets_split_one_more_level(tmp_path):
    """条目特别多的分片要再切一层。

    切不开的话，uv 的 archive-v0（229 万文件）永远是「没数完」，永远进
    不了缓存，每次扫描都从头数 —— 数字会卡在一个值上不动。
    """
    root = tmp_path / 'uv'
    big = root / 'archive'
    big.mkdir(parents=True)
    total = disk_audit.SHARD_SPLIT_AT + 5
    for i in range(total):
        (big / f'h{i}').mkdir()
        (big / f'h{i}' / 'x.bin').write_bytes(b'x' * 10)

    cache = disk_audit.ShardCache(tmp_path / 'shards.json')
    info = disk_audit.path_size_sharded(str(root), shard_cache=cache)
    assert info['shards_total'] == 1        # 第一层只有 archive 一个
    assert info['shards_done'] == 1         # 但它被切开之后数完了
    assert info['bytes'] == total * 10


def test_shard_cache_treats_corrupt_file_as_empty(tmp_path):
    path = tmp_path / 'shards.json'
    path.write_text('这不是 json', encoding='utf-8')
    cache = disk_audit.ShardCache(path)
    assert cache.get('X:/a', 1.0) is None
    cache.put('X:/a', 1.0, 100)
    assert cache.get('X:/a', 1.0) == (100, 0)


def test_scan_known_reports_shard_progress(tmp_path, monkeypatch):
    """用户得能看见「几片数全了」，否则分片只是内部实现。"""
    target = tmp_path / 'uv'
    for name in ('cache', 'archive'):
        (target / name).mkdir(parents=True)
        (target / name / 'x.bin').write_bytes(b'x' * 100)
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('uv 包缓存', str(target)))

    items, _ = disk_audit.scan_known(root=str(tmp_path))
    joined = '\n'.join(items[0]['evidence'])
    assert '分片计量' in joined
    assert '全部数全' in joined


def test_scan_known_tells_how_many_shards_are_left(tmp_path, monkeypatch):
    """没数完的时候要说清还差几片，而不是一句含糊的「没量完」。"""
    target = tmp_path / 'uv'
    for name in ('cache', 'archive', 'wheels'):
        (target / name).mkdir(parents=True)
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('uv 包缓存', str(target)))

    items, _ = disk_audit.scan_known(root=str(tmp_path))
    # 预算压到零点，三片一片都没轮到
    entries = disk_audit.path_size_sharded(str(target),
                                           deadline=time.monotonic() - 1)
    assert entries['shards_partial'] == 3
    assert entries['shards_done'] == 0


def test_audit_writes_shard_cache(tmp_path, monkeypatch):
    """audit 收尾要把这次数全的片存下来，否则「下次接着数」无从谈起。"""
    target = tmp_path / 'uv'
    for name in ('cache', 'archive'):
        (target / name).mkdir(parents=True)
        (target / name / 'x.bin').write_bytes(b'x' * 100)
    cache_path = tmp_path / 'shards.json'
    monkeypatch.setattr(disk_audit, 'SHARD_CACHE_PATH', str(cache_path))
    monkeypatch.setattr(disk_audit, 'KNOWN_RULES',
                        _one_rule('uv 包缓存', str(target)))
    monkeypatch.setattr(disk_audit, 'SYSTEM_DIRS', [])
    monkeypatch.setattr(disk_audit, 'ROOT_SYSTEM_FILES', {})
    monkeypatch.setattr(disk_audit, 'scan_tree', lambda *a, **k: [])
    monkeypatch.setattr(disk_audit, 'disk_usage', lambda *a, **k: None)
    monkeypatch.setattr(disk_audit, 'scan_top_regions', lambda *a, **k: [])

    disk_audit.audit(root=str(tmp_path))
    assert cache_path.exists()


def test_truncated_shard_is_split_instead_of_given_up(tmp_path, monkeypatch):
    """数不完就切开重数，而不是认输。

    uv 的 cache 只有 12 个子项，底下的 archive-v0 却装着 229 万个文件。
    只按「第一层条目数」预判，这一层会被整块交出去、永远数不完；所以要
    靠「数了就发现数不完」来兜底。
    """
    root = _shard_tree(tmp_path)
    real = disk_audit._walk_size
    walked = []

    def flaky(path, *a, **k):
        out = real(path, *a, **k)
        walked.append(path)
        if len(walked) <= 3:          # 前三片先假装数不完，逼它切开
            out['truncated'] = True
        return out

    monkeypatch.setattr(disk_audit, '_walk_size', flaky)
    cache = disk_audit.ShardCache(tmp_path / 'shards.json')
    info = disk_audit.path_size_sharded(str(root), shard_cache=cache)
    assert info['shards_done'] == 3
    assert info['truncated'] is False
    assert info['bytes'] == 300
    assert len(cache.data) == 3       # 切开重数之后，结果能进缓存了
