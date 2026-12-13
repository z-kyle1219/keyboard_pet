"""剪贴板栈的纯逻辑测试：顺序、去重、封顶、批次、取用游标。"""

from clipboard_stack import (
    KIND_IMAGE,
    KIND_TEXT,
    MAX_TEXT_CHARS,
    ClipboardStack,
)


def _texts(stack):
    return [item.text for item in stack.items()]


def test_newest_first():
    stack = ClipboardStack()
    stack.push_text('第一条', now=1.0)
    stack.push_text('第二条', now=2.0)
    stack.push_text('第三条', now=3.0)
    # [0] 是最新（栈顶），[-1] 是最旧（队头）
    assert _texts(stack) == ['第三条', '第二条', '第一条']
    assert stack.peek().text == '第三条'
    assert stack.oldest().text == '第一条'


def test_duplicate_consecutive_is_rejected():
    stack = ClipboardStack()
    assert stack.push_text('同一段话', now=1.0) is not None
    assert stack.push_text('同一段话', now=2.0) is None
    assert stack.last_skip_reason == 'duplicate'
    assert len(stack) == 1


def test_duplicate_not_at_top_is_kept():
    """不是「紧接着重复」的内容仍应入栈——它可能真的被重新复制了。"""
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.push_text('B', now=2.0)
    stack.push_text('A', now=3.0)
    assert _texts(stack) == ['A', 'B', 'A']


def test_blank_text_is_rejected():
    stack = ClipboardStack()
    assert stack.push_text('   \n\t ') is None
    assert stack.last_skip_reason == 'blank'
    assert len(stack) == 0


def test_long_text_is_truncated():
    stack = ClipboardStack()
    item = stack.push_text('x' * (MAX_TEXT_CHARS + 500), now=1.0)
    assert item is not None
    assert len(item.text) == MAX_TEXT_CHARS


def test_item_cap_drops_oldest():
    stack = ClipboardStack(max_items=3)
    for i in range(6):
        stack.push_text(f'第{i}条', now=float(i))
    # 只剩最后三条，且仍按新 → 旧
    assert _texts(stack) == ['第5条', '第4条', '第3条']


def test_byte_cap_drops_oldest():
    stack = ClipboardStack(max_items=50, max_total_bytes=100)
    stack.push_text('a' * 40, now=1.0)
    stack.push_text('b' * 40, now=2.0)
    stack.push_text('c' * 40, now=3.0)
    assert stack.total_bytes <= 100
    # 最旧那条被挤掉
    assert [t[0] for t in _texts(stack)] == ['c', 'b']


def test_batch_grouping_by_time_gap():
    stack = ClipboardStack(batch_gap=5.0)
    stack.push_text('一', now=1.0)
    stack.push_text('二', now=3.0)      # 间隔 2s，同批
    stack.push_text('三', now=20.0)     # 间隔 17s，新批
    batches = [item.batch for item in stack.items()]
    assert batches[0] != batches[1]
    assert batches[1] == batches[2]


def test_batch_count_and_position():
    stack = ClipboardStack(batch_gap=5.0)
    stack.push_text('第一张', now=1.0)
    stack.push_text('第二张', now=2.0)
    stack.push_text('第三张', now=3.0)
    batch = stack.peek().batch
    assert stack.batch_count(batch) == 3
    # 编号跟取用顺序一致：最新的排第 1 条（新 → 旧）
    assert stack.batch_position(0) == (1, 3)
    assert stack.batch_position(2) == (3, 3)


def test_single_item_batch_reports_no_position():
    stack = ClipboardStack()
    stack.push_text('只有我', now=1.0)
    assert stack.batch_position(0) == (0, 1)


def test_next_for_paste_walks_new_to_old():
    """统一 LIFO：连按取用的顺序是 最新 → 最旧。"""
    stack = ClipboardStack()
    for i in range(1, 4):
        stack.push_text(f'图{i}', now=float(i))
    got = [stack.next_for_paste().text for _ in range(3)]
    assert got == ['图3', '图2', '图1']


def test_paste_does_not_consume_items():
    """取用只是读，不删除：同一条可以反复取。"""
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.push_text('B', now=2.0)
    for _ in range(2):
        stack.next_for_paste()
        stack.next_for_paste()
        stack.reset_cursor()
    assert _texts(stack) == ['B', 'A']


def test_round_stops_then_resets():
    """走完一轮必须停住，不能悄悄绕回第一条——否则连按会重复粘同一批。"""
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.push_text('B', now=2.0)
    assert stack.next_for_paste().text == 'B'
    assert stack.next_for_paste().text == 'A'
    assert stack.next_for_paste() is None
    assert stack.cursor_left == 0
    # 显式复位后才重新从最新那条开始
    stack.reset_cursor()
    assert stack.next_for_paste().text == 'B'


def test_next_for_paste_on_empty_returns_none():
    stack = ClipboardStack()
    assert stack.next_for_paste() is None


def test_push_mid_batch_resets_cursor():
    """取用途中又复制了新内容：游标必须复位，否则进度会算成 4/3。"""
    stack = ClipboardStack()
    for i in range(3):
        stack.push_text(f'旧{i}', now=float(i))
    stack.next_for_paste()
    assert stack.cursor_left == 2
    stack.push_text('新来的', now=10.0)
    assert stack.cursor_left == 0
    # 复位后从栈顶重新开始：新来的 → 旧2 → 旧1 → 旧0，一条都不少
    got = [stack.next_for_paste().text for _ in range(4)]
    assert got == ['新来的', '旧2', '旧1', '旧0']


def test_cursor_left_reports_remaining():
    stack = ClipboardStack()
    for i in range(3):
        stack.push_text(f'第{i}条', now=float(i))
    assert stack.cursor_left == 0
    stack.next_for_paste()
    assert stack.cursor_left == 2


def test_remove_by_index():
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.push_text('B', now=2.0)
    assert stack.remove(0) is True
    assert _texts(stack) == ['A']
    assert stack.remove(99) is False


def test_remove_resets_cursor():
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.push_text('B', now=2.0)
    stack.next_for_paste()
    stack.remove(0)
    assert stack.cursor_left == 0


def test_clear_empties_everything():
    stack = ClipboardStack()
    stack.push_text('A', now=1.0)
    stack.clear()
    assert len(stack) == 0
    assert stack.peek() is None
    assert stack.next_for_paste() is None


def test_image_item_uses_png_bytes():
    stack = ClipboardStack()
    item = stack.push_image(b'\x89PNG...', width=1920, height=1080, now=1.0)
    assert item.kind == KIND_IMAGE
    assert item.is_image is True
    assert item.size_bytes == len(b'\x89PNG...')
    assert item.chars == 0
    assert item.width == 1920


def test_same_image_is_deduplicated():
    stack = ClipboardStack()
    stack.push_image(b'png-bytes', now=1.0)
    assert stack.push_image(b'png-bytes', now=2.0) is None


def test_text_and_image_are_not_duplicates():
    """类型不同就不算重复，即使两者都是「空的」。"""
    stack = ClipboardStack()
    stack.push_text('png-bytes', now=1.0)
    assert stack.push_image(b'png-bytes', now=2.0) is not None
    assert stack.get(0).kind == KIND_IMAGE
