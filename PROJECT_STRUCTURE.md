# 键盘计数桌宠 — 项目结构说明

> 这是一个记录每天键盘点击次数的桌面宠物。项目采用标准 Python 模块化结构。

## 一、目录结构

```
keyboard_pet/
│
├── main.py              # 程序入口：启动键盘监听 + 桌宠窗口 + 后台线程（含异常兜底）
├── autostart.py         # 开机自启动（默认开启；启动文件夹 + VBS 静默启动器）
├── logger.py            # 运行日志（写入 pet.log，避免异常无声消失）
├── config.py            # 配置与路径（find_icon 自动扫描 assets/ 图标）
├── db.py                # SQLite 数据层（daily_stats 按天聚合 + daily_key_stats 按键明细）
├── db_todo.py           # SQLite 待办数据层（todo 表：标题/截止/是否完成/完成时刻）
├── db_vault.py          # SQLite 琥珀数据层（vault_accounts 表；只存密文）
├── vault_crypto.py      # 琥珀加密层（Windows DPAPI，明文永不落库）
├── vault_search.py      # 琥珀模糊匹配（归一化 + 多字段加权打分，纯函数）
├── tracker.py           # 计数核心：线程安全的当天计数 + 按键明细 + 跨天滚动
├── listener.py          # 全局键盘监听（pynput，仅键盘）
├── scheduler.py         # 后台线程：24:00 跨天刷新 + 周期落库
├── translate.py         # 翻译（百度翻译 API：方向判断 + 内存 LRU 缓存，纯逻辑）
├── disk_audit.py        # C 盘只读体检（三层识别 + 规则表；只统计，不删不移）
├── clipboard_stack.py   # 剪贴板夹数据层（按「新→旧」排列的纯逻辑栈；时间可注入）
├── clipboard_watch.py   # 剪贴板监听与读写（轮询序列号 + 文本/DIB + 隐私标记）
├── clipboard_paste.py   # 自动粘贴（等修饰键松开 + 还焦点 + 不污染键盘统计）
├── pet_icon.py          # 头像导入（EXIF 转正 + 长边压到 800 + 落 assets/user/，纯逻辑）
├── icon_cutout.py       # AI 抠背景（可选依赖 rembg，没装就返回 None 静默跳过）
├── pet_ui/              # 桌宠界面包（原单文件 pet_ui.py 拆分而来）
│   ├── __init__.py      # 对外导出 PetApp（导入方式保持不变）
│   ├── theme.py         # 配色与渲染参数常量
│   ├── renderer.py      # 图像流水线（Pillow：抠底/阴影/帧合成/占位图）
│   ├── animations.py    # 呼吸 / 挤压回弹 / 拖拽拎起动画
│   ├── popup.py         # 提示卡片（瞬态气泡，只剩正文）+ 关机提醒
│   ├── orbit_menu.py    # 左键入口：轨道菜单（Pillow 离屏渲染 + 命中测试）
│   ├── heatmap.py       # 键盘热力图窗口
│   ├── table.py         # 历史表格（全部历史，倒序）
│   ├── schedule.py      # 日程表（独立窗口 + 头顶角标）
│   ├── vault_ui.py      # 琥珀（密码存储：搜索 + 模糊匹配 + 点击解密 + 自动清屏）
│   ├── translate_ui.py  # 翻译（热键快译 + 输入窗口 + 玄墨译文卡片）
│   ├── disk_ui.py       # C 盘体检窗口（只读：列表 + 判定依据 + 送你去资源管理器）
│   ├── clipboard_ui.py  # 剪贴板夹面板（栈视图：最新在前；行尾垃圾桶 + 右上角 ✕/清空）
│   ├── icon_ui.py       # 换头像（入口面板子页 + 文件导入后台线程）
│   └── app.py           # PetApp 主类：窗口 / 图标 / 拖拽 / 左键入口菜单
│
├── tests/               # pytest 回归用例（琥珀加解密/模糊匹配、天气解析与循环、翻译方向/缓存/错误兜底、跨天滚动、C 盘体检规则、自启动启动器生成与幂等、剪贴板栈顺序/去重/封顶/批次/取用游标、静默窗口、修饰键等待）
├── conftest.py          # pytest 配置（让 tests/ 可被自动发现）
├── scripts/             # 开发辅助脚本（非程序一部分）
│   └── preview_weather_card.py  # 天气卡片离线预览生成
│
├── assets/              # 资源目录
│   ├── *.png             # 桌宠图标（优先带透明通道的 PNG，人物轮廓最佳）
│   ├── *.jpg             # 无透明图时兜底（圆角显示）
│   └── user/             # 用户上传的头像（含个人信息，整目录 gitignore）
│
├── icon_state.json      # 记住当前用哪个头像、上次从哪个目录选图（本机状态，不入库）
│
├── keyboard_stats.db    # SQLite 数据库（运行时自动生成）
│
├── run.bat              # Windows 一键启动脚本
├── pyproject.toml       # uv 项目配置（依赖声明）
├── requirements.txt     # pip 依赖清单（备用）
├── README.md            # 使用说明
└── PROJECT_STRUCTURE.md # 本文档
```

