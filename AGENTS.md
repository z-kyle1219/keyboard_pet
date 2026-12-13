# AGENTS.md

键盘计数桌宠（Windows）。常驻桌面的桌宠，记录每天敲击键盘次数 + 待办日程。Python 3.8+，uv 管理依赖，tkinter 渲染，pynput 全局监听，SQLite 存数据。

## 命令

- 装依赖：`uv sync`
- 运行：`uv run python main.py`（或 `python main.py` / 双击 `run.bat`）
- 测试：`uv run pytest`
- 快速语法检查：`uv run python -m py_compile <改动的文件>`

改完代码至少跑一遍 `uv run pytest` 再收尾。

## 架构与数据流

```
listener.py（pynput 全局键盘监听，仅键盘）
  → tracker.py（线程安全计数 + 按键明细 + 跨天滚动）
  → db.py（daily_stats 按天聚合 / daily_key_stats 按键明细）
  → db_todo.py（todo 待办表）
  → db_vault.py（vault_accounts 琥珀表，只存密文）
  ↳ vault_crypto.py（Windows DPAPI 加解密）+ vault_search.py（模糊匹配，纯函数）
scheduler.py（后台线程：24:00 跨天刷新 + 每 20s 落库）
translate.py（翻译：百度翻译 API，纯逻辑 + 内存缓存，不落库）
clipboard_stack.py（剪贴板夹：纯逻辑栈，新→旧，时间可注入）
  ↳ clipboard_watch.py（轮询序列号 + 读写文本/DIB + 隐私标记）
  ↳ clipboard_paste.py（自动粘贴：等修饰键松开 + 还焦点 + 防污染统计）
  ↳ pet_ui/clipboard_ui.py（ClipboardMixin：面板 + Ctrl+Alt+V）
autostart.py（开机自启动：默认开启，ensure_enabled() 幂等校正启动项 VBS）
pet_ui/（界面包，各模块通过 Mixin 混入 PetApp）
main.py（入口，全局 try/except 兜底，退出前落库）
```

改 UI 时注意：`main.py` 用 `from pet_ui import PetApp`，不要破坏这个导入。

## 约定

- **计数口径**：仅键盘（含修饰键），鼠标不计。长按一键时 pynput 自动重复触发 `on_press`，每次 +1。
- **跨天**：`tracker.increment()` 每次 +1 前先检查日期，跨天立即归档再计数——不要依赖 `midnight_loop` 线程（它可能因休眠漏滚动）。时间源走 `CountManager(now_fn=...)` 注入，新增跨天相关代码也用注入的 `self._now()`，不要在类里直接写 `datetime.now()`——否则跨天没法测。
- **待办规则**：勾掉留一天（`done=1` 写入 `done_at`，当天显示次日隐藏）；未完成项自然顺延下一天；`due_at` 单字段既做排序又经 `format_due()` 转汉字展示。
- **落库容错**：`persist()` / 跨天归档都用 try/except 包住，写库失败只记日志，不拖垮程序。
- **琥珀（密码存储）口径**：密码**永不存明文**——`vault_crypto.encrypt()`（Windows DPAPI）加密后才写 `vault_accounts`；明文只在内存短暂存在，不写日志、不进异常消息。模糊匹配在 `vault_search.py`（归一化 + 加权打分），不要改成 SQL 精确查询。UI 是**打开即列全部条目、单击只选中、双击才显示密码**——别再改回「空词不铺列表」的搜索驱动：那样每查一次都得先想起名字，比直接看列表慢。搜索框只作可选过滤，空词照样铺全表。**单击不揭露任何内容**（手滑点错不该把明文晾出来），**只有双击才解密**、12 秒自动清屏——不设「显示密码」按钮、不绑回车，全窗口只留双击这一条揭密路径。代价是打开窗口即把账号名摊在屏幕上（截图/投屏会带出去）。
- **自启动口径**：**默认开机自启动，无 UI 开关**。`main()` 启动时调 `autostart.ensure_enabled()`（幂等：启动项内容绑定当前解释器/项目路径，不一致才重写），失败只记 warning 不拖垮启动。左键入口面板不要再加自启动开关。启动项是「启动」文件夹里的 `KeyboardPet.vbs`（纯 ASCII，用 pythonw 静默跑）。
- **头像来源与切换口径**：优先级为 `icon_state.json` 记住的那张 → `assets/clack-clack/` 默认猫 → `assets/` 根目录自动发现的本地图 → `assets/user/` 上传图；都没有才回退占位水母图。`assets/clack-clack/` 里的八只默认猫和动画属于仓库资源。**本机照片与用户上传头像不入库**，根目录照片遵循图片 gitignore，`assets/user/` 整目录 gitignore。 `config.PET_ICON` 是**运行时可变**的当前图标，改它请走 `config.set_current_icon()`（同时写状态文件），换图请走 `PetApp.change_pet_icon()`（会重载渲染，并以**底部中心**为锚点保持窗口位置——别直接调 `_load_icon()`，它内部的 `geometry` 会把桌宠弹回左上角，除非你按老位置重排）。
  - `assets/user/`：用户上传的照片，**整目录 gitignore**（与 `assets/*.png` 同一条隐私红线），`pet_icon.delete_icon()` 只允许删这里的文件。
  - `assets/clack-clack/`：仓库提供的八只默认猫及打字/换班动画。新安装且没有状态文件时默认黑猫；已有状态选择优先保留。
  - 上传流程：`pet_icon.import_icon()` 收图（EXIF 转正 + 长边压到 800）→ 可选 AI 抠背景 → 落到 `assets/user/`。**抠图是可选依赖**（`uv sync --extra bgremove`，会拉 numpy/onnxruntime/opencv/scipy 约两三百兆），没装就静默跳过、退回原图由渲染层圆角兜底——抠图失败绝不能让「换头像」整体失败。导入必须放后台线程（首次要下模型），线程里不碰 tkinter。
  - 选图对话框**必须传 `initialdir`**（`config.pick_start_dir()`：上次选图目录 → 系统「图片」库）：不给的话 Windows 从「文档」起步，照片基本不在那儿。选完用 `config.remember_pick_dir()` 记住目录。
