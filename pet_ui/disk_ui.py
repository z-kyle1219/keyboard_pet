"""C 盘体检窗口（只读）：找出大块占用，并说清「这是什么」。

红线（用户定稿 2026-10-30）：
- **只报告，不动手**。本窗口不删除、不移动任何文件；只提供一个按钮，
  把用户送到资源管理器对应位置，删不删、怎么删由他自己决定。
- 扫描在后台线程跑，结果用 queue 回主线程渲染——绝不在 UI 线程做 IO，
  否则窗口会先白屏几秒（项目里翻译、天气都是同一套路）。
- 渐进式：已知位置先出结果，模式扫描边扫边往列表里加，
  用户不用盯着转圈等全部扫完。

为什么不做成"一键清理"：删错了的代价不可逆，而这个工具既没有签名、
也不该承担这种责任。把判断依据摆清楚，比替用户按下按钮更有价值。
"""
import datetime
import os
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import ttk

import disk_audit
from logger import logger
from pet_ui.theme import TEXT_DARK, TEXT_MUTED

# 五级配色：A 绿（放心）/ B 金（想一下）/ C 灰（看线索定）/ D 蓝（只能搬或关）
# E 用深灰：它不是「危险」，而是「不归你管」——系统本体和已装软件。
LEVEL_COLORS = {'A': '#1d9e75', 'B': '#b5790b', 'C': '#8a8a8a',
                'D': '#2f6fb5', 'E': '#5a6478'}
LEVEL_TEXT = {'A': 'A 随时可删', 'B': 'B 删了要重建',
              'C': 'C 看线索定', 'D': 'D 只能搬或关',
              'E': 'E 动不得'}

POLL_MS = 120          # 队列轮询间隔
ROWS_PER_POLL = 40     # 单次最多渲染多少行，避免一次性卡顿


def size_text(item):
    """表格里的大小文案。没量完的数字前面加「≥」。

    36.2 GB 精确到小数点后一位，任何人看了都会当成测量结果；它实际的含义
    是「数到 36.2 就收工了」。不加这个符号，同一个数字和旁边那句「这次没
    量完，实际更大」是互相打架的。
    """
    size = item.get('size')
    text = disk_audit.format_size(size)
    if item.get('truncated') and size is not None:
        return '≥ ' + text
    return text


