"""自动粘贴里可以离线验证的那部分。

真发按键、真抢焦点没法在单测里做（会真的往当前窗口打字），
所以只测「等修饰键松开」这个纯逻辑——它偏偏是最容易写错的一环：
Ctrl+Alt+V 触发时 Ctrl 和 Alt 还按着，这时候发 Ctrl+V 会变成 Ctrl+Alt+V。
"""
import time

import clipboard_paste as cp


def _always_down():
    return True


def _never_down():
    return False


def test_returns_immediately_when_nothing_is_held():
    started = time.monotonic()
    assert cp.wait_modifiers_released(is_down=_never_down) is True
    assert time.monotonic() - started < 0.2


def test_gives_up_when_modifiers_stay_held():
    assert cp.wait_modifiers_released(timeout=0.06, poll=0.01,
                                      is_down=_always_down) is False


def test_succeeds_after_modifiers_are_released():
    """模拟「用户先松手，我们再发」：前面几次还按着，之后松开。"""
    state = {'left': 3}

    def slow_release():
        state['left'] -= 1
        return state['left'] > 0

    assert cp.wait_modifiers_released(timeout=1.0, poll=0.01,
                                      is_down=slow_release) is True


def test_own_window_is_not_a_paste_target():
    """0 号/空句柄绝不能被当成合法的粘贴目标。"""
    assert cp.is_own_window(0) is False
    assert cp.is_own_window(None) is False


def test_focus_window_rejects_dead_handle():
    assert cp.focus_window(0) is False