## 二、各模块职责

| 文件 | 职责 | 关键点 |
|------|------|--------|
| **main.py** | 程序入口 | 串起监听、窗口、后台线程；全局 try/except 兜底 + 退出前落库 |
| **autostart.py** | 开机自启动 | **默认开启、无 UI 开关**；`ensure_enabled()` 每次启动幂等校正「启动」文件夹里的 `KeyboardPet.vbs`（内容绑定当前解释器/项目路径，不一致才重写），用 pythonw 无窗口启动 main.py |
| **logger.py** | 日志 | 写入 `pet.log`（UTF-8）；配合各模块排查运行时问题 |
| **config.py** | 路径与资源发现 | 头像来源优先级：`icon_state.json` 记住的 → `assets/clack-clack/` 默认猫 → `find_icon()` 自动发现 `assets/` 根目录本地图 → `assets/user/` 上传图；猫图与动画随仓库分发，用户照片仍忽略。`PET_ICON` 运行时可变，改它走 `set_current_icon()` |
| **db.py** | 数据存取 | `daily_stats` 按天聚合 + `daily_key_stats` 按键明细；提供 `get_daily_mvp` 冠军键查询 |
| **db_todo.py** | 待办数据层 | `todo` 表（标题/截止/是否完成/完成时刻）；未完成轮换、勾掉留一天的查询逻辑 |
| **db_vault.py** | 琥珀数据层 | `vault_accounts` 表；**只存取密文**，不负责加解密；名称/密码必填，网址/备注选填 |
| **vault_crypto.py** | 琥珀加密 | Windows DPAPI（CryptProtectData）加密/解密；密钥由系统绑定当前账户，不落盘 |
| **vault_search.py** | 模糊匹配 | 归一化（大小写/分隔符）+ 多字段加权打分；纯函数、无副作用，便于测试 |
| **tracker.py** | 计数核心 | 线程安全 `Lock`；累计各键次数；跨天归档；重启恢复当天数据；时间源可注入 `now_fn`（便于测试跨天，生产默认读系统日期） |
| **listener.py** | 键盘监听 | `pynput.keyboard.Listener`；仅键盘（含修饰键），鼠标不计 |
| **scheduler.py** | 定时任务 | `midnight_loop` 等 24:00 跨天滚动；`periodic_save` 每 20s 落库 |
| **translate.py** | 翻译 | 百度翻译 API；`detect_direction` 自动判方向（含汉字→译英）；内存 LRU 缓存；错误码转人话；**永不抛异常** |
| **disk_audit.py** | C 盘体检（纯逻辑） | 三层识别：L1 环境变量 + `SHGetKnownFolderPath`（跨用户名/OneDrive 重定向）、L2 目录名/后缀模式（跨机器）、L3 内容特征（孤儿判定）；另有盘根系统大块头（休眠/页面文件/应用交换）单独报 **D 级——只能搬或关，不能删**；**E 级系统结构占用**（Windows 本体 / Program Files / Program Files (x86) / ProgramData）只报体积不给清理出路，量时整层跳过 WinSxS 等硬链接目录（含它们实测 44.8G/30.4s，跳过 10.0G/0.2s）；L1 命中后校验是否在本盘，不在的归 `off_drive` 不计入合计；按剩余比例切健康档位（25/15/10）；每个条目挂 `action`（clean/move/disable/keep/judge）说清下一步、挂 `group`（system/software/develop/cache/chat/personal/unknown）做归属汇总；`ledger_line()` 输出一条可复制的台账行（日期/容量/已解释/归属/前三/动作）供下次复检对比；**盘面盘点** `scan_top_regions`/`coverage_summary` 把盘根每个直接子项都列出来并标状态（已单列/已量完/没量完/需要管理员），`coverage_line` 给定位率与明细率、`coverage_gaps` 逐条说明没量到的原因——量区域时跳过已单列路径（`_norm_path` 统一正反斜杠，否则同一块空间会被算两次）；**结果缓存** `save_cache`/`load_cache`/`cache_freshness`（`disk_cache.json`，命中判据是剩余空间差 <1GB + 6 小时兜底，不看时间戳本身）让点开从 20 余秒变毫秒级；读不到（denied）与没量完（truncated）分开报，网盘仅在线文件单列 `cloud_bytes`；**只读**，只 `scandir`/`stat`，不删不移；整体 40s / 单项 15s / 系统目录 6s / 盘面盘点 45s 预算。**B/C 级判断线索** `_judge_clues`/`_busy_state`/`_recent_mtime`：普通用户认不出 `.vhdx`/`.pth`，所以不把「自己判断」甩回去，改给两个用户一定答得出的事实——「多久没动过」（文件取 mtime；目录给「最后增删于」+「里面最新改动也在」，浅扫深 2 层/最多 2000 条，因为目录节点 mtime 只看增删，会被 AppData 那种高频写子目录的地方骗到）和「有没有程序占着」（借 `O_RDWR` 打开一次探共享冲突 WinError 32，拿到答案立即关闭，不写一字节；拒绝访问 WinError 5 归 unknown 不猜；网盘仅在线文件坚决不探，一打开就会触发下载）；`_guess_kind` 按后缀给兜底大文件一个粗分类；**排序口径** `sort_items`（`LEVEL_ORDER` A→E，同档按体积倒序）——不再整体按体积排，否则第一行永远是 pagefile（28G，D 级只能搬）和 Windows 本体（35G，E 级动不得），用户打开第一眼看到的恰恰是他动不了的东西；没量到体积（`size=None`）的排在本档末尾但不跨档。audit 返回前就用这个口径排好（缓存存的就是它），UI 铺表复用同一函数，避免「缓存打开的表格」和「刚扫完的表格」顺序不一致；**同类合并** `merge_similar`（`MERGE_MIN_COUNT=3`）把同一规则命中 ≥3 次的 B/C 条目并成一行（`node_modules（JS 依赖） × 15`，size 为各条之和，详情列最大的 5 处 + 「另有 N 处」+ 最大一处的时间/占用线索）——实测 21 条 B 级里 20 条是几十 KB 的 `node_modules`，把真正的大户挤出屏幕；A 级不并（每条都要用户逐个动手）、D/E 不并（本来三五条）、L1 点名条目不并（天生唯一）；合并只改展示不改总量，`by_level`/`group_bytes` 求和与合并前逐字节一致；被并掉的路径经 `scan_top_regions(extra_skip=...)` 交给盘面盘点，否则同一块空间会被再量一遍；**分片计量** `path_size_sharded`/`ShardCache`（`shard_cache.json`，gitignore）：大目录按子目录切开，每片单独计时，**数全的片记进缓存、下一轮直接读结论**，没数完的片不缓存（半截数字下次只会更歪）——解决「同一个目录两次扫出 36.2G / 42.4G，用户不知道该信哪个」，实测 uv 缓存 30.5 → 67.7 → 81.9 GB 三轮收敛到真值，第四轮 0.0s 全命中；切分层数 `SHARD_MAX_DEPTH=2`，判据是「第一层条目 > 200」**加上**「`_walk_size` 数不完就切开重数」（uv 的 `cache` 只有 12 个子项、底下 `archive-v0` 有 229 万文件，只看第一层会一路漏过去）；缓存失效三条件：分片 mtime 变了（1 秒容差，刚写过的文件 mtime 会抖 1–2 毫秒）、`older_than_days` 口径不同、超过 7 天（目录 mtime 看不到深层改动） |
| **pet_ui/app.py** | 界面主类 | 透明漂浮窗（人物轮廓+阴影）、拖拽拎起、左键开合入口面板、帧预生成 |
| **pet_ui/orbit_menu.py** | 左键入口面板 | 八张卡片沿弧面错位（`ARC` 错位 + 宽度同步收窄成月牙弧）；Pillow 整幅离屏渲染（2 倍超采样 + LANCZOS）；悬停换蓝调描边；命中测试按「行 + 卡片横向范围」翻译成条目；底部圆钮/点空白/再点桌宠都能收起；投影先在面板底色上混合成不透明像素再用圆角遮罩，避免抠色镶粉边 |
| **pet_ui/renderer.py** | 图像渲染 | `_prepare_pet` / `_make_shadow` / `_compose_frame` / `frame_to_photo` / 占位图 |
| **pet_ui/animations.py** | 动画 | 呼吸循环、点击挤压回弹、拖拽拎起状态机 |
| **pet_ui/popup.py** | 提示气泡 | 自适应圆角卡片（只剩正文：标题/徽章区已随统计气泡删除）、到点淡出、气泡跟随与关闭兜底；关机提醒粉紫渐变卡片 |
| **pet_ui/heatmap.py** | 热力图 | 26 键实时热度、环形扩散特效、HOT KEY 统计 |
| **pet_ui/table.py** | 历史表格 | `ttk.Treeview` 三列（日期/次数/MVP 键）、隔行变色；全部历史按日期倒序（最近的排最前） |
| **pet_ui/schedule.py** | 日程表 | 独立日程窗口（卡片+勾选+进度条，第三列完整汉字日期时间）；头顶角标（临近截止变红） |
| **pet_ui/vault_ui.py** | 琥珀界面 | 密码库窗口（**打开即列全部条目**、搜索框只作可选过滤）、模糊匹配列表、**单击选中 / 双击解密显示**、明文自动清屏、新增/编辑（密码留空即不改，密码框有小眼睛） |
| **pet_ui/translate_ui.py** | 翻译界面 | `Ctrl+Alt+T` 正则热键读剪贴板；后台线程请求 + 令牌防串号；玄墨译文卡片（跟随桌宠、Esc/✕ 关闭）；右键手打窗口（Enter 翻译 / Shift+Enter 换行） |
| **pet_ui/disk_ui.py** | C 盘体检界面 | 只读窗口：表格（项目/大小/等级/这是什么）+ 选中看判定依据 + 「在资源管理器打开」；扫描在后台线程，队列回主线程渐进渲染；详情文字长短不一，`_disk_fit_height` 跟着调窗口高度（否则选中一条多行证据就把底部按钮挤出可视区）；**同类合并行**在路径标签里写明「同类共 N 处，最大的一处在 …」，不摆单条路径（否则会让人以为那一行就是一个目录）；没量完的项大小前面加「≥」（`size_text`）——`36.2 GB` 精确到小数点后一位会被当成测量结果，实际含义是「数到 36.2 就收工了」；**不提供删除按钮** |
| **pet_ui/theme.py** | 常量 | 配色（含玄墨 `INK_*`，琥珀与翻译共用）、DPI 与动画参数集中管理 |
| **clipboard_stack.py** | 剪贴板夹数据层（纯逻辑） | 内部按「新 → 旧」排列（`[0]` 最新），**文本/图片/混合统一后进先出**；连续重复内容去重；条数（`MAX_ITEMS=60`）与总字节（`MAX_TOTAL_BYTES=80MB`）双重封顶，只从最旧端丢；图片存 **PNG 压缩字节**而非位图（4K 截图 30MB → 1~3MB）；批次按 6 秒间隔自动分组；取用游标存**对象引用**而非下标（途中新内容 `insert(0)` 会让下标整体后移）；`_round_done` 区分「还没开始」与「已取完一轮」；不碰剪贴板、不碰 tk、不写日志，时间由 `now=` 注入 |
| **clipboard_watch.py** | 剪贴板监听与读写 | 用 `GetClipboardSequenceNumber` 轮询（300ms，序列号变了才真读，开销近乎为零，避免 `AddClipboardFormatListener` 的消息循环）；读 `CF_UNICODETEXT` / `CF_DIB`；识别 `ExcludeClipboardContentFromMonitorProcessing`、`CanIncludeInClipboardHistory=0` 等「别记录我」标记，命中就跳过；**自我写入不回声**（`mark_self_write()`）；写图片走 `CF_DIB`（PIL 不能直接写系统剪贴板，不引入 pywin32） |
| **clipboard_paste.py** | 自动粘贴 | 三条现实约束收在这里：① `Ctrl+Alt+V` 触发时修饰键还按着，必须先等三秒键全松开再发，否则变成 `Ctrl+Alt+V`（Word 里是「选择性粘贴」）；② `SetForegroundWindow` 会被系统静默拒绝，按回去后**验证** `GetForegroundWindow` 真的是目标；③ 发送前再验一次前台，**绝不在桌宠自己的窗口里打字**，宁可不粘 |
| **pet_ui/icon_ui.py** | 换头像界面 | `IconMixin`：入口面板的「换头像」子页（上传照片… / 按键气泡开关 / 删除上传头像 / 默认与上传头像列表）；选图走系统对话框，导入在后台线程，删除仅允许作用于 `assets/user/` |
| **pet_ui/clipboard_ui.py** | 剪贴板夹面板 | `ClipboardMixin`：面板只从桌宠菜单打开（**全局只留 `Ctrl+Alt+V` 一个热键**）；面板内只认鼠标——滚轮/单击选中、**双击直接粘贴**、行尾小垃圾桶删单条、`Del` 删选中、`Esc` 只关不粘、**右上角 ✕ 关面板**（只关不粘，空面板也在）、右上角「清空」需**点两下**才真清；后台每 0.4s 记录「最近一个外来前台窗口」（面板从桌宠打开时，当场记只会记到桌宠自己）；粘贴走单线程队列串行发送 |

