"""剪贴板夹的数据结构：一个按「新 → 旧」排列的列表，只做后进先出（LIFO）。

口径已定稿（一轮讨论后的结论）：**文本、图片、混合内容一律走栈**。

- 内部按「新 → 旧」排列，`items[0]` 是最新（栈顶），`items[-1]` 是最旧。
- 「取用」永远从栈顶开始，连按就一路往下走：最新 → 次新 → … → 最旧。
- 取用**不消耗**条目：取过的还在栈里，可以反复取，只有显式删除才消失。

为什么不给图片单独走先进先出：那会变成两套规则，得记「文字按这个、图片按那个」。
统一 LIFO 之后只有一句话——**最近复制的先出来**。代价是复制十张图连按十次，
出来的是第 10 张到第 1 张；这个代价是明确接受了的。

本模块是**纯逻辑**：不碰系统剪贴板、不碰 tkinter、不写日志，
时间由调用方注入（`now=` 参数），因此可以直接单测。
"""

from dataclasses import dataclass

# 栈最多存多少条（含图片）。超出从最旧端丢弃。
MAX_ITEMS = 60

# 所有条目加起来的字节上限。图片很占地方，靠这条兜住常驻内存。
MAX_TOTAL_BYTES = 80 * 1024 * 1024

# 单条文本最多保留多少字符（再多也基本不是人会回去找的内容）
MAX_TEXT_CHARS = 64 * 1024

# 两次复制间隔小于这个秒数，算同一批（用于「按顺序粘贴」）
BATCH_GAP_SECONDS = 6.0

KIND_TEXT = 'text'
KIND_IMAGE = 'image'


@dataclass
class ClipItem:
    """栈里的一条剪贴板内容。

    kind 为 'text' 时只用 text；
    kind 为 'image' 时用 png（压缩后的字节）+ width/height。
    存 PNG 而不是位图，是因为同一张 4K 截图位图约 30MB、PNG 约 1~3MB，
    十倍差距直接决定桌宠这个常驻程序会不会吃掉几百兆内存。
    """

    kind: str
    ts: float
    text: str = ''
    png: bytes = b''
    width: int = 0
    height: int = 0
    batch: int = 0

    @property
    def is_image(self):
        return self.kind == KIND_IMAGE

    @property
    def size_bytes(self):
        if self.kind == KIND_IMAGE:
            return len(self.png)
        return len(self.text.encode('utf-8', 'replace'))

    @property
    def chars(self):
        return len(self.text) if self.kind == KIND_TEXT else 0

    def same_content(self, other):
        """两条内容是否完全相同（用于连续复制的去重）。"""
        if other is None or self.kind != other.kind:
            return False
        if self.kind == KIND_IMAGE:
            return self.png == other.png
        return self.text == other.text


