"""琥珀窗口的交互逻辑测试（不建真窗口）。

vault_ui 是 Mixin，真建 tkinter 窗口要显示器；这里只测两段纯判断：
「该列出哪些条目」和「点哪儿算点中某一行（单击只选中、双击才显示）」，
用假 Listbox 顶替。
"""
import types

import db_vault
from pet_ui.vault_ui import VaultMixin


class _FakeList:
    """只实现 _vault_row_at 用到的那几个方法。"""

    def __init__(self, boxes):
        self._boxes = boxes          # {行号: (x, y, w, h)}
        self._sel = ()
        self.cleared = 0

    def nearest(self, y):
        """按纵向中心找最近的一行（真实 Listbox 也是这个语义）。"""
        best, best_d = 0, None
        for idx, (_x, by, _w, bh) in self._boxes.items():
            d = abs(y - (by + bh / 2))
            if best_d is None or d < best_d:
                best, best_d = idx, d
        return best

    def bbox(self, idx):
        return self._boxes.get(idx)

    def curselection(self):
        return self._sel

    def selection_clear(self, *_args):
        self.cleared += 1
        self._sel = ()

    def selection_set(self, idx):
        self._sel = (idx,)


class _Vault(VaultMixin):
    """最小可用的 Mixin 宿主，把弹窗动作换成计数器。"""

    def __init__(self, query='', rows=None, lb=None):
        self._vault_query = types.SimpleNamespace(get=lambda: query)
        self._vault_rows = rows or []
        self._vault_list = lb
        self.revealed = 0

    def _on_vault_reveal(self):
        self.revealed += 1


def _rec(name):
    return {'id': name, 'name': name}


def _click(y):
    return types.SimpleNamespace(y=y)


# ---------------------------------------------------------------- 列出哪些
def test_empty_query_lists_all_accounts(monkeypatch):
    """打开窗口就该看到全部条目，不必先输关键词。"""
    rows = [_rec('淘宝'), _rec('GitHub')]
    monkeypatch.setattr(db_vault, 'list_accounts', lambda: rows)
    assert _Vault(query='')._vault_build_rows() == rows


def test_blank_query_is_treated_as_empty(monkeypatch):
    """只敲了几个空格，等于没敲。"""
    rows = [_rec('淘宝')]
    monkeypatch.setattr(db_vault, 'list_accounts', lambda: rows)
    assert _Vault(query='   ')._vault_build_rows() == rows


def test_query_still_filters_by_fuzzy_match(monkeypatch):
    """关键词过滤没退化：半截词照样命中。"""
    rows = [_rec('GitHub'), _rec('淘宝')]
    monkeypatch.setattr(db_vault, 'list_accounts', lambda: rows)
    got = _Vault(query='git')._vault_build_rows()
    assert [r['name'] for r in got] == ['GitHub']


def test_query_with_no_hit_returns_nothing(monkeypatch):
    rows = [_rec('淘宝')]
    monkeypatch.setattr(db_vault, 'list_accounts', lambda: rows)
    assert _Vault(query='zzz查不到')._vault_build_rows() == []


# ---------------------------------------------------------------- 点哪儿
def test_click_inside_a_row_only_selects():
    """单击只确认选中，不揭露任何内容（手滑点错不该把密码晾出来）。"""
    lb = _FakeList({0: (0, 0, 200, 20), 1: (0, 20, 200, 20)})
    v = _Vault(rows=[_rec('a'), _rec('b')], lb=lb)
    v._on_vault_click(_click(25))
    assert lb.curselection() == (1,)
    assert v.revealed == 0


def test_double_click_selects_and_reveals():
    """双击才解密显示，并把该行同时设为选中。"""
    lb = _FakeList({0: (0, 0, 200, 20), 1: (0, 20, 200, 20)})
    v = _Vault(rows=[_rec('a'), _rec('b')], lb=lb)
    v._on_vault_double(_click(25))
    assert lb.curselection() == (1,)
    assert v.revealed == 1


def test_double_click_on_blank_space_does_nothing():
    """点空白即便被算作双击，也不该弹别条目的密码、也不改选中。"""
    lb = _FakeList({0: (0, 0, 200, 20)})
    v = _Vault(rows=[_rec('a')], lb=lb)
    v._on_vault_double(_click(60))
    assert v.revealed == 0
    assert lb.curselection() == ()


def test_click_on_blank_space_does_nothing():
    """点两行之间的空白，不该选中任何一行。"""
    lb = _FakeList({0: (0, 0, 200, 20)})
    v = _Vault(rows=[_rec('a')], lb=lb)
    v._on_vault_click(_click(60))
    assert lb.curselection() == ()


def test_click_with_empty_list_does_nothing():
    v = _Vault(rows=[], lb=_FakeList({}))
    v._on_vault_click(_click(10))
    assert v.revealed == 0


def test_click_keeps_existing_selection():
    """已经选中的行再点一次，不该白清一遍选中。"""
    lb = _FakeList({0: (0, 0, 200, 20)})
    lb._sel = (0,)
    v = _Vault(rows=[_rec('a')], lb=lb)
    v._on_vault_click(_click(10))
    assert lb.cleared == 0
    assert v.revealed == 0