> 拆分后各模块通过 Mixin 混入 `PetApp`（`AnimationMixin` / `PopupMixin` / `HeatmapMixin` / `TableMixin` / `ScheduleMixin` / `VaultMixin` / `TranslateMixin` / `ClipboardMixin`），
> `main.py` 的 `from pet_ui import PetApp` 无需任何改动，UI 行为与拆分前完全一致。

## 三、数据模型

```sql
CREATE TABLE daily_stats (
    date  TEXT PRIMARY KEY,   -- '2026-10-12'
    count INTEGER NOT NULL    -- 当天总次数（仅键盘，含修饰键）
);

CREATE TABLE daily_key_stats (
    date  TEXT NOT NULL,      -- '2026-10-12'
    key   TEXT NOT NULL,      -- 按键名（如 'e'、'space'）
    count INTEGER NOT NULL,   -- 该键当天次数
    PRIMARY KEY (date, key)
);
```

- 每天 24:00：把当天总次数与各键次数写入上述两表 → 清空 → 开始新的一天
- `db.get_daily_mvp()`：查询全部历史记录（日期 | 次数 | MVP 键，按日期倒序）；MVP 键仅从 26 个英文字母中选出

### 待办日程表

```sql
CREATE TABLE todo (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,               -- 待办标题
    due_at     TEXT NOT NULL,               -- 截止时间 'YYYY-MM-DD HH:MM'（排序键）
    done       INTEGER NOT NULL DEFAULT 0,  -- 0未完成 / 1已完成
    done_at    TEXT,                        -- 完成时刻（勾掉留一天用）
    created_at TEXT DEFAULT (datetime('now','localtime'))  -- 创建时间，调试用
);
CREATE INDEX idx_todo_due_at ON todo(due_at);
```

