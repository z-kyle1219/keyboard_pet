"""静默窗口：程序自己模拟的按键不能算进键盘统计。

自动粘贴要发一次 Ctrl+V（ctrl↓ v↓ v↑ ctrl↑ 四次事件），
如果照常计数，用户按一下热键会凭空多出四次击键。这里锁住这个口径。
"""
import time

import pytest

import db
import tracker


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', str(tmp_path / 'mute_test.db'))
    return db


class FakeKey:
    def __init__(self, char):
        self.char = char
        self.name = None


def _manager(fixed_day='2026-12-13'):
    return tracker.CountManager(now_fn=lambda: fixed_day)


def test_normal_key_is_counted(temp_db):
    m = _manager()
    m.increment(FakeKey('a'))
    assert m.current_count() == 1


def test_muted_key_is_not_counted(temp_db):
    m = _manager()
    m.mute(0.2)
    for ch in ('ctrl', 'v', 'v', 'ctrl'):
        m.increment(FakeKey(ch))
    assert m.current_count() == 0
    assert m.snapshot_keys() == {}


def test_counting_resumes_after_window(temp_db):
    m = _manager()
    m.mute(0.05)
    m.increment(FakeKey('a'))
    time.sleep(0.06)
    assert not m.muted()
    m.increment(FakeKey('a'))
    assert m.current_count() == 1


def test_mute_never_shortens_an_open_window(temp_db):
    """连续两次粘贴时，后一次不该把前一次还没走完的窗口截短。"""
    m = _manager()
    m.mute(0.3)
    m.mute(0.01)
    time.sleep(0.05)
    assert m.muted() is True


def test_muted_keys_do_not_notify_listeners(temp_db):
    m = _manager()
    seen = []
    m.add_listener(seen.append)
    m.increment(FakeKey('a'))
    m.mute(0.2)
    m.increment(FakeKey('v'))
    assert seen == ['a']
