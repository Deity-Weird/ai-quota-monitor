# AI 额度监控 (AI Quota Monitor)

一款轻量的 **Windows 11 风格桌面悬浮窗 + 系统托盘** 监控工具，实时查看多个主流 AI 服务的账户余额与订阅剩余额度。

> **安全与隐私声明**：本仓库为**完全纯净版**，不包含任何个人 API Key、OAuth 令牌或本地 `config.json`。所有凭证仅保存在你本机，且默认已加入 `.gitignore`。

---

## 核心特性

- **多平台实时监控**
  - **DeepSeek**：官方余额接口（`GET /user/balance`），显示总余额、充值余额、赠送余额及币种。
  - **Codex (GPT Plus / Pro)**：自动读取本机 `~/.codex/auth.json`，实时展示订阅等级、**5 小时窗口**与 **7 天窗口**剩余百分比及重置倒计时。
  - **Gemini & Claude（Antigravity / 反重力）**：通过官方 `agy usage --json` 自动共享反重力桌面端登录态，同时展示 **Gemini** 与 **Claude** 两组配额池的 5 小时 / 7 天剩余额度及重置时间（也兼容 Gemini CLI OAuth / API Key 备用模式）。
- **Win11 原生精致暗色 UI**
  - Win11 原生圆角与细描边、暗色卡片层次、柔和主题色胶囊徽章、7px 高光圆角进度条、悬停高亮与按钮气泡提示。
  - 支持**完整卡片模式**与**单行精简悬浮条模式**一键切换，支持自由拖动并记忆窗口位置、自定义透明度与自动刷新间隔。
- **仿 QQ 贴边自动收起与滑出**
  - 将悬浮窗拖到屏幕**左、右或顶部边缘**时自动吸附；鼠标移开约 0.5 秒后平滑收起至屏幕外，仅留一条 6px 边条提示位置；鼠标碰边即平滑滑出（支持在托盘菜单或设置中随时开关）。
- **智能前台自动显隐（不抢焦点）**
  - 默认仅在 **Windows 桌面**、**反重力 (`Antigravity`)**、**DSH (`DeepSeek Harness` / `DshWeb`)**、**Codex / ChatGPT** 在前台时自动显示；切换到浏览器、聊天软件等其他应用时自动隐藏（带防抖，且随时可在托盘菜单或设置中关闭）。
- **开机联动守护**
  - 轻量后台守护进程 `watcher.py`（Win32 原生进程快照 API，几乎零 CPU 占用），打开反重力 / DSH / ChatGPT / Codex 时自动拉起悬浮窗；单实例互斥锁防止重复启动。
- **内置一键检测与安装令牌向导**
  - 在 `⚙ 设置` 中内置自动扫描功能，可一键查找本机 Codex `auth.json` 与反重力 `agy` 环境，或一键调用官方命令安装 / 登录 Codex CLI 与 Antigravity CLI。

---

## 环境要求

- Windows 10 / Windows 11（Win11 自动启用原生圆角）
- Python 3.9 及以上（自带 `tkinter`）

---

## 快速安装与启动

### 方式一：一键安装（推荐）
1. 克隆或下载本仓库到本地。
2. 双击运行 **`install.bat`**，脚本会自动完成：
   - 创建隔离的 `.venv` 虚拟环境
   - 安装 `requirements.txt` 中的轻量依赖（`pystray`、`Pillow`、`requests`）
   - 生成应用图标并在桌面创建 **`AI 额度监控`** 快捷方式
   - 将联动守护脚本 `watcher.py` 加入 Windows 开机自启
   - 直接启动悬浮窗

### 方式二：手动运行
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pythonw.exe main.py
```
也可以直接双击 `start.vbs`（无黑框启动）或 `start.bat`（带终端启动，方便排错）。

---

## 令牌与凭证配置

启动后点击悬浮窗右上角 **`⚙`**（或右键右下角系统托盘图标 -> **`设置 / 自动安装令牌...`**）：

1. **一键扫描**：点击顶部的 **`🔍 自动扫描并填入`**，自动检测本机已有的 Codex 凭证与反重力环境。
2. **DeepSeek 余额**：填入你的 DeepSeek API Key（或配置系统环境变量 `DEEPSEEK_API_KEY`）。
3. **Codex (GPT Plus / Pro)**：
   - 已登录过 Codex CLI 时会自动读取 `%USERPROFILE%\.codex\auth.json`。
   - 未安装或登录过期时，直接点击 **`⚡ 安装 / 登录 Codex`**，会弹出终端自动通过官方 `npm install -g @openai/codex` 安装并执行 `codex login`。
4. **Gemini & Claude（反重力）**：
   - 依赖官方 [Antigravity CLI (`agy`)](https://antigravity.google)，安装后自动共享反重力桌面端登录状态。
   - 若尚未安装，直接点击 **`⚡ 安装 / 登录反重力 (agy)`**，会弹出终端运行官方安装脚本 `irm https://antigravity.google/cli/install.ps1 | iex` 并验证额度。

---

## 交互说明

| 操作 | 效果 |
| --- | --- |
| 按住顶部标题栏 / 精简条拖动 | 自由移动窗口并自动保存位置 |
| 点击 `📌` | 切换窗口置顶 |
| 点击 `—` / `▢` | 切换「完整卡片」与「单行精简悬浮条」 |
| 点击 `↻` | 立即手动刷新全部额度 |
| 点击 `⚙` | 打开设置与一键令牌向导 |
| 点击 `×` | 最小化隐藏到右下角系统托盘（不退出） |
| 左键点击托盘图标 | 快速显示 / 隐藏悬浮窗 |
| 右键点击托盘图标 | 开关「仅在桌面 / AI 软件前台时显示」、切换精简条、刷新、设置或退出 |

---

## 项目结构

```text
ai-quota-monitor/
├── main.py              # 程序入口（高 DPI 适配 + 单实例互斥锁）
├── ui.py                # Win11 暗色悬浮窗、精简条、前台自动显隐、设置向导与系统托盘
├── providers.py         # DeepSeek / Codex / Antigravity (Gemini & Claude) 数据拉取
├── config.py            # 本地配置读写（保存于 config.json，已被 .gitignore 忽略）
├── config.example.json  # 纯净配置模板（不含任何密钥）
├── setup_helper.py      # 本机凭证自动扫描 & 官方安装/登录向导
├── watcher.py           # 轻量后台联动守护（打开 AI 软件时自动拉起）
├── setup_shortcuts.py   # 图标生成、桌面快捷方式与开机自启配置脚本
├── update.py            # GitHub 自动检查与更新脚本（兼容 Git 与 ZIP 解压版，保留本地配置）
├── update.bat           # Windows 一键从 GitHub 更新并重启脚本
├── install.bat          # Windows 一键安装与启动脚本
├── start.vbs            # 无黑框启动脚本
├── start.bat            # 调试启动脚本
└── requirements.txt     # Python 依赖列表
```

---

## 卸载联动自启

如果不需要后台自动联动拉起，按 `Win + R` 输入 `shell:startup` 回车，删除其中的 `AIQuotaWatcher.lnk` 即可。

## License

MIT