业务规则（用户定稿）：
- **勾掉留一天**：`done=1` 时写入 `done_at`；查询时只显示 `done_at` 属于当天的已完成项，第二天自动隐藏。
- **没做轮换下一天**：`done=0` 的未完成项 `due_at` 不随日期变化，第二天查询自然还在。
- **排序**：`ORDER BY due_at` 升序（近→远）。
- **单字段 `due_at`**：既做排序，又经 `format_due()` 转成汉字 `2026年10月19日 14时00分` 展示，还能用 `substr(due_at,1,10)` 统计今天/过期/未来。
- **无优先级、无完成率/近7天统计**。

列表第三列显示完整汉字日期时间（近→远）；已过期标红、今天截止标粉。
新增待办时用户只填「年月日时分」数字框，由 `_compose_due()` 拼成 `due_at` 存库。

待办查询由 `db_todo.get_today_todos()` 实现：`WHERE done=0 OR done_at LIKE '今天%' ORDER BY due_at`。

### 琥珀（vault_accounts）

```sql
CREATE TABLE vault_accounts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,   -- 条目名（如 'GitHub'），**必填**，搜索主字段
    url          TEXT,            -- 网址，**选填**（域名参与搜索）
    password_enc TEXT NOT NULL,   -- 密码**密文**（DPAPI，见 vault_crypto），**必填**，绝不存明文
    username     TEXT,            -- 已弃用（保留列，前端不再录入）
    aliases      TEXT,            -- 已弃用（保留列）
    note         TEXT,            -- 备注，**选填**，低权重参与搜索
    created_at   TEXT DEFAULT (datetime('now','localtime')),
    updated_at   TEXT DEFAULT (datetime('now','localtime'))
);
```

