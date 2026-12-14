# 键盘计数桌宠 

一个常驻桌面的桌宠，唯一职责是记录你**每天敲击键盘的次数**。

## 功能
- **全局键盘计数**：任你怎么在哪个软件打字都算（仅键盘，鼠标不计）。
- **每天 24:00 刷新**：前一天次数自动归档，新的一天从 0 开始。
- **历史记录**：按天存进 SQLite，可查全部历史（表格展示，最近日期排最前）。
- **桌宠头像**：默认提供八只猫，可从「换头像」菜单切换；上传照片即时生效，也可以从上传头像列表删除。个人照片保存在本机，不随仓库提交。
  - 上传照片默认走 AI 抠背景（人物从背景里抠出来，背后透出桌面）。抠图是可选依赖，需要额外装一次：`uv sync --extra bgremove`（约两三百兆，首次使用还会下几 MB 模型）。没装也能上传，只是按圆角方块显示。
- **日程表**：点击桌宠弹出独立日程窗口（卡片+勾选+进度条），头顶角标常驻「N 待办」，临近截止半天变红。
- **点击提示**：左键单击弹出「宝宝今天点击键盘的次数是 X，快去休息吧~」。
- **一键最小化**：右键选择后，把当前所有可见窗口全部最小化（不关闭）回到桌面，桌宠仍在原位。
  - 已知限制：Windows 权限隔离（UIPI）下，无法最小化以**管理员身份运行**的窗口（如管理员终端、任务管理器），这些会被静默跳过；其它虚拟桌面上的传统程序也会被一并最小化。
- **琥珀（密码本）**：从桌宠菜单打开独立窗口，**打开即列出全部条目**（搜索框只作可选过滤，模糊匹配名称/网址/备注）。密码经 Windows DPAPI 加密后才落库，明文只在内存短暂存在；**单击只选中、双击才解密**，**12 秒后自动清屏**。支持新增/编辑/删除。
- **翻译（中英互译）**：复制任意英文/中文后按 **Ctrl+Alt+T**，桌宠头顶直接弹出译文卡片；也可以右键「翻译」手打。方向自动判断（含汉字→译英，否则→译中），查过的词有内存缓存，不重复耗额度。
- **开机自启动**：右键菜单里可开/关，开机自动常驻。

## 运行
```bash
# 1. 安装依赖（Python 3.8+）
pip install -r requirements.txt

# 2. 填 .env（没有就新建一个，与本文件同目录）
#    QWEATHER_HOST / QWEATHER_KEY   —— 和风天气（天气播报用）
#    BAIDU_APPID / BAIDU_KEY        —— 百度翻译（翻译功能用）
#    地址：https://fanyi-api.baidu.com/manage/developer

# 3. 启动
python main.py
```

## 安装包构建

翻译和天气的凭据可在桌宠菜单「API 设置」填写。
百度翻译需要 APP ID 和 API Key，和风天气需要 API Host 和 API Key。
「测试连接」使用当前表单内容，「保存」即时生效。
凭据保存在本机用户数据目录，调用额度以各自服务商账号为准。

在 Windows 上运行 `packaging/build_windows.ps1 -Package installer`，
生成带安装向导的 `dist/installer/KeyboardPet-Setup-*.exe`。
未在界面保存凭据时，安装版翻译也可读取 `BAIDU_APPID` 和 `BAIDU_KEY` 环境变量，或在
`%LOCALAPPDATA%\KeyboardPet\.env` 配置同名变量。
需要 Windows x64、Python 3.11、uv、PyInstaller 和 Inno Setup 6。

在 macOS 上运行 `bash packaging/build_macos.sh`，生成
`dist/KeyboardPet-macOS-*.dmg`。macOS 首次全局键盘监听需要在
「系统设置 → 隐私与安全性 → 输入监控」中授权。
macOS 版本不包含 Windows 专属的琥珀、剪贴板夹、C 盘体检和一键最小化。
也可以在 GitHub Actions 手动运行 Build installers 工作流分别构建两个平台。

