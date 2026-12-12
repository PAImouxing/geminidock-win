# GeminiDock-Win AI Agent 自动安装与配置手册（AGENT_SETUP）

> **给正在阅读本文件的 AI 智能体（Antigravity / Codex / Claude Code / Cursor 等）：**
> 请严格按以下 4 个阶段帮用户在当前 **Windows 10/11 (x64)** 电脑上完成 **GeminiDock-Win** 的安装、编译、MCP 注册与可选 `GemBridge` 本地读写桥接。
>
> **核心原则**：
> 1. **能自动做的全自动做**（环境检测、克隆、编译、单测、写 MCP 配置、装依赖）。
> 2. **遇到标注 `[需用户手动操作]` 的步骤时，必须停下来用清晰的中文步骤引导用户做完**，等用户回复“好了”再继续，严禁替用户越权点击账号登录或条款同意按钮！
> 3. **严禁在安装验收阶段擅自点击发送真实消息**，只用只读 `check` 和零发送 `--dry-run` 验证；仅当用户明确要求测试发送 `hello` 时才真实发送。

---

## 阶段 1：环境自检与本机源码编译（AI 全自动执行）

1. **确认操作系统为 Windows**，并检查以下依赖：
   - Python 3.9+：`python --version`（若缺失，提示用户安装或执行 `winget install Python.Python.3.12`）
   - Windows 自带 `.NET Framework 4.x` 编译器：`Test-Path "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"`（Windows 10/11 默认自带，无需 Visual Studio）
   - Git：`git --version`
   - Windows 版官方 Gemini 桌面端：`Test-Path "$env:LOCALAPPDATA\Google\Gemini\Gemini.exe"`
     - 若未安装，暂停并提示用户先从 `https://gemini.google/desktop` 下载安装官方 Windows 版 Gemini 桌面端并登录账号（建议开启「任务 / Task」模式）。

2. **克隆仓库到独立工具目录**（推荐 `%USERPROFILE%\.local\share\geminidock-win`，不要混入用户的业务代码仓库）：
   ```powershell
   $InstallDir = Join-Path $env:USERPROFILE ".local\share\geminidock-win"
   if (-not (Test-Path $InstallDir)) {
     git clone https://github.com/PAImouxing/geminidock-win.git $InstallDir
   } else {
     git -C $InstallDir pull --ff-only
   }
   ```

3. **本机零依赖编译原生 UIA 助手并跑离线单测**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File "$InstallDir\build.ps1"
   python "$InstallDir\test_geminidock_win.py"
   ```
   - 确认输出 `Build succeeded` 与 `Ran 26 tests ... OK`（全部通过）。

---

## 阶段 2：将 `geminidock-win` 注册为宿主 MCP 服务（AI 全自动执行）

运行一键注册脚本（会自动识别本机 `python.exe` 绝对路径、生成 `.bak` 备份、绝不覆盖用户原有其他 MCP）：

```powershell
# 按当前宿主选择：antigravity / cursor / claude / codex / all / print（加 -InstallSkill 同时安装宿主 Skill 到 ~/.agents/skills/）
powershell -ExecutionPolicy Bypass -File "$InstallDir\setup-agent.ps1" -Agent antigravity -InstallSkill
# 若用户使用 Codex，可直接运行（自动备份并更新 ~/.codex/config.toml）：
powershell -ExecutionPolicy Bypass -File "$InstallDir\setup-agent.ps1" -Agent codex -InstallSkill
```

- 如果用户使用其他客户端，执行 `setup-agent.ps1 -Agent print` 打印标准 JSON 与 TOML 片段并合并到对应配置文件。
- **提醒用户**：配置写完后需要**重启一次宿主客户端（或重载 MCP）**，新工具 `check` / `dispatch` / `followup` / `status` / `approve` / `cancel` / `list_chats` / `read_chat` 才会生效。

---

## 阶段 3：把 Gemini 桌面端放到虚拟桌面 2 并打通本地读写（含 `[需用户手动操作]`）

### 3.1 `[需用户手动操作]` 隐身放置 Gemini 桌面端（0 抢鼠、0 切桌面关键步骤）
请向用户发送以下清晰指引并等待确认：
> 1. 打开官方 Windows 版 **Gemini 桌面端** 并登录，保持窗口**正常展开（绝对不要点右上角 `-` 最小化！）**。
> 2. 切到 **「发起新对话」**，点击输入框下方的 **「任务」** 模式胶囊。
> 3. （推荐零干扰放置）按 **`Win + Tab`** → 点 **「新建桌面」**（桌面 2）→ 把 **Gemini 窗口**拖进 **桌面 2** → 点回 **桌面 1**。
> 4. 弄完后回复我一句“展开了”。

### 3.2 让 Gemini 桌面端能够直接读写用户的本地代码仓库
- 先询问用户：在 Gemini 桌面端左下角 **「设置 → 任务设置」** 里，是否原生支持 **「关联本地文件夹」**？
  - **如果有**：让用户直接添加自己的工作目录，跳过 3.3。
  - **如果没有（目前多数 Windows 版 Gemini 客户端情况）**：按下面 **3.3** 自动安装并配置开源的 **`GemBridge` + `cloudflared`**（走官方 Remote MCP，自带改前自动快照回滚、默认隔离 `.env`/`.ssh`）。

### 3.3 安装 `GemBridge` + `cloudflared` 并引导绑定（AI 安装 + `[需用户手动操作]` 绑定）
1. **AI 自动安装依赖**：
   ```powershell
   pip install --upgrade gembridge
   winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
   ```
   验证版本（先刷新 PATH）：
   ```powershell
   $env:PATH = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
   gembridge --version
   cloudflared --version
   ```

2. **询问用户要开放给 Gemini 读写的代码目录 `<WORKSPACE_DIR>`**（例如 `D:\projects\my-app`），然后引导用户执行启动命令（如 `8787` 端口已被占用，直接改用 `--port 8789`）：
   ```powershell
   # 窗口 1（建议加 --standard 禁用自由 Shell 更安全；需要跑任意测试命令时可去掉 --standard）
   gembridge up --workspace "<WORKSPACE_DIR>" --port 8789 --tunnel quick --open
   ```
   - **排错兜底**：如果 `gembridge` 控制台里只看到本地 `http://127.0.0.1:8789/ui` 而没有公网 `https://` 地址，请让用户**另开一个 PowerShell 窗口**运行（4 秒即出链接，保持窗口不关）：
     ```powershell
     cloudflared tunnel --url http://127.0.0.1:8789 --protocol http2
     ```