字段口径（用户定稿）：**名称、密码必填；网址、备注选填**。
`username` / `aliases` 两列保留在表里（不影响旧数据、无需迁移），
但录入界面不再展示、不再写入，恒为空。

功能流程（用户定稿）：
```
录入(手动) → 加密落库 → 桌宠右键「琥珀」 → 搜索框 + 模糊匹配
→ 选中 → 解密显示 → 自动清屏
```

- **加密（vault_crypto.py）**：用 Windows **DPAPI**（`CryptProtectData`）
  加密后再写库，密钥由系统绑定当前登录账户，本程序不管理/不落盘任何密钥。
  含附加熵（限定本程序）。密文**只能在同一台机器、同一 Windows 账户**下解开；
  拷库到别的机器/账户无法解密。密码明文只在内存中短暂存在，用完即弃，
  **不写日志、不进异常消息**。
- **模糊匹配（vault_search.py）**：不是精确查询。先归一化（统一小写、
  去掉空格/连字符/下划线/点等），于是 `GitHub` / `github` / `git-hub` 视为同一形态；
  再对 名称 / 网址域名 / 备注 多字段加权打分，完全相等 > 前缀 > 子串，
  支持打半截、直接粘完整链接。（账号/别名两路仍保留在打分函数里，
  但因前端不再录入、恒为空，实际不参与。）
