"""剪贴板面板的点击命中测试（不建真窗口）。

面板是 Pillow 画出来的，没有 tkinter 控件可点，全靠坐标算命中。
这里只测表头右上角 ✕ 与「清空」的判定区间——两件事最容易出错：
点 ✕ 被判成清空（把整夹清了），或者两者区间重叠导致点谁都算数。
"""
from pet_ui.clipboard_ui import (
    CLIP_W,
    HEADER_H,
    ClipboardMixin,
    _clear_box,
    _close_box,
)


def _hit(method, x, y):
    """命中判断只用到坐标，不需要真的 Mixin 实例。"""
    return getattr(ClipboardMixin, method)(None, x, y)


def test_close_box_sits_at_header_right_edge():
    """✕ 贴面板最右侧，且落在表头高度内。"""
    x0, y0, x1, y1 = _close_box()
    assert x1 == CLIP_W - 18
    assert x0 < x1
    assert y0 >= 0 and y1 <= HEADER_H


def test_clear_box_sits_left_of_close_without_overlap():
    """清空在 ✕ 左边，且按 4px 容差判定时两者不重叠。"""
    c0, _, c1, _ = _clear_box()
    k0, _, _k1, _ = _close_box()
    assert c1 <= k0            # 清空右边界不越过 ✕ 左边界
    assert k0 - c1 >= 8        # 留够间隙，各扩 4px 后刚好相接


def test_close_area_hits_close():
    x0, y0, x1, y1 = _close_box()
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    assert _hit('_clip_hit_close', cx, cy) is True


def test_close_area_is_not_clear():
    """点 ✕ 绝不能落到「清空」上——那会一笔勾掉整夹。"""
    x0, y0, x1, y1 = _close_box()
    assert _hit('_clip_hit_clear', x1 - 1, (y0 + y1) // 2) is False


def test_clear_area_hits_clear():
    x0, y0, x1, y1 = _clear_box()
    assert _hit('_clip_hit_clear', (x0 + x1) // 2, (y0 + y1) // 2) is True


def test_clear_area_is_not_close():
    x0, y0, x1, y1 = _clear_box()
    assert _hit('_clip_hit_close', x0 + 1, (y0 + y1) // 2) is False


def test_title_area_hits_neither():
    """表头左边的标题区不是按钮。"""
    assert _hit('_clip_hit_close', 60, 20) is False
    assert _hit('_clip_hit_clear', 60, 20) is False


def test_below_header_hits_neither():
    """表头以下的列表区不该被按钮截走。"""
    y = HEADER_H + 10
    x0, _, x1, _ = _close_box()
    assert _hit('_clip_hit_close', (x0 + x1) // 2, y) is False
    x0, _, x1, _ = _clear_box()
    assert _hit('_clip_hit_clear', (x0 + x1) // 2, y) is False