- **翻译口径**：中英互译走百度翻译 API，密钥在 `.env`（`BAIDU_APPID` / `BAIDU_KEY`），不进代码。**翻译内容不落库、不写历史、不写日志**——查完即散。请求必须放后台线程（`root.after(0, ...)` 回主线程），绝不能在 UI 线程阻塞。
- **剪贴板夹口径**：**只存内存、退出即散**，不落库、不写日志（剪贴板里会流过密码/验证码，而本项目自带密码库）。**文本/图片/混合统一后进先出**：取用永远从最新那条开始，条目取过不消失。**全局只留 `Ctrl+Alt+V` 一个热键**，面板只从桌宠菜单打开，面板内只认鼠标（滚轮/单击选、双击粘、行尾垃圾桶、右上角清空要两下、右上角 ✕ 关面板只关不粘，与 `Esc` 同义）。不要给「打开面板」再加热键，也不要加低级键盘钩子拦 `Ctrl+V`——那会打断所有人正常的粘贴。

## 坑（真踩过的，别重犯）

- **透明窗**：Windows tkinter 不支持逐像素 alpha，用 `transparentcolor` 抠色（品红 `#ff00ff`）。不要试图用 alpha 通道。
- **柔边阴影**：用多层同心椭圆模拟，不要用渐变/模糊（渲染不了）。
- **高分屏模糊**：窗口创建前必须先 `SetProcessDpiAwareness(2)`（per-monitor），否则文字糊成像素块。
- **图标**：优先带 alpha 通道的 PNG；无透明图时走「居中裁切 + 圆角遮罩 + 边缘羽化」兜底，避免矩形生硬。
- **自动粘贴的三个坑**：① `Ctrl+Alt+V` 触发时修饰键还按着，直接发 `Ctrl+V` 会变成 `Ctrl+Alt+V`（Word 里是「选择性粘贴」）——必须等修饰键全松开；② `SetForegroundWindow` 会静默失败，返回成功不等于真的换过去了，必须用 `GetForegroundWindow` 复核；③ pynput 模拟的按键会被自己的全局监听数进去，发送前要 `CountManager.mute()` 开静默窗口（否则一次粘贴凭空 +4 次击键）。
- **焦点不能靠「打开那一刻」记**：面板从桌宠菜单打开时，前台已经是桌宠自己。所以 `clipboard_ui` 用后台线程每 0.4s 记录「最近一个外来前台窗口」，并且发送前再验一次——**绝不在桌宠自己的窗口里打字**，拿不到焦点就只提示、不硬发。

## 红线（Never）

- **桌宠图标是用户本地人物照片（含隐私），永不入库。** `assets/*.{png,jpg,jpeg,gif,bmp}` 已 gitignore。仓库是 public，历史上出过误提交事故——每次 commit 前扫一眼 diff 确认没混进隐私文件。
- **不代用户 git commit。** 提交由用户自己完成，规范为英文 conventional commit。
- 涉及隐私 / 个人信息时先提醒、保守处理，再操作。