- **显示与清屏（pet_ui/vault_ui.py）**：窗口**打开即列出全部条目名**
  （按名称升序），不再要求先输关键词。
  **单击只选中**（确认要操作哪一条，不揭露任何内容），**只有双击才解密显示密码**；
  没有「显示密码」按钮、也不绑回车——全窗口只留双击这一条揭密路径。
  搜索框仍在，但降级为可选过滤（输入即缩小范围，空词铺全表），不再是必经一步。
  列表高度随条目数自适应（4–18 行，`LIST_MAX_ROWS`），条目增减时同步窗口尺寸。
  点两行之间的空白不做任何事（Listbox 的 `nearest` 会指向最近行，不拦住就会
  弹出别条的密码）。同一条目在 0.4 秒内被重复触发只弹一次气泡（`REVEAL_DEBOUNCE`），
  否则气泡会「建好—拆掉—再建」闪一下。
  气泡内**同时展示名称 + 网址 + 备注 + 密码**；密码可一键复制、网址可一键打开；
  明文显示在只读框里，可点「✕」或按 `Esc` 手动关闭，
  倒计时（`REVEAL_SECONDS=12` 秒）后也会自动清空关闭。
  **气泡配色为「玄墨极简」专属体系**（`INK_*` 常量，墨灰底 + 左侧细线），
  与左键「今日战报」的锡金国潮刻意分开，互不影响。
- **编辑（更新已有条目）**：选中条目 → 点「编辑」→ 名称/网址回填、
  **密码框留空**（留空表示不修改原密码）；也可按 `Esc` 取消。
  保存走 `db_vault.update_account()`（密码传 `None` 保持原值）。
  避免「删了重录」这种既费事又容易删错的操作。

### 翻译（不落库）

```
复制文本 → Ctrl+Alt+T → translate.translate() → 玄墨译文卡片 → 关掉即散
右键「翻译」→ 输入框手打 → Enter → 同一张卡片
```

- **不落库、不写历史**：翻译内容只在内存里走一趟，卡片关掉就没了。
  退出程序后不留下任何查询痕迹（复制的内容会发给第三方，没必要持久化）。
- **方向判断**：含汉字 → 译成英文，否则 → 译成中文（中英混排按中文算）；
  最终以百度返回的 `from` 字段为准，不盲信本地判断。
- **内存缓存**：进程内 LRU（`CACHE_SIZE=256`），同一个词/句不重复请求，
  既省额度又让重复查询瞬回（卡片上会标「缓存」）。
- **密钥**：`.env` 里的 `BAIDU_APPID` / `BAIDU_KEY`，不进代码、不进仓库；
  没配置时只提示一句，不影响其它功能。

### 剪贴板夹（不落库）

```
复制 → 后台轮询发现序列号变化 → 读内容入栈 → 取用时写回剪贴板 → 直接粘贴
```