class DiskMixin:
    """提供 _show_disk_audit：C 盘只读体检窗口。"""

    # ---------- 窗口 ----------
    def _show_disk_audit(self):
        """打开（或置前）C 盘体检窗口。"""
        # 已经开着就直接置前，不叠第二个窗口
        win = getattr(self, '_disk_win', None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.deiconify()
                    win.lift()
                    win.focus_force()
                    return
            except Exception:
                pass

        top = tk.Toplevel(self.root)
        top.title('C 盘体检（只读）')
        top.config(bg='white')
        top.resizable(False, False)
        top.attributes('-topmost', True)
        top.withdraw()                      # 先藏后显，避免浅色空壳闪现
        self._disk_win = top
        self._disk_items = []
        self._disk_seen = set()
        self._disk_queue = None

        # ---------- 头部 ----------
        header = tk.Frame(top, bg='#1f1f1f')
        header.pack(fill='x')
        tk.Label(
            header, text='C 盘体检', bg='#1f1f1f', fg='white',
            font=('Microsoft YaHei UI', 13, 'bold'),
        ).pack(side='left', padx=(18, 10), pady=14)
        self._disk_free_label = tk.Label(
            header, text='正在读取…', bg='#1f1f1f', fg='#9be8c8',
            font=('Segoe UI', 13, 'bold'),
        )
        self._disk_free_label.pack(side='left', pady=14)

        # 只读声明放在最显眼的地方，避免用户误以为点一下就会删
        tk.Label(
            top, bg='#f6f7f9', fg='#5b6470',
            text='只读体检：这里不会删除或移动任何文件，'
                 '只告诉你它们是什么、在哪、多大。',
            font=('Microsoft YaHei UI', 10), anchor='w',
            padx=16, pady=8,
        ).pack(fill='x')

        # 归属汇总：等级回答「敢不敢动」，归属回答「值不值得动」。
        # 缺这一行，用户只能逐条看，看不出「开发环境一家就吃了 20G」。
        self._disk_group_label = tk.Label(
            top, bg='#f6f7f9', fg='#3a4250',
            text='', font=('Microsoft YaHei UI', 9), anchor='w',
            padx=16, pady=0, justify='left', wraplength=820,
        )
        self._disk_group_label.pack(fill='x', pady=(0, 6))

        # 覆盖率：回答「你到底扫了整个盘吗」。
        # 这一行不是成绩单，是承诺——说出已定位多少、还差多少、差在哪。
        self._disk_coverage_label = tk.Label(
            top, bg='#f6f7f9', fg='#6b4fa0',
            text='', font=('Microsoft YaHei UI', 9), anchor='w',
            padx=16, pady=0, justify='left', wraplength=820,
        )
        self._disk_coverage_label.pack(fill='x', pady=(0, 6))

        # ---------- 列表 ----------
        frame = tk.Frame(top, bg='white')
        frame.pack(padx=14, pady=(10, 0), fill='both', expand=True)
        frame.config(width=840, height=360)
        frame.pack_propagate(False)

        try:
            style = ttk.Style(top)
            style.theme_use('clam')
            style.configure(
                'Disk.Treeview',
                font=('Microsoft YaHei UI', 10),
                rowheight=30, background='#fafafa',
                fieldbackground='#fafafa', foreground=TEXT_DARK,
            )
            style.configure(
                'Disk.Treeview.Heading',
                font=('Microsoft YaHei UI', 10, 'bold'),
                background='#1f1f1f', foreground='white',
            )
            style.map('Disk.Treeview.Heading',
                      background=[('active', '#3a3a3a')])
        except Exception:
            logger.exception('C 盘体检表格样式设置失败，使用默认样式')

        columns = ('name', 'size', 'level', 'what')
        tree = ttk.Treeview(frame, columns=columns, show='headings',
                            height=12, style='Disk.Treeview')
        tree.heading('name', text='项目')
        tree.heading('size', text='大小')
        tree.heading('level', text='等级')
        tree.heading('what', text='这是什么')
        tree.column('name', width=220, anchor='w')
        tree.column('size', width=85, anchor='e')
        tree.column('level', width=105, anchor='center')
        tree.column('what', width=390, anchor='w')
        tree.tag_configure('A', foreground=LEVEL_COLORS['A'])
        tree.tag_configure('B', foreground=LEVEL_COLORS['B'])
        tree.tag_configure('C', foreground=LEVEL_COLORS['C'])
        tree.tag_configure('D', foreground=LEVEL_COLORS['D'])
        tree.tag_configure('E', foreground=LEVEL_COLORS['E'])
        tree.tag_configure('odd', background='#ffffff')
        tree.tag_configure('even', background='#f7f8fa')

        vsb = ttk.Scrollbar(frame, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        tree.bind('<<TreeviewSelect>>', self._disk_on_select)
        self._disk_tree = tree

        # ---------- 详情 ----------
        detail = tk.Frame(top, bg='white')
        detail.pack(fill='x', padx=14, pady=(8, 0))
        self._disk_path_label = tk.Label(
            detail, text='选中一行查看依据', bg='white', fg=TEXT_MUTED,
            font=('Consolas', 9), anchor='w', justify='left',
            wraplength=820,
        )
        self._disk_path_label.pack(fill='x')
        self._disk_evidence_label = tk.Label(
            detail, text='', bg='white', fg=TEXT_DARK,
            font=('Microsoft YaHei UI', 9), anchor='w', justify='left',
            wraplength=820,
        )
        self._disk_evidence_label.pack(fill='x', pady=(4, 0))

        # ---------- 底部按钮 ----------
        footer = tk.Frame(top, bg='white')
        footer.pack(fill='x', padx=14, pady=10)
        self._disk_status = tk.Label(
            footer, text='正在扫描…', bg='white', fg=TEXT_MUTED,
            font=('Microsoft YaHei UI', 9), anchor='w',
        )
        self._disk_status.pack(side='left')

        tk.Button(
            footer, text='复制台账', command=self._disk_copy_ledger,
            font=('Microsoft YaHei UI', 9), relief='flat',
            bg='#eef0f3', fg=TEXT_DARK, activebackground='#e2e5ea',
            padx=12, pady=4, cursor='hand2',
        ).pack(side='right', padx=(8, 0))
        self._disk_map_button = tk.Button(
            footer, text='盘面清单', command=self._disk_show_map,
            font=('Microsoft YaHei UI', 9), relief='flat',
            bg='#eef0f3', fg=TEXT_DARK, activebackground='#e2e5ea',
            padx=12, pady=4, cursor='hand2', state='disabled',
        )
        self._disk_map_button.pack(side='right', padx=(8, 0))
        tk.Button(
            footer, text='重新扫描', command=lambda: self._disk_restart(True),
            font=('Microsoft YaHei UI', 9), relief='flat',
            bg='#eef0f3', fg=TEXT_DARK, activebackground='#e2e5ea',
            padx=12, pady=4, cursor='hand2',
        ).pack(side='right', padx=(8, 0))
        tk.Button(
            footer, text='在资源管理器打开', command=self._disk_open_selected,
            font=('Microsoft YaHei UI', 9), relief='flat',
            bg='#1f1f1f', fg='white', activebackground='#3a3a3a',
            activeforeground='white', padx=12, pady=4, cursor='hand2',
        ).pack(side='right')

        top.protocol('WM_DELETE_WINDOW', self._disk_close)

        # 贴到桌宠右侧（放不下就放左侧），再夹到屏幕内
        top.update_idletasks()
        win_w = top.winfo_reqwidth()
        win_h = top.winfo_reqheight()
        px = self.root.winfo_x() + getattr(self, '_frame_w', 0) + 8
        py = self.root.winfo_y()
        sw = top.winfo_screenwidth()
        sh = top.winfo_screenheight()
        if px + win_w > sw:
            px = self.root.winfo_x() - win_w - 8
        px = max(0, min(px, sw - win_w))
        py = max(0, min(py, sh - win_h))
        top.geometry(f'+{int(px)}+{int(py)}')
        top.deiconify()

        self._disk_restart()

    # ---------- 扫描 ----------
    def _disk_clear(self):
        """清空表格与详情区，回到「什么都没显示」的状态。"""
        tree = self._disk_tree
        for iid in tree.get_children():
            tree.delete(iid)
        self._disk_items = []
        self._disk_seen = set()
        self._disk_path_label.config(text='选中一行查看依据')
        self._disk_evidence_label.config(text='')
        self._disk_result = None
        try:
            self._disk_group_label.config(text='')
            self._disk_coverage_label.config(text='')
            self._disk_map_button.config(state='disabled')
        except Exception:
            pass

    def _disk_restart(self, force=False):
        """扫描入口。force=True 只给「重新扫描」按钮用。

        不 force 时先问一次缓存：盘上没进没出，结论就还成立，没必要
        让用户为了一个没变的数字干等十几秒。判定只看剩余空间，不看
        时间——时间只是兜底，空间才是「有没有变化」的真实证据。
        """
        tree = getattr(self, '_disk_tree', None)
        if tree is None:
            return
        try:
            if not tree.winfo_exists():
                return
        except Exception:
            return

        self._disk_clear()

        # 剩余空间每次都实读：它比缓存新，而且正是拿它做脏检查的那个量
        usage = disk_audit.disk_usage()
        free_now = usage[2] if usage else None

        if not force:
            cached = disk_audit.load_cache()
            ok, reason = disk_audit.cache_freshness(cached, free_now)
            if cached and ok:
                # 列表用缓存的，容量和健康档位用实时值：
                # 用户看到的数字永远不旧，省下的只是那份大户名单的等待。
                if usage:
                    cached.update({
                        'total': usage[0],
                        'used': usage[1],
                        'free': usage[2],
                        'health': disk_audit.disk_health(usage[0], usage[2]),
                    })
                self._disk_show_result(
                    cached,
                    clock=disk_audit.cache_time_text(cached),
                    note=disk_audit.CACHE_REASON_TEXT.get(reason, ''),
                )
                return

        # 剩余空间先读一次，扫描还没开始用户就能看到数字
        if usage:
            self._disk_free_label.config(
                text=f'剩余 {disk_audit.format_size(usage[2])}'
                     f' / {disk_audit.format_size(usage[0])}')
        self._disk_status.config(
            text='正在扫描…（首次要把整个盘面盘一遍，约一分钟；'
                 '之后点开会秒开）')

        q = queue.Queue()
        self._disk_queue = q
        threading.Thread(target=self._disk_worker, args=(q,),
                         daemon=True).start()
        self.root.after(POLL_MS, self._disk_poll)

    def _disk_worker(self, q):
        """后台线程：只做 IO 和计算，绝不碰控件。"""
        try:
            result = disk_audit.audit(
                progress=lambda item: q.put(('item', item)))
            q.put(('done', result))
        except Exception as exc:
            logger.exception('C 盘体检扫描失败')
            q.put(('error', str(exc)))

    def _disk_poll(self):
        """主线程：把后台发现的结果一点点铺进表格。"""
        q = self._disk_queue
        tree = getattr(self, '_disk_tree', None)
        win = getattr(self, '_disk_win', None)
        if q is None or tree is None or win is None:
            return
        try:
            if not win.winfo_exists() or not tree.winfo_exists():
                self._disk_queue = None
                return
        except Exception:
            self._disk_queue = None
            return

        for _ in range(ROWS_PER_POLL):
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                break
            if kind == 'item':
                self._disk_add_row(payload)
            elif kind == 'done':
                self._disk_finish(payload)
                return
            elif kind == 'error':
                self._disk_status.config(text=f'扫描失败：{payload}')
                return

        self.root.after(POLL_MS, self._disk_poll)

    def _disk_add_row(self, item):
        """插一行；路径去重，避免同一条被两条规则命中两次。"""
        path = item.get('path')
        if not path or path in self._disk_seen:
            return
        self._disk_seen.add(path)
        self._disk_items.append(item)

        index = len(self._disk_seen)
        tags = (item['level'], 'odd' if index % 2 else 'even')
        self._disk_tree.insert(
            '', 'end', iid=str(index),
            values=(item['name'],
                    size_text(item),
                    LEVEL_TEXT.get(item['level'], '-'),
                    item['what']),
            tags=tags,
        )

    def _disk_finish(self, result):
        """扫描收尾：重排、给总结，并把结果存下来供下次秒开。"""
        self._disk_queue = None
        try:
            if not self._disk_tree.winfo_exists():
                return
        except Exception:
            return

        clock = datetime.datetime.now().strftime('%H:%M')
        self._disk_show_result(result, clock=clock)
        # 存盘失败只记日志，不抛：缓存是加速手段，不能反过来拖垮体检
        if not disk_audit.save_cache(result):
            logger.warning('C 盘体检结果缓存写入失败（不影响本次结果）')

    def _disk_fill_table(self, items):
        """按动手顺序铺进表格（等级优先，同档体积优先）。

        排序口径必须和 audit 共用一份：缓存那次是从 result['items'] 铺的，
        真扫那次是重新排的——两边各写一套，用户会看到「缓存打开的表格
        和刚扫完的表格顺序不一样」，这种不一致比排错更让人不信数字。
        """
        tree = self._disk_tree
        for iid in tree.get_children():
            tree.delete(iid)
        ordered = disk_audit.sort_items(items)
        self._disk_items = ordered
        self._disk_seen = {it.get('path') for it in ordered if it.get('path')}
        for index, item in enumerate(ordered, start=1):
            tags = (item['level'], 'odd' if index % 2 else 'even')
            tree.insert(
                '', 'end', iid=str(index),
                values=(item['name'],
                        size_text(item),
                        LEVEL_TEXT.get(item['level'], '-'),
                        item['what']),
                tags=tags,
            )

    def _disk_show_result(self, result, clock='', note=''):
        """把一份完整结果铺到界面上：缓存命中和扫描收尾走同一条路。

        两条路铺出来的东西必须一模一样，否则用户会觉得「缓存那次看到的
        和真扫那次不一样」，反而更不信这个数字。
        """
        items = result.get('items') or self._disk_items or []
        self._disk_fill_table(items)
        try:
            letter = disk_audit.summary_line(result)
            if result.get('truncated'):
                letter += '（扫描超出时间预算，结果不完整）'
            if note:
                letter += f' · {note}'
            self._disk_status.config(text=letter)
            if result.get('free') is not None:
                text = f'剩余 {disk_audit.format_size(result["free"])}'
                if result.get('total'):
                    text += f' / {disk_audit.format_size(result["total"])}'
                # 扫描时间钉在容量旁边：数字越旧越要让人一眼看见
                self._disk_free_label.config(
                    text=text + (f' · {clock} 扫描' if clock else ''))
            self._disk_result = result
            group_text = disk_audit.group_line(result)
            self._disk_group_label.config(
                text='按归属：' + group_text if group_text
                else '按归属：这次没有量到任何一类')
            coverage_text = disk_audit.coverage_line(result)
            self._disk_coverage_label.config(
                text='覆盖率：' + coverage_text if coverage_text
                else '覆盖率：这次没能盘点盘面')
            has_map = bool((result.get('coverage') or {}).get('regions'))
            self._disk_map_button.config(
                state='normal' if has_map else 'disabled')
        except Exception:
            logger.exception('C 盘体检收尾统计失败')
        # 归属/覆盖率那两行会换行，扫完也得跟着长一次
        self._disk_fit_height()

    # ---------- 交互 ----------
    def _disk_fit_height(self):
        """让窗口高度跟着详情文字走。

        窗口尺寸只在创建时量过一次的话：创建时详情区是空的，
        选中一条证据有四五行的项，底部按钮就被挤出可视区了。
        宽度不动（表格是固定宽），只调高度，并夹在屏幕内。
        """
        win = getattr(self, '_disk_win', None)
        if win is None:
            return
        try:
            win.update_idletasks()
            need = win.winfo_reqheight()
            width = win.winfo_width() or win.winfo_reqwidth()
            limit = max(320, win.winfo_screenheight() - 80)
            win.geometry(f'{width}x{min(need, limit)}')
        except Exception:
            logger.exception('C 盘体检窗口高度自适应失败')

    def _disk_selected_item(self):
        tree = getattr(self, '_disk_tree', None)
        if tree is None:
            return None
        try:
            selection = tree.selection()
            if not selection:
                return None
            index = int(selection[0]) - 1
            if 0 <= index < len(self._disk_items):
                return self._disk_items[index]
        except Exception:
            pass
        return None

    def _disk_on_select(self, _event=None):
        item = self._disk_selected_item()
        if item is None:
            return
        if item.get('merged_count'):
            # 合并行代表十几处，直接摆一条路径会让人以为「打开的就是全部」
            self._disk_path_label.config(
                text=f'同类共 {item["merged_count"]} 处，'
                     f'最大的一处在 {item["path"]}')
        else:
            self._disk_path_label.config(text=item['path'])
        lines = list(item.get('evidence') or [])
        group = disk_audit.GROUP_TEXT.get(item.get('group'))
        if group:
            lines.insert(0, f'归属：{group}')
        action = disk_audit.ACTION_TEXT.get(item.get('action'))
        if action:
            lines.append(f'下一步：{action}')
        if item.get('advice'):
            lines.append('→ ' + item['advice'])
        self._disk_evidence_label.config(text='\n'.join(lines))
        self._disk_fit_height()

    def _disk_open_selected(self):
        """把用户送到资源管理器——真正动手的地方在他自己手上。"""
        item = self._disk_selected_item()
        if item is None:
            self._disk_status.config(text='先选中一行')
            return
        path = item['path']
        try:
            if os.path.isdir(path):
                subprocess.Popen(f'explorer "{path}"')
            elif os.path.isfile(path):
                # /select, 会打开所在文件夹并选中该文件
                subprocess.Popen(f'explorer /select,"{path}"')
            else:
                self._disk_status.config(text='路径已不存在（可能被清理过）')
        except Exception:
            logger.exception('打开资源管理器失败：%s', path)
            self._disk_status.config(text='打开失败，路径已复制到剪贴板')
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(path)
            except Exception:
                pass

    def _disk_show_map(self):
        """盘面清单：整个盘被分成哪几块，每块量到什么程度。

        这个窗口存在的唯一目的是让用户自己确认「它扫了整个盘」。
        所以宁可难看，也要把每一块都列出来，包括读不到的那几块——
        少列一块，用户就会问「那它呢」。
        """
        result = getattr(self, '_disk_result', None)
        if not result:
            self._disk_status.config(text='还没扫完，等结果出来再看')
            return
        regions = (result.get('coverage') or {}).get('regions') or []
        if not regions:
            self._disk_status.config(text='这次没能盘点盘面')
            return

        try:
            win = tk.Toplevel(self._disk_win)
            win.title('盘面清单')
            win.configure(bg='white')
            win.attributes('-topmost', True)
            win.geometry('760x520')

            tk.Label(
                win, bg='#1f1f1f', fg='white', text='盘面清单',
                font=('Microsoft YaHei UI', 12, 'bold'), anchor='w',
                padx=16, pady=12,
            ).pack(fill='x')
            tk.Label(
                win, bg='#f6f7f9', fg='#5b6470',
                text=disk_audit.coverage_line(result),
                font=('Microsoft YaHei UI', 9), anchor='w',
                padx=16, pady=8, justify='left', wraplength=720,
            ).pack(fill='x')

            body = tk.Frame(win, bg='white')
            body.pack(fill='both', expand=True, padx=14, pady=(10, 0))
            text = tk.Text(
                body, bg='white', fg=TEXT_DARK, relief='flat', wrap='none',
                font=('Consolas', 10), padx=8, pady=6,
            )
            scroll = tk.Scrollbar(body, command=text.yview)
            text.config(yscrollcommand=scroll.set)
            scroll.pack(side='right', fill='y')
            text.pack(side='left', fill='both', expand=True)

            lines = disk_audit.coverage_detail(result)
            text.insert('end', '以下是这个盘的每一块，以及量到了什么程度：\n\n')
            text.insert('end', '\n'.join(lines))
            gaps = disk_audit.coverage_gaps(result)
            if gaps:
                text.insert('end', '\n\n没量到的部分，原因在这里：\n\n')
                text.insert('end', '\n'.join('· ' + g for g in gaps))
            text.config(state='disabled')

            tk.Button(
                win, text='关闭', command=win.destroy,
                font=('Microsoft YaHei UI', 9), relief='flat',
                bg='#1f1f1f', fg='white', activebackground='#3a3a3a',
                activeforeground='white', padx=14, pady=4, cursor='hand2',
            ).pack(pady=10)
        except Exception:
            logger.exception('打开盘面清单失败')
            self._disk_status.config(text='打开盘面清单失败')

    def _disk_copy_ledger(self):
        """把台账复制到剪贴板——下次复检靠它对比，别让用户重复交代。"""
        result = getattr(self, '_disk_result', None)
        if not result:
            self._disk_status.config(text='还没扫完，等结果出来再复制')
            return
        try:
            line = disk_audit.ledger_line(result)
            self.root.clipboard_clear()
            self.root.clipboard_append(line)
            self._disk_status.config(
                text='台账已复制 → 粘进备忘录，下次贴回来就能看出谁在反弹')
        except Exception:
            logger.exception('复制台账失败')
            self._disk_status.config(text='复制失败，可以改用命令行跑一遍')

    def _disk_close(self):
        self._disk_queue = None
        win = getattr(self, '_disk_win', None)
        self._disk_win = None
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except Exception:
            pass