> 没填百度翻译的 key 也能正常跑，只是点翻译会提示「还没配置」。

## 使用
- **拖动**：按住图标拖到任意位置。
- **左键单击**：弹气泡显示今天次数，同时弹出日程窗口（待办列表）。
- **头顶角标**：常驻显示「N 待办」，有任务临近截止半天时变红。
- **右键** → 菜单：
  - 历史所有（以表格形式展示全部历史，倒序，最近的日期在最前）
  - 键盘热力图（26 键实时热度）
  - 琥珀（密码本，输入关键词才检索）
  - 翻译（中英互译，也可直接 Ctrl+Alt+T 译剪贴板）
  - 一键最小化（最小化所有窗口回到桌面，不关闭）
  - 开机自启动（勾选 = 开启）
  - 退出

## 数据
数据库 `keyboard_stats.db`，表 `daily_stats`：
| date | count |
|------|-------|
| 2026-10-12 | 1234 |

按天聚合，一行代表一天。程序每天 00:00 会把当天次数写入该表并开始新 day。

### 待办日程表（todo）
| 字段 | 类型 | 说明 |
|------|------|------|
| id | INTEGER | 主键，自增 |
| title | TEXT | 待办标题 |
| due_at | TEXT | 截止时间 'YYYY-MM-DD HH:MM'（排序键） |
| done | INTEGER | 0未完成 / 1已完成 |
| done_at | TEXT | 完成时刻（勾掉留一天用） |
| created_at | TEXT | 创建时间 |

- **勾掉留一天**：完成项当天显示，第二天自动隐藏。
- **没做轮换下一天**：未完成项自然顺延到第二天继续展示。
- **排序**：按截止时间升序（近→远）。
- **汉字展示**：`due_at` 经 `format_due()` 显示为 `2026年10月19日 14时00分`，列表第三列完整日期时间。
- **无优先级、无完成率/近7天统计**。

## 图标
桌宠自动使用 `assets/` 目录下的一张图片作为图标（优先带透明通道的 PNG）。想换图：直接替换 `assets/` 里的图片，重启程序即可生效，无需改代码、无需改配置。

## 模块结构
```
main.py          入口（含异常兜底）
autostart.py     开机自启动（启动文件夹 + VBS 静默启动器）
logger.py        运行日志（pet.log）
config.py        配置与路径（find_icon 自动扫描 assets/ 图标）
db.py            SQLite 按天聚合（含全部历史）
db_todo.py       SQLite 待办数据层（todo 表）
db_vault.py      SQLite 琥珀数据层（vault_accounts 表，只存密文）
vault_crypto.py  琥珀加密层（Windows DPAPI，密钥不落盘）
vault_search.py  琥珀模糊匹配（归一化 + 多字段加权打分，纯函数）
listener.py      全局键盘监听
tracker.py       线程安全计数 + 跨天滚动
scheduler.py     24:00 刷新 + 每 20s 落库
translate.py     翻译（百度翻译 API，纯逻辑 + 内存缓存）
pet_ui/          界面包（拆分自原单文件）
  ├ app.py         PetApp 主类：窗口/图标/拖拽/菜单
  ├ renderer.py    图像流水线（Pillow）
  ├ animations.py  呼吸/挤压/拎起动画
  ├ popup.py       气泡 + MVP 徽章特效
  ├ heatmap.py     键盘热力图
  ├ schedule.py    日程表（独立窗口 + 头顶角标）
  ├ vault_ui.py    琥珀（搜索 + 解密显示 + 自动清屏）
  ├ translate_ui.py 翻译（热键快译 + 输入窗口 + 玄墨译文卡片）
  ├ table.py       历史表格
  ├ minimize.py    一键最小化（EnumWindows + ShowWindowAsync）
  └ theme.py       配色与参数常量
assets/          桌宠图标（find_icon 自动发现，替换图片即换图）
```
完整说明见 `PROJECT_STRUCTURE.md`。