- **只存内存、退出即散**：不落库、不写日志、不写历史，口径与翻译一致。
  剪贴板里必然流过密码/验证码/银行卡号，而这个程序里本来就有密码库，
  所以宁可退出即失效。图片存 PNG 压缩字节，不存位图。
- **统一后进先出**：文本、图片、混合内容一个规则——取用永远从**最新**那条开始，
  连按就是 最新 → 次新 → … → 最旧；条目取过**不消失**，只有显式删除才掉。
  代价（明确定稿接受）：复制十张图连按十次，出来的是第 10 张到第 1 张。
- **不打断系统 `Ctrl+V`**：不注册低级键盘钩子、不拦截按键，栈只作用于显式取用动作。
- **模拟按键不计入统计**：自动粘贴发出去的 `Ctrl+V` 用 `CountManager.mute(0.35)`
  开静默窗口，否则按一次热键会凭空给自己加 4 次击键。

## 四、图标方案

- **默认**：`find_icon()` 自动扫描 `assets/` 目录，优先选带透明通道的 PNG（人物轮廓最适合做桌宠），找不到透明图时回退到任意第一张图片（png/jpg/jpeg/gif/bmp）
- **更换**：直接把图片放进/替换 `assets/` 目录，重启程序即可生效（无需改代码、无需改配置；多张图时按上述规则取一张）
- **透明图处理**：`_prepare_pet()` 等比缩放到 `PET_HEIGHT` 高度，保留人物轮廓，`_compose_frame()` 在人物底部叠加柔和椭圆阴影
- **无透明图兜底**：居中裁切 + 圆角遮罩 + 边缘羽化，避免矩形生硬
- **立体互动动画**：呼吸（人物上浮+阴影缩放）、点击挤压回弹、拖拽拎起（阴影缩小+人物上浮）

## 五、运行

```bash
cd D:\keyboard_pet
# 方式一：uv
uv run python main.py
# 方式二：pip + python
python -m pip install -r requirements.txt
python main.py
# 或直接双击 run.bat
```

## 六、交互说明

| 操作 | 效果 |
|------|------|
| 待机 | 呼吸动画：人物轻微上下浮动，阴影随之缩放 |
| 拖动图标 | 拖到任意位置（拖拽时人物"拎起"：阴影缩小、人物上浮） |
| 左键单击 | 挤压回弹动画 + 开合轨道菜单（日程表 / 历史所有 / 键盘热力图 / 琥珀 / 翻译 / **换头像** / 剪贴板夹 / C 盘体检 / 一键最小化 / 退出）。左键原先是「气泡 + 日程」双弹，2026-12-13 起收敛成唯一入口，右键入口已移除 |
| 轨道面板浏览 | 紧凑的浅薄荷色面板，图标和文字沿弧线错落排列。当前项以青绿色粗体突出，其余项淡化。滚轮或 ↑/↓ 切换焦点，条目经过中央时轻轻弹起。点击当前项或按 Enter 执行，按 Esc 或点空白关闭 |
| 面板收起 | 再点桌宠 / 按 Esc / 点面板空白，三者任一 |
| 头顶角标 | 常驻显示「N 待办」；存在临近截止（≤12h）的待办时由粉色变红 |
| 右键 | **已移除**：入口统一到左键菜单，不再一条功能一个右键项 |
| 菜单 → 历史所有 | 弹出表格，展示全部历史记录（日期 | 次数 | MVP 键），按日期倒序（最近的排最前） |
| 菜单 → 键盘热力图 | 弹出 26 键实时热度面板 |
| 菜单 → 琥珀 | 打开琥珀搜索窗口（**输入名字才检索**，模糊匹配 + 点击解密显示；支持新增/编辑/删除） |
| 菜单 → 翻译 | 打开翻译输入窗口（**中英互译，自动判方向**），Enter 翻译 / Shift+Enter 换行 |
| `Ctrl+Alt+T` | 复制任意文本后按下：**直译剪贴板**，译文卡片飘在桌宠头顶；剪贴板没文字则退化为打开输入窗口 |
| 菜单 → 剪贴板夹 | 打开栈面板（最新在最上面）。**滚轮或单击**选中、**双击直接粘贴**并关面板、行尾**小垃圾桶**删这一条、`Del` 删选中、`Esc` 只关不粘、右上角 **✕ 关面板**（空面板也有）、右上角**清空**点两下才真清 |
| `Ctrl+Alt+V` | **不弹面板**，从栈顶取一条直接粘到光标处；连按即 最新 → 最旧。焦点拿不到时只提示、不硬发 |
| 菜单 → C 盘体检 | 打开**只读**体检窗口：点开先看上次结果还能不能用（判据是剩余空间，差不到 1GB 且不到 6 小时就直接秒显，容量/档位仍用实时值），否则重扫；标题栏显示剩余空间 + 扫描时刻 + 健康档位（>25% 健康 / 15~25% 关注 / 10~15% 偏紧 / <10% 危险）+ 系统本体合计；第二行**按归属汇总**（系统本体 / 已装软件 / 开发环境 / 缓存 / 聊天 / 个人），第三行**覆盖率**（全盘已定位百分之多少、其中多少说清到条目、还差多少没量到及原因），「盘面清单」按钮列出盘根每一块及其量到的程度（含读不到的受保护目录）；列表按 C 盘占用大户排行（A 随时可删 / B 删了要重建 / C 自己判断 / D 只能搬或关 / E 动不得），选中可看归属 + 判定依据 + 下一步动作并跳转资源管理器；底部**复制台账**一键把台账行放进剪贴板、「重新扫描」无条件重扫；**不删不移** |
| 菜单 → 一键最小化 | 最小化所有可见窗口回到桌面（不关闭） |
| 菜单 → 退出 | 退出程序（自动落库） |

