# AI 全局规则 + 右键启动（Windows 便携版）

当前版本：**0.0.9**（见 VERSION）。

这是一份可交给其他 Windows 用户使用的独立安装包，包含：

- 全局规则、记忆路由、模板和自检工具；
- **Windows 11 右键一级菜单直达「在此打开 AI 终端」**：优先通过原生稀疏包 + `IExplorerCommand` COM 扩展直接注入 Win11 一级右键菜单（保留 Win11 新版右键样式，无需点「显示更多选项」）；未开启开发者模式的 Win11 电脑可选一键回退为经典完整右键菜单（纯 HKCU，卸载自动还原）；
- **Windows Terminal 自动排查、自动下载安装与自动版本更新兼容**：Win10/Win11 安装与自检均自动排查 Windows Terminal（缺失时依次尝试 `winget`、GitHub 官方 `.msixbundle` 发行版、包内离线安装器自动补装）；右键入口永久绑定无版本号应用执行别名 `%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe`（Win11 COM 扩展也在每次点击时动态解析），彻底兼容微软商店后续自动更新；
- Claude Code / Codex / Grok / Antigravity / DeepSeek (DSH) 与直连 / 7899 代理选择；
- Antigravity 全局跨 AI 同事子代理 1 对 1 长期绑定与可视化终端联动：每个 `agy` 对话与一个独立持久的 Codex 对话一一永久绑定（对话框名称保持一致为 `<当前对话名称>-agy同事版`，有同名对话自动调用、无则自动创建），默认自动打开并复用独立可视化终端窗口实时展示提问、思考、测试与回复（严禁隐藏终端），且 `agy` 唯一改源码、Codex 审核并编写/运行交互测试（默认 `gpt-6.3-astra / max`，固定走 `7899` 代理，禁止过度设计）；
- Antigravity 全局单例终端看门狗：在选定代理正常启动 Antigravity 后自动开启独立终端监听，仅恢复闪退对话，全部 Antigravity 窗口正常关闭后自动退出；
- Antigravity 全局技能插件（`visual-explainer` 与 `humanizer`）：自动部署到 `%USERPROFILE%\.gemini\config\plugins\`，已做 Windows 路径/浏览器打开/CJK 排版及中文去 AI 味适配，通过 `agy plugin validate --strict` 严格校验；
- DeepSeek (DSH) 默认安装并启用 dsh-purge 插件（安装器与右键启动器共用同一个幂等助手脚本）；
- Codex 账号列表、用量显示与启动前账号切换；
- 选完 AI 和代理后，直接在右键目录进入工具自身的交互界面；
- 一键安装、卸载、安装检查和 SHA-256 完整性清单。

包内不含作者的会话记录、Cookie、Token、历史索引、启动器状态、项目数据、备份或个人绝对路径。

## 最快安装

1. 完整解压 ZIP；不要只单独复制某个脚本。
2. 可先安装 Claude Code、Codex、Grok、Antigravity 或 DeepSeek (DSH)；选择 DeepSeek (DSH) 时若已装 Node.js，启动器会在首次缺少时自动通过 npm 安装，其他未安装的工具在选择时会打开安装说明。DeepSeek (DSH) 会同时装上 dsh-purge 插件并应用宿主补丁，装完重启一次 DSH 生效。
3. 双击 `安装.cmd`。安装器会自动排查 Windows Terminal（Win10/Win11 均支持）：未安装时自动通过 `winget` / GitHub 官方包 / 包内安装器下载安装；已安装则直接绑定无版本号稳定别名 `wt.exe`，避免后续版本自动更新后失效。
4. 安装完成后，在任意文件夹空白处或文件夹图标上右键，**Windows 11 可在一级右键菜单直接看到「在此打开 AI 终端」（无需再点「显示更多选项」）**；若目标 Win11 电脑未开启开发者模式，安装器会提示可选回退为经典右键菜单（纯 HKCU，卸载自动还原）。
5. 双击 `检查安装.cmd` 可再次核验；如遇右键或终端异常，可运行 `.\检查安装.ps1 -Repair` 自动排查并修复。

不需要管理员权限；右键菜单只写当前用户的 `HKCU`。

## 默认安装位置

| 内容 | 位置 |
|---|---|
| 全局规则 | `%USERPROFILE%\.ai-global-rules` |
| 启动器 | `%USERPROFILE%\.local\bin\ai-picker.ps1` |
| 启动器配置 | `%USERPROFILE%\.local\bin\ai-tools.json` |
| Win11 一级右键菜单组件 | `%USERPROFILE%\.local\bin\win11-menu\`（稀疏包 `AITerminalContextMenu`） |
| 安装状态 | `%USERPROFILE%\.ai-global-rules-install.json` |
| Antigravity 看门狗 | `%USERPROFILE%\.ai-global-rules\tools\agy_watchdog.py` |
| 跨 AI 同事子代理桥接 | `%USERPROFILE%\.ai-global-rules\tools\agy_peer_subagent.py` |
| `agy` 全局 MCP / 插件 | `%USERPROFILE%\.gemini\config\mcp_config.json` 与 `plugins\ai-peer-subagents` |
| `agy` 全局技能插件 | `%USERPROFILE%\.gemini\config\plugins\visual-explainer` 与 `plugins\humanizer` |
| dsh-purge 插件 | `%USERPROFILE%\.dsh\profiles\dsh-tui\node_modules\dsh-purge-community` |
| dsh-purge 安装助手 | `%USERPROFILE%\.ai-global-rules\tools\install-dsh-purge.ps1` |
| 可恢复备份 | `%USERPROFILE%\.ai-global-rules-backup\时间戳-*` |

安装器会在以下用户文件中维护一个带明确起止标记的受管块：

- `%USERPROFILE%\.claude\CLAUDE.md`
- `%USERPROFILE%\.codex\AGENTS.md`

已有内容不会被整文件覆盖；重复安装只更新本包自己的受管块。块缺失、重复或损坏时，安装器会停止并保留备份。Codex 的全局 `~/.codex/AGENTS.md` 发现机制见 [OpenAI 官方说明](https://developers.openai.com/codex/guides/agents-md)。

## 右键启动流程

```text
选择 AI（1 Claude Code、2 Codex、3 Grok、4 Antigravity、5 DeepSeek (DSH)）
  → 选择代理或直连
  → Codex：显示账号和用量，选择账号
  → Antigravity：正常启动后自动在独立终端拉起单例看门狗（全部窗口正常关闭后看门狗自动退出）
  → 进入所选工具