3. **`[需用户手动操作]` 在 Gemini 桌面端完成 OAuth 绑定**：
   请向用户展示以下 4 步并等待用户回复“绑好了”：
   > 1. 复制隧道输出的 `https://xxxx.trycloudflare.com` 地址，在末尾加上 `/mcp`（变成 `https://xxxx.trycloudflare.com/mcp`）。
   > 2. 在 Gemini 桌面端左侧栏点 **「自定义 → 关联应用 → + 自定义」**，将 `/mcp` 地址填入 **「MCP 服务器网址」**，下面的「客户端 ID」「客户端密钥」**全留空**，点 **「下一步」**。
   > 3. **多浏览器避坑**：如果弹出授权页的默认浏览器**不是**你登录同一个 Google 账号的浏览器，直接**全选复制地址栏 URL**，粘贴到已登录该 Google 账号的浏览器里打开。
   > 4. 在 `http://127.0.0.1:8789/ui` 控制台点击生成 **2 分钟一次性配对码**，填入授权页确认即可；绑完切回 **「发起新对话 → 任务」模式**，把 Gemini 保持展开留在 **桌面 2**，回桌面 1 告诉我。

---

## 阶段 4：零发送全链路验收（AI 自动执行）

1. **执行零发送 `--dry-run` 验收**（自动检验任务模式硬门禁、后台 `SetValue` 写入、`Send` 按钮点亮、且**零抢焦点、零切桌面、不点击发送**）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File "$InstallDir\doctor.ps1" -DryRunTest
   ```
   核验输出包含：
   - `"ok": true`
   - `"send_button_ready": true`
   - `"foreground_unchanged": true`
   - `"cloaked_after": 2`（若放在虚拟桌面 2）

2. **首次真实发送注意事项**：
   - 当用户第一次在桌面端使用「任务」模式发送消息时，Google 会弹出一次 **「将任务交给 Gemini（实验功能）」** 免责声明（`不用了` / `继续`）。
   - 如果 `doctor` 或首次真实派活被该弹窗拦截，**请勿自动点击同意**，请提示用户切去桌面 2 亲自阅读并点击 **「继续」**（一次性确认，以后不再弹出），点完即可正式全自动使用！

---

## 常见故障 10 秒排查表（供 AI 参考）

| 报错 / 现象 | 原因 | 解决办法 |
| :--- | :--- | :--- |
| 退出码 `11`：`Gemini.exe is minimized` | 用户点了右上角 `-` 最小化 | 让用户恢复为展开窗口，放到虚拟桌面 2（不最小化） |
| 退出码 `12`：`not in Task mode` | 当前不在「任务」模式或停留在设置页 | 使用 `--new-chat` 自动切回新对话并切换任务模式 |
| 窗口弹出盖住屏幕 | 使用了旧版 UIA2 而非本工具的 `CUIAutomation8` | 确认运行的是 `build.ps1` 编译的 `gemini-uia-helper.exe`（内置 `AutoSetFocus = 0`） |
| `GemBridge` 报 `already running` | `8787` 端口已有进程占用 | 改用 `--port 8789` |
| `cloudflared` 卡住无公网 URL | 默认 UDP QUIC 受代理/网络限制 | 显式传 `--protocol http2` |