> 历史查看统一使用 `ttk.Treeview` 表格呈现，带「日期」「次数」「MVP 键」三列表头及纵向/横向滚动条。

## 七、健壮性与设计细节

1. **异常兜底**：`main.py` 用全局 try/except 包围，任意异常写入 `pet.log` 而非无声退出；`pet_ui._load_icon` 图片加载失败时回退到 `_placeholder_icon()` 占位图并记日志。
2. **跨天前置检查**：`tracker.increment()` 在每次 +1 前先检查日期是否变化（`now != self._today`），若已跨天立即归档旧的一天再计数，避免依赖 `midnight_loop` 线程因休眠/挂起漏滚动。
3. **长按计数口径**：长按一键时 `pynput` 自动重复触发 `on_press`，每次均 +1，与单击效果一致（均计入）。
4. **落库容错**：`tracker.persist()`、跨天归档均用 try/except 包裹，写库失败只记日志，不拖垮程序。
5. **翻译不阻塞界面**：请求在后台线程跑，结果用 `root.after(0, …)` 甩回主线程再碰控件（与天气线程同一套路）；带请求令牌，连按 `Ctrl+Alt+T` 只显示最后一次的结果，不会被慢请求反向覆盖。热键监听、翻译请求任意一步失败都只记日志，不影响计数与呼吸动画。
6. **时间源可注入**：`CountManager(now_fn=...)` 接收一个返回 `'YYYY-MM-DD'` 的函数（默认 `datetime.now()`），`db.get_daily_mvp(today=...)` 同理。跨天滚动、重启恢复、盲盒 MVP 这些依赖「今天是几号」的逻辑因此可以在测试里把日期直接拨到次日，不必等真实零点、也不会因为测试跑在 23:59 而偶发失败。`weather_loop` 也有同类注入参数，口径一致。

## 八、UI 设计（已优化）

1. **DPI 感知**：`main.py` 在创建窗口前开启 `SetProcessDpiAwareness(2)`（per-monitor），解决高分屏下 `tkinter` 文字模糊成像素块的问题。
2. **提示气泡**：`_popup()` 绘制玄黑描金圆角卡片，正文单块、到点淡出；「今日战报」统计气泡与冠军徽章、冠军登场动画已于 2026-12-13 删除（统计信息走「历史所有」）。
3. **气泡跟随**：拖拽图标时，已显示的悬浮气泡通过 `_on_motion` 同步重定位，不再留在原地（`_active_popup` + `_popup_offset`）。
4. **历史表格美化**：`_show_table` 用粉色头部卡片 + `ttk.Style`（行高 32、隔行变色、清晰微软雅黑 UI 字体），并 try/except 兜底样式失败。
5. **左键入口面板（轨道菜单）**：`orbit_menu.py` 用 Pillow 离屏渲染（2 倍超采样 → LANCZOS 缩小）。连续游标驱动条目的错位、倾斜和弹起动画，点击命中跟随条目的垂直位置。**先缩到最终尺寸再套圆角遮罩**，避免 Tk 抠色时出现粉边。画布用 `place` 精确贴合窗口，避免边缘露出抠色。