```

- 选择代理时按键盘 `↑` 返回选择 AI；选择 AI 时按 `↑` 退出。
- 启动器不扫描、归类、恢复或清理历史会话，也不维护会话指针。
- 需要历史记录时，进入工具后使用各 CLI 自己的会话命令。
- 启动目录就是右键点击的目录；启动器不会替你切换项目。
- DeepSeek (DSH) 基于 `@deepseek-ai/dsh` + `@deepseek-harness-tui/dsh-tui` 在右键目录直接进入终端交互界面；本机已安装 Node.js 时首次选择会自动通过 npm 安装（需要网络，会先走所选代理或直连），也可手动运行 `npm install -g @deepseek-ai/dsh @deepseek-harness-tui/dsh-tui`。启动前会在当前会话自动将全局 npm 目录前置到 `PATH`，避免与桌面端内置旧版冲突。
- 首次选择 Codex 且没有 `codex-auth` 时，会通过 npm 安装 `@loongphy/codex-auth`；需要 Node.js、npm 和网络。缺少 npm 时打开 Node.js 下载页面。
- 三个常用账号命令参见 [codex-auth 简明使用手册](codex-auth使用手册.md)。
- 请先使用 `codex-auth login` 添加账号；列表及额度由第三方 `codex-auth` 提供，刷新需要网络。账号默认选中当前账号，按上下方向键选择、回车确认、Esc 取消。
- 支持已由 `codex-auth` 管理的 OpenAI 官方 API Key；选择列表会标明 API Key 和脱敏指纹，以便区分同一邮箱下的多个密钥。若已有官方 API Key 格式的 Codex 认证文件，可通过 `codex-auth import <认证文件路径> --alias <名称>` 添加；导入需要联网验证。认证文件含密钥，不要分享或提交到仓库。API Key 使用 API 计费，额度信息与 ChatGPT 订阅不同。

## DeepSeek (DSH) 与 dsh-purge

DeepSeek (DSH) 安装好后默认带 dsh-purge 插件。安装器在部署全局规则之后调用 `payload/global-rules/tools/install-dsh-purge.ps1`，该脚本做三件事：

1. 在 `dsh-tui` profile 安装 `dsh-purge-community`（优先用本机已有的 tarball 缓存，没有才走 GitHub 发行包）；
2. 固定三个用户级环境变量，避免插件猜错实例：`DSH_BASE`（npm 全局 `@deepseek-ai` 插件根）、`PURGE_PROFILE_DIR`（`~/.dsh/profiles/dsh-tui`）、`DSH_PROFILE=dsh-tui`；
3. 调用插件自带的 `apply` 应用宿主补丁；写入前插件自己先备份，可用面板的「回退」还原。

细节：

- 首次在右键菜单里选 DeepSeek (DSH) 时，启动器会再查一次：插件缺失就自动补齐（这时 profile 已经被 DSH 首次启动创建好了）。
- 安装时 DSH 还没启动过，安装器只提示 `pending-profile`，不中断安装；下次进入 DSH 自动补装。
- 跳过：`-SkipDshPurge`。用本地包：`-DshPurgeTarball D:\path\dsh-purge-community-1.7.20.tgz`。
- 单独重跑：`powershell -NoProfile -File "%USERPROFILE%\.ai-global-rules\tools\install-dsh-purge.ps1"`，加 `-DryRun` 只看计划；加 `-SkipApply` 只装不应用。
- dsh-purge 改的是 npm 全局 `@deepseek-ai` 里的宿主文件，重启 DeepSeek (DSH) 后生效。
- `检查安装.ps1` 会报插件版本和实例路径是否已固定，缺失只提示 `[WARN]`，不影响整体通过。

## 工具探测与配置

安装器按以下顺序寻找工具：

1. 显式参数 `-ClaudeExe`、`-CodexExe`、`-AntigravityExe`、`-DshExe`；
2. 当前 `PATH` 中的命令（Antigravity 支持 `agy`/`antigravity`，DeepSeek (DSH) 优先探测 `dsh-tui`/`dst`）；
3. `%LOCALAPPDATA%\agy\bin`、`%APPDATA%\npm` 等常见目录。

默认第一个网络选项是 `127.0.0.1:7899` 代理，第二个是“直连”。可编辑安装后的 `ai-tools.json` 调整代理、危险参数或工具路径。

> 当前 Claude/Codex 启动参数包含跳过权限确认的选项，只应在信任的目录使用。若希望每次确认权限，请从 `openArgs` 删除对应的 `dangerously-*` 参数。

## PowerShell 安装参数

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\安装.ps1
```