class ClipboardStack:
    """剪贴板夹本体：push 入栈、两端取用、批次分组、队列游标。"""

    def __init__(self, max_items=MAX_ITEMS,
                 max_total_bytes=MAX_TOTAL_BYTES,
                 batch_gap=BATCH_GAP_SECONDS):
        self._items = []            # [0] 最新，[-1] 最旧
        self._max_items = max(1, int(max_items))
        self._max_total_bytes = max(1, int(max_total_bytes))
        self._batch_gap = float(batch_gap)
        self._batch_seq = 0
        self._last_ts = None
        # 「粘下一条」的游标：指向下一条要取的那条。
        # 存的是**对象引用**而不是下标——搬运途中如果又复制了新内容，
        # 新条目会插到 [0]，所有下标整体后移一位，存下标就会错位。
        # None 表示这一轮已经走完（或还没开始），下次从最旧端重来。
        self._cursor = None
        # 这一轮「按顺序粘贴」是否已经走到底。
        # 单独用一个标志，是因为 cursor=None 同时可以表示「还没开始」——
        # 不加这个标志就没法区分「刚开始」和「已经粘完一轮」，
        # 用户连按到第 4 下时会莫名其妙回到第 1 条。
        self._round_done = False
        # 最近一次 push 被拒的原因（UI 用来给用户解释，不写日志）
        self.last_skip_reason = ''

    # ---------- 只读 ----------
    def __len__(self):
        return len(self._items)

    def items(self):
        """按「新 → 旧」返回副本列表（外部只读取用）。"""
        return list(self._items)

    def get(self, index):
        """按下标取一条；越界返回 None。"""
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    @property
    def total_bytes(self):
        return sum(item.size_bytes for item in self._items)

    def peek(self):
        """栈顶：最新的一条。"""
        return self._items[0] if self._items else None

    def oldest(self):
        """队头：最旧的一条（批量按顺序搬运时的起点）。"""
        return self._items[-1] if self._items else None

    # ---------- 写入 ----------
    def push_text(self, text, now=None):
        """文本入栈。返回 ClipItem；被拒（空/重复/超长空串）返回 None。"""
        if not isinstance(text, str):
            return None
        text = text.replace('\r\n', '\n').strip('\x00')
        if not text.strip():
            self.last_skip_reason = 'blank'
            return None
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS]
        return self._push(ClipItem(kind=KIND_TEXT, text=text,
                                   ts=self._stamp(now)))

    def push_image(self, png_bytes, width=0, height=0, now=None):
        """图片（PNG 字节）入栈。返回 ClipItem；被拒返回 None。"""
        if not png_bytes:
            self.last_skip_reason = 'blank'
            return None
        return self._push(ClipItem(kind=KIND_IMAGE, png=bytes(png_bytes),
                                   width=int(width), height=int(height),
                                   ts=self._stamp(now)))

    def _stamp(self, now):
        return float(now) if now is not None else _now()

    def _next_batch(self, ts):
        """按时间间隔决定这条属于哪个批次。"""
        if self._items and self._last_ts is not None:
            if ts - self._last_ts <= self._batch_gap:
                return self._items[0].batch
        self._batch_seq += 1
        return self._batch_seq

    def _push(self, item):
        # 连续复制同一内容（比如 Ctrl+C 按了两下）不重复入栈
        if self._items and item.same_content(self._items[0]):
            self.last_skip_reason = 'duplicate'
            return None
        item.batch = self._next_batch(item.ts)
        self._items.insert(0, item)
        self._last_ts = item.ts
        self.last_skip_reason = ''
        # 有新内容进来就打断正在进行的「按顺序粘贴」：
        # 否则新条目插在 [0] 会让这一轮的进度算乱（出现 4/3 这种事）
        self._cursor = None
        self._round_done = False
        self._trim()
        return item

    def _trim(self):
        """按条数和总字节双重封顶，只从最旧端丢。"""
        while len(self._items) > self._max_items:
            self._items.pop()
        total = self.total_bytes
        while len(self._items) > 1 and total > self._max_total_bytes:
            dropped = self._items.pop()
            total -= dropped.size_bytes

    def _index_of(self, item):
        for i, candidate in enumerate(self._items):
            if candidate is item:
                return i
        return None

    # ---------- 按栈顺序取用（后进先出）----------
    def next_for_paste(self):
        """从栈顶开始，每次取一条并把游标下移一位。

        顺序是「最新 → 次新 → … → 最旧」，一轮走完返回 None。
        条目不会被移除：取过的还在栈里，可以反复取。
        """
        if not self._items:
            self._cursor = None
            self._round_done = False
            return None
        if self._cursor is None:
            if self._round_done:
                return None          # 本轮已取完，等新内容或显式复位
            self._cursor = self._items[0]     # 还没开始：从栈顶（最新）开始
        index = self._index_of(self._cursor)
        if index is None:
            # 游标指向的条目被删掉了，退回栈顶
            self._cursor = self._items[0]
            index = self._index_of(self._cursor)
        item = self._cursor
        # 游标下移到下一条（更旧的）；已经在最旧端则清零并标记本轮结束
        if index + 1 < len(self._items):
            self._cursor = self._items[index + 1]
        else:
            self._cursor = None
            self._round_done = True
        return item

    @property
    def cursor_left(self):
        """本轮还剩几条（含游标当前指向的那条）。"""
        if self._cursor is None:
            return 0
        index = self._index_of(self._cursor)
        if index is None:
            return 0
        return len(self._items) - index

    def reset_cursor(self):
        """取消正在进行的取用，下次重新从栈顶开始。"""
        self._cursor = None
        self._round_done = False

    # ---------- 删除 ----------
    def remove(self, index):
        """删掉指定下标的条目；成功返回 True。"""
        if not (0 <= index < len(self._items)):
            return False
        del self._items[index]
        # 删了东西后游标可能越界，简单起见直接复位，避免下次取出错位的内容
        self._cursor = None
        self._round_done = False
        if not self._items:
            self._last_ts = None
        return True

    def clear(self):
        """清空（退出前调用；内容从不落库，清了就没了）。"""
        self._items.clear()
        self._cursor = None
        self._round_done = False
        self._last_ts = None

    # ---------- 批次 ----------
    def batch_count(self, batch_id):
        """某个批次在栈里还剩几条。"""
        return sum(1 for item in self._items if item.batch == batch_id)

    def batch_position(self, index):
        """返回 (第几条, 共几条) —— 批次内按「新 → 旧」编号，从 1 开始。

        编号跟取用顺序一致：第 1 条就是连按热键最先出来的那条（最新的），
        这样面板上的数字和实际粘贴顺序不会打架。
        单独一条不算批次，返回 (0, 1)。
        """
        item = self.get(index)
        if item is None:
            return (0, 1)
        same = [i for i, it in enumerate(self._items) if it.batch == item.batch]
        total = len(same)
        if total <= 1:
            return (0, 1)
        return (same.index(index) + 1, total)


def _now():
    import time
    return time.monotonic()