常用参数：

```powershell
# 明确指定工具
.\安装.ps1 -ClaudeExe C:\Tools\claude.exe -CodexExe C:\Tools\codex.exe -AntigravityExe C:\Tools\agy.exe -DshExe C:\Tools\dsh-tui.cmd

# 已有同名但非本安装器所有的目录时，确认覆盖（安装前仍会备份）
.\安装.ps1 -Force

# 只要 DeepSeek (DSH) 不带 dsh-purge，或改用本地发行包
.\安装.ps1 -SkipDshPurge
.\安装.ps1 -DshPurgeTarball D:\pkg\dsh-purge-community-1.7.20.tgz

# Win11 右键一级菜单模式：Auto（默认优先原生一级菜单，不支持时提示回退经典菜单）/ Native / Classic / LegacyOnly
.\安装.ps1 -Win11MenuMode Auto
.\安装.ps1 -Win11MenuMode Classic

# 跳过自动下载安装 Windows Terminal
.\安装.ps1 -SkipTerminalInstall

# 自动排查并修复右键菜单或缺失的 Windows Terminal
.\检查安装.ps1 -Repair

# 隔离测试：所有文件写入测试根，不碰真实注册表
.\安装.ps1 -TestRoot C:\Temp\AI-Package-Test `
  -ClaudeExe C:\Temp\fake-claude.cmd -CodexExe C:\Temp\fake-codex.cmd
```

安装器不修改 Windows Terminal 的 `settings.json`。Win10/Win11 安装时均会自动排查 Windows Terminal：缺失时依次尝试通过 `winget`、GitHub 官方 `.msixbundle`、包内安装器自动下载安装；写入右键菜单时只使用无版本号应用执行别名 `%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe`（Win11 原生 COM 扩展每次点击动态解析），彻底兼容 Windows Terminal 自动版本更新；若未安装或未启用别名则自动回退到 Windows PowerShell。

## 卸载

双击 `卸载.cmd`，或运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\卸载.ps1
```

卸载器会：

- 只删除 Claude/Codex 文件中的本包受管块；
- 只恢复本包安装前记录的右键菜单状态（含注销 Win11 原生一级菜单稀疏包 `AITerminalContextMenu`、移走 `win11-menu` 目录，以及还原经典右键菜单回退项）；
- 将已安装规则和启动器移入可恢复卸载备份；
- 如安装前已有同名规则/脚本，恢复原副本；
- 保留 Claude/Codex 会话和项目文件。

卸载不会动 DeepSeek (DSH) 里的 dsh-purge 插件和它固定的 `DSH_BASE` / `PURGE_PROFILE_DIR` / `DSH_PROFILE`：这是 DSH 自己的插件，不属于本安装包。需要还原宿主时，先在 dsh-purge 面板点「回退」，再按需 `dsh plugin --profile dsh-tui remove dsh-purge-community` 并清掉这三个用户级变量。

## 包结构

```text
安装.cmd / 安装.ps1
卸载.cmd / 卸载.ps1
检查安装.cmd / 检查安装.ps1
payload/
  agy-plugins/
    humanizer/
    visual-explainer/
  global-rules/
    tools/install-dsh-purge.ps1
  launcher/
  win11-menu/
    AppxManifest.xml
    AITerminalShellExt.dll
    AITerminalMenuHost.exe
    ai-terminal.ico
    Assets/
    src/
manifest.sha256
```

安装前会核对 `manifest.sha256`，任何缺失或哈希变化都会停止安装。安装后的规则目录也会生成独立哈希清单，供 `检查安装.ps1` 复核。

## 兼容边界

- 目标：Windows 10/11、Windows PowerShell 5.1 或 PowerShell 7。
- 使用某个 AI 前需先安装对应命令行工具；账号选择还需要 codex-auth 和已登录的账号。
- Windows 10 需要 Windows Terminal；Windows 11 可回退到 Windows PowerShell。
- 历史会话由 Claude Code/Codex 自己管理，启动器不依赖其本地会话文件布局。
- 全局规则是协作纪律与操作约束，仍服从平台系统/开发者指令。

## Antigravity 单例看门狗

选择 `4 Antigravity` 并选定代理或直连后，启动器会立即启动 `agy.exe`，并在后台调用 `%USERPROFILE%\.ai-global-rules\tools\agy_watchdog.py --ensure-daemon`：

1. 等待 `agy.exe` 进程真实启动并稳定存活后再行动；
2. 通过 Windows 命名互斥锁 `Local\AGY_Global_Watchdog_Mutex` 保证全机只开一个看门狗终端窗口（如果看门狗已在运行，不会重复弹窗，新开的反重力窗口会在 2 秒内自动纳入守护）；
3. 守护期间仅在某个对话发生真实闪退时自动重开该对话窗口并保留原网络配置，手动关闭或正常退出不误拉；
4. 当所有 Antigravity 窗口都正常关闭且无存活 `agy.exe` 进程时，看门狗终端自动正常退出。
