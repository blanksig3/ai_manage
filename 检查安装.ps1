[CmdletBinding()]
param(
    [string]$UserHome = $env:USERPROFILE,
    [string]$TestRoot = '',
    [switch]$SkipRegistry,
    [switch]$Repair
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$PackageId = 'ai-global-rules-context-launcher-v1'
$ManagedBegin = '<!-- AI-GLOBAL-RULES:BEGIN -->'
$ManagedEnd = '<!-- AI-GLOBAL-RULES:END -->'
$Win11ClassicMenuClsidPath = 'HKCU:\Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}'
$script:Failures = New-Object 'Collections.Generic.List[string]'
$script:Warnings = New-Object 'Collections.Generic.List[string]'

function Resolve-WindowsTerminal {
    foreach ($alias in @(
        '%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe',
        '%LOCALAPPDATA%\Microsoft\WindowsApps\Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe'
    )) {
        $expanded = [Environment]::ExpandEnvironmentVariables($alias)
        if (Test-Path -LiteralPath $expanded -PathType Leaf) { return (Get-FullPath $expanded) }
    }
    $cmd = Get-Command 'wt.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) {
        $candidate = if ($cmd.Path) { $cmd.Path } else { $cmd.Source }
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf) -and ($candidate -notlike '*\Program Files\WindowsApps\*')) {
            return (Get-FullPath $candidate)
        }
    }
    return ''
}
function Resolve-ShellPath {
    foreach ($name in @('pwsh.exe', 'powershell.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) {
            $candidate = if ($cmd.Path) { $cmd.Path } else { $cmd.Source }
            if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) { return (Get-FullPath $candidate) }
        }
    }
    return (Get-FullPath '%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe')
}
function Repair-WindowsTerminalIfMissing {
    $pkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
    $wt = Resolve-WindowsTerminal
    if ($wt -or $pkg.Count -gt 0) { return $wt }
    Write-Host '[REPAIR] 未检测到 Windows Terminal，正在尝试通过 winget 自动下载安装……' -ForegroundColor Cyan
    $wgCmd = Get-Command 'winget.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    $winget = if ($wgCmd) { if ($wgCmd.Path) { $wgCmd.Path } else { $wgCmd.Source } } else { [Environment]::ExpandEnvironmentVariables('%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe') }
    if ($winget -and (Test-Path -LiteralPath $winget -PathType Leaf)) {
        try { & $winget install --id Microsoft.WindowsTerminal -e --accept-package-agreements --accept-source-agreements } catch { }
    }
    return (Resolve-WindowsTerminal)
}

function Get-FullPath([string]$Path) { return [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Path)).TrimEnd('\') }
function Assert-ChildPath([string]$Child, [string]$Parent, [string]$Name) {
    $childFull = (Get-FullPath $Child) + '\'
    $parentFull = (Get-FullPath $Parent) + '\'
    if (-not $childFull.StartsWith($parentFull, [StringComparison]::OrdinalIgnoreCase)) { throw "$Name 超出用户目录：$Child" }
}
function Assert-SamePath([string]$Actual, [string]$Expected, [string]$Name) {
    if ((Get-FullPath $Actual) -ine (Get-FullPath $Expected)) { throw "$Name 路径不匹配：$Actual" }
}
function Pass([string]$Text) { Write-Host "[PASS] $Text" -ForegroundColor Green }
function Fail([string]$Text) { Write-Host "[FAIL] $Text" -ForegroundColor Red; $script:Failures.Add($Text) }
function Warn([string]$Text) { Write-Host "[WARN] $Text" -ForegroundColor Yellow; $script:Warnings.Add($Text) }
function Test-ManagedEntry([string]$Path, [string]$Expected) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { Fail "入口缺失：$Path"; return }
    $text = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)
    $begin = [regex]::Matches($text, [regex]::Escape($ManagedBegin)).Count
    $end = [regex]::Matches($text, [regex]::Escape($ManagedEnd)).Count
    if ($begin -ne 1 -or $end -ne 1) { Fail "入口受管块数量不正确：$Path"; return }
    if ($text -notlike "*$Expected*") { Fail "入口未指向安装规则：$Path"; return }
    Pass "入口受管块：$Path"
}
function Test-InstalledManifest([string]$Root) {
    $manifest = Join-Path $Root '.installed-manifest.sha256'
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { Fail '规则安装清单缺失'; return }
    $count = 0
    foreach ($line in [IO.File]::ReadAllLines($manifest, [Text.Encoding]::UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line -notmatch '^([0-9a-f]{64})  (.+)$') { Fail "规则清单格式错误：$line"; return }
        $path = Join-Path $Root ($Matches[2].Replace('/', '\'))
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Fail "规则文件缺失：$($Matches[2])"; return }
        $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($hash -ne $Matches[1]) { Fail "规则文件被改动：$($Matches[2])"; return }
        $count++
    }
    Pass "规则安装清单（$count 个文件）"
}

if ($TestRoot) {
    $UserHome = Join-Path (Get-FullPath $TestRoot) 'User'
    $SkipRegistry = $true
}
$UserHome = Get-FullPath $UserHome
$statePath = Join-Path $UserHome '.ai-global-rules-install.json'
if (-not (Test-Path -LiteralPath $statePath -PathType Leaf)) {
    Fail "安装状态缺失：$statePath"
    exit 1
}
$state = [IO.File]::ReadAllText($statePath, [Text.Encoding]::UTF8) | ConvertFrom-Json
if ($state.packageId -ne $PackageId) { Fail '安装状态 packageId 不匹配'; exit 1 }
try {
    Assert-SamePath ([string]$state.userHome) $UserHome 'userHome'
    Assert-ChildPath ([string]$state.rulesDir) $UserHome 'rulesDir'
    Assert-ChildPath ([string]$state.launcherDir) $UserHome 'launcherDir'
    Assert-SamePath ([string]$state.pickerPath) (Join-Path ([string]$state.launcherDir) 'ai-picker.ps1') 'pickerPath'
    Assert-SamePath ([string]$state.configPath) (Join-Path ([string]$state.launcherDir) 'ai-tools.json') 'configPath'
    Assert-SamePath ([string]$state.claudeEntry) (Join-Path $UserHome '.claude\CLAUDE.md') 'claudeEntry'
    Assert-SamePath ([string]$state.codexEntry) (Join-Path $UserHome '.codex\AGENTS.md') 'codexEntry'
} catch {
    Fail "安装状态路径越界或不匹配：$($_.Exception.Message)"
    exit 1
}
Pass '安装状态可读且归属正确'

$rulesDir = [string]$state.rulesDir
$pickerPath = [string]$state.pickerPath
$configPath = [string]$state.configPath
foreach ($path in @($rulesDir, $pickerPath, $configPath)) {
    if (Test-Path -LiteralPath $path) { Pass "存在：$path" } else { Fail "缺失：$path" }
}

$markerPath = Join-Path $rulesDir '.portable-package-owner.json'
if (Test-Path -LiteralPath $markerPath -PathType Leaf) {
    try {
        $marker = [IO.File]::ReadAllText($markerPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($marker.packageId -eq $PackageId) { Pass '规则目录所有权标记' } else { Fail '规则目录所有权标记不匹配' }
    } catch { Fail '规则目录所有权标记损坏' }
} else { Fail '规则目录所有权标记缺失' }

Test-InstalledManifest $rulesDir

$ruleEntry = (Join-Path $rulesDir 'CLAUDE.md').Replace('\','/')
Test-ManagedEntry ([string]$state.claudeEntry) $ruleEntry
Test-ManagedEntry ([string]$state.codexEntry) $ruleEntry

try {
    $cfg = [IO.File]::ReadAllText($configPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
    $ids = @($cfg.tools | ForEach-Object { $_.id })
    if (($ids -join ',') -eq 'claude,codex,grok,antigravity,dsh') { Pass '启动器工具配置：Claude、Codex、Grok、Antigravity、DeepSeek (DSH)' }
    else { Fail '启动器工具配置或顺序不正确' }
} catch { Fail "启动器配置无法解析：$($_.Exception.Message)" }

if (Test-Path -LiteralPath $pickerPath -PathType Leaf) {
    $pickerHash = (Get-FileHash -LiteralPath $pickerPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($pickerHash -eq [string]$state.hashes.picker) { Pass '启动器哈希' } else { Fail '启动器哈希不匹配' }
    $output = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $pickerPath -SelfTest 2>&1
    if ($LASTEXITCODE -eq 0 -and ($output -join "`n") -match 'SELFTEST PASS') { Pass '启动器 SELFTEST' }
    else { Fail "启动器 SELFTEST：$($output -join ' ')" }
}

$docsScript = Join-Path $rulesDir 'tools\check_docs.ps1'
if (Test-Path -LiteralPath $docsScript -PathType Leaf) {
    $output = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $docsScript -ProjectRoot $rulesDir -SkipStateCheck 2>&1
    if ($LASTEXITCODE -eq 0 -and ($output -join "`n") -match 'PASS') { Pass '全局规则文档结构与链接' }
    else { Fail "全局规则文档检查：$($output -join ' ')" }
}

$tokens = Get-ChildItem -LiteralPath $rulesDir -Recurse -File | Select-String -SimpleMatch '{{GLOBAL_RULES_ROOT}}','{{CLAUDE_ENTRY_PATH}}','{{LAUNCHER_PATH}}','{{BACKUP_ROOT}}' -ErrorAction SilentlyContinue
if ($tokens) { Fail '规则目录仍含安装令牌' } else { Pass '安装令牌已全部替换' }

$watchdogScript = Join-Path $rulesDir 'tools\agy_watchdog.py'
if (Test-Path -LiteralPath $watchdogScript -PathType Leaf) {
    Pass "Antigravity 看门狗脚本：$watchdogScript"
    $pythonExe = ''
    $pyCmd = Get-Command 'python.exe' -CommandType Application -ErrorAction SilentlyContinue | Where-Object { $_.Source -and ($_.Source -notlike '*\Microsoft\WindowsApps\*') } | Select-Object -First 1
    if ($pyCmd -and (Test-Path -LiteralPath $pyCmd.Source -PathType Leaf)) {
        $pythonExe = $pyCmd.Source
    } else {
        foreach ($pat in @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python*\python.exe'), 'C:\Python*\python.exe', 'D:\Python\Python*\python.exe')) {
            $hit = Get-Item -Path $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
            if ($hit -and (Test-Path -LiteralPath $hit.FullName -PathType Leaf)) { $pythonExe = $hit.FullName; break }
        }
    }
    if ($pythonExe) {
        $wdOutput = & $pythonExe -X utf8 $watchdogScript --self-test 2>&1
        if ($LASTEXITCODE -eq 0 -and ($wdOutput -join "`n") -match 'SELFTEST PASS') { Pass 'Antigravity 看门狗 SELFTEST' }
        else { Fail "Antigravity 看门狗 SELFTEST：$($wdOutput -join ' ')" }
    } else {
        Warn '未检测到 Python 3，跳过 Antigravity 看门狗自检。'
    }
} else {
    Fail "缺少 Antigravity 看门狗脚本：$watchdogScript"
}

$peerScript = Join-Path $rulesDir 'tools\agy_peer_subagent.py'
if (Test-Path -LiteralPath $peerScript -PathType Leaf) {
    Pass "跨 AI 子代理桥接脚本：$peerScript"
    if ($pythonExe) {
        $peerOut = & $pythonExe -X utf8 $peerScript --self-test 2>&1
        if ($LASTEXITCODE -eq 0 -and ($peerOut -join "`n") -match 'SELFTEST PASS') { Pass '跨 AI 子代理 SELFTEST' }
        else { Fail "跨 AI 子代理 SELFTEST：$($peerOut -join ' ')" }
    } else {
        Warn '未检测到 Python 3，跳过跨 AI 子代理自检。'
    }
    $agyMcpPath = Join-Path $UserHome '.gemini\config\mcp_config.json'
    $agyPluginJson = Join-Path $UserHome '.gemini\config\plugins\ai-peer-subagents\plugin.json'
    if ((Test-Path -LiteralPath $agyMcpPath -PathType Leaf) -and (Test-Path -LiteralPath $agyPluginJson -PathType Leaf)) {
        Pass 'Antigravity 全局跨 AI MCP 与插件已就绪（ai-peer-subagents）'
    } else {
        Warn 'Antigravity 全局跨 AI 插件尚未激活（重跑 安装.ps1 或从右键菜单启动 Antigravity 即自动配置）。'
    }
} else {
    Fail "缺少跨 AI 子代理桥接脚本：$peerScript"
}

$agyPluginsDir = Join-Path $UserHome '.gemini\config\plugins'
$expectedAgyPlugins = if ($state.PSObject.Properties['agyPlugins'] -and @($state.agyPlugins).Count -gt 0) {
    @($state.agyPlugins)
} else {
    @('humanizer', 'visual-explainer')
}
$agyExeCmd = Get-Command 'agy.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$agyExePath = if ($agyExeCmd -and (Test-Path -LiteralPath $agyExeCmd.Source -PathType Leaf)) {
    $agyExeCmd.Source
} elseif (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe') -PathType Leaf) {
    Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
} else {
    ''
}
$agyListMap = @{}
if (-not $TestRoot -and $agyExePath) {
    try {
        $agyListRaw = (& $agyExePath plugin list --json 2>$null) -join "`n"
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($agyListRaw)) {
            $agyListItems = $agyListRaw | ConvertFrom-Json
            foreach ($item in @($agyListItems)) {
                if ($item -and $item.PSObject.Properties['name']) {
                    $agyListMap[[string]$item.name] = $item
                }
            }
        }
    } catch { }
}
foreach ($pluginName in $expectedAgyPlugins) {
    $pluginRoot = Join-Path $agyPluginsDir $pluginName
    $manifestFile = Join-Path $pluginRoot 'plugin.json'
    $skillFile = Join-Path (Join-Path (Join-Path $pluginRoot 'skills') $pluginName) 'SKILL.md'
    if (-not (Test-Path -LiteralPath $manifestFile -PathType Leaf)) {
        Fail "Antigravity 全局插件清单缺失：$manifestFile"
        continue
    }
    try {
        $manifestObj = [IO.File]::ReadAllText($manifestFile, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if (-not $manifestObj.PSObject.Properties['name'] -or [string]$manifestObj.name -ne $pluginName) {
            Fail "Antigravity 全局插件名称不匹配：$manifestFile"
            continue
        }
    } catch {
        Fail "Antigravity 全局插件清单损坏：$manifestFile"
        continue
    }
    if (-not (Test-Path -LiteralPath $skillFile -PathType Leaf)) {
        Fail "Antigravity 全局技能文件缺失：$skillFile"
        continue
    }
    $skillText = [IO.File]::ReadAllText($skillFile, [Text.Encoding]::UTF8)
    if ($skillText -notmatch '(?s)\A---\r?\n.*?^name:\s*\S+.*?^description:.*?\r?\n---' -and $skillText -notmatch '(?sm)\A---\r?\n.*?^name:\s*\S+.*?^description:.*?\r?\n---') {
        Fail "Antigravity 全局技能 frontmatter 无效：$skillFile"
        continue
    }
    if ($pluginName -eq 'visual-explainer') {
        $veRender = Join-Path (Join-Path (Join-Path $pluginRoot 'skills\visual-explainer') 'kit') 'render.mjs'
        $veRef = Join-Path (Join-Path (Join-Path $pluginRoot 'skills\visual-explainer') 'references') 'kit.md'
        if (-not (Test-Path -LiteralPath $veRender -PathType Leaf) -or -not (Test-Path -LiteralPath $veRef -PathType Leaf)) {
            Fail "visual-explainer 伴随渲染/参考文件缺失：$pluginRoot"
            continue
        }
    }
    if ($agyExePath) {
        $valOut = & $agyExePath plugin validate $pluginRoot --strict 2>&1
        if ($LASTEXITCODE -ne 0) {
            Fail ("Antigravity 插件严格校验失败（{0}）：{1}" -f $pluginName, ($valOut -join ' '))
            continue
        }
        if (-not $TestRoot -and $agyListMap.Count -gt 0) {
            if (-not $agyListMap.ContainsKey($pluginName) -or -not [bool]$agyListMap[$pluginName].enabled) {
                Fail "Antigravity 插件未处于启用发现状态：$pluginName"
                continue
            }
            $skillsFound = if ($agyListMap[$pluginName].PSObject.Properties['skills']) { @($agyListMap[$pluginName].skills) } else { @() }
            if ($skillsFound -notcontains $pluginName) {
                Fail "Antigravity 未发现插件技能：$pluginName"
                continue
            }
        }
        Pass ("Antigravity 全局技能插件：{0}（严格校验与发现通过）" -f $pluginName)
    } else {
        Pass ("Antigravity 全局技能插件：{0}（文件与 frontmatter 完整；未检测到 agy.exe 跳过 CLI 校验）" -f $pluginName)
    }
}

$purgeProfile = Join-Path (Join-Path $UserHome '.dsh') 'profiles\dsh-tui'
$purgePkg = Join-Path $purgeProfile 'node_modules\dsh-purge-community\package.json'
if (Test-Path -LiteralPath $purgePkg -PathType Leaf) {
    try {
        $purgeVersion = [string](([IO.File]::ReadAllText($purgePkg, [Text.Encoding]::UTF8)) | ConvertFrom-Json).version
        Pass ("dsh-purge 插件：{0}（profile dsh-tui）" -f $purgeVersion)
    } catch { Warn 'dsh-purge 插件版本无法解析' }
} else {
    Warn ("dsh-purge 未安装：{0}；运行 tools\install-dsh-purge.ps1 或首次进入 DeepSeek (DSH) 时补齐。" -f $purgePkg)
}
$dshBase = [Environment]::GetEnvironmentVariable('DSH_BASE', 'User')
if ($dshBase -and (Test-Path -LiteralPath (Join-Path $dshBase 'dsh-agent-instructions\lib') -PathType Container)) {
    Pass 'dsh-purge 实例根已固定（DSH_BASE）'
} else {
    Warn 'dsh-purge 实例根未固定（DSH_BASE）；重跑 tools\install-dsh-purge.ps1。'
}
$missingPins = @()
$expectedPins = [ordered]@{ PURGE_PROFILE_DIR = $purgeProfile; DSH_PROFILE = 'dsh-tui' }
foreach ($key in $expectedPins.Keys) {
    if ([Environment]::GetEnvironmentVariable($key, 'User') -ne [string]$expectedPins[$key]) { $missingPins += $key }
}
if ($missingPins.Count -eq 0) { Pass 'dsh-purge profile 已固定（PURGE_PROFILE_DIR / DSH_PROFILE）' }
else { Warn ("dsh-purge profile 未固定：{0}；重跑 tools\install-dsh-purge.ps1。" -f ($missingPins -join '、')) }

if (-not $TestRoot) {
    $wtPkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
    $wtExe = Resolve-WindowsTerminal
    if (-not $wtExe -and $Repair) {
        $wtExe = Repair-WindowsTerminalIfMissing
        $wtPkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
    }
    if ($wtExe) {
        $wtVer = if ($wtPkg.Count -gt 0) { "v$($wtPkg[0].Version)" } else { '独立版' }
        Pass ("Windows Terminal 稳定入口（{0}，兼容自动更新）：{1}" -f $wtVer, $wtExe)
    } elseif ($wtPkg.Count -gt 0) {
        Warn ("已安装 Windows Terminal（v{0}），但未启用 wt.exe 应用执行别名；右键将自动回退 PowerShell。" -f $wtPkg[0].Version)
    } else {
        Warn '未检测到 Windows Terminal；可运行 .\检查安装.ps1 -Repair 或重跑 安装.cmd 自动下载安装。'
    }
}

if (-not $SkipRegistry -and -not [bool]$state.registrySkipped) {
    $win11Mode = if ($state.PSObject.Properties['win11MenuMode']) { [string]$state.win11MenuMode } else { 'LegacyOnly' }
    $win11PkgName = if ($state.PSObject.Properties['win11PackageName']) { [string]$state.win11PackageName } else { 'AITerminalContextMenu' }
    $win11Dir = if ($state.PSObject.Properties['win11MenuDir']) { [string]$state.win11MenuDir } else { Join-Path ([string]$state.launcherDir) 'win11-menu' }

    if ($win11Mode -eq 'Native') {
        $manifestFile = Join-Path $win11Dir 'AppxManifest.xml'
        $dllFile = Join-Path $win11Dir 'AITerminalShellExt.dll'
        $hostFile = Join-Path $win11Dir 'AITerminalMenuHost.exe'
        $iniFile = Join-Path $win11Dir 'launcher-config.ini'
        $missingMenuFiles = @($manifestFile, $dllFile, $hostFile, $iniFile | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) })
        if ($missingMenuFiles.Count -gt 0) {
            Fail ("Win11 原生右键菜单文件缺失：{0}" -f ($missingMenuFiles -join ', '))
        } else {
            $regPkg = @(Get-AppxPackage -Name $win11PkgName -ErrorAction SilentlyContinue)
            if (($regPkg.Count -eq 0 -or (Get-FullPath ([string]$regPkg[0].InstallLocation)) -ine (Get-FullPath $win11Dir)) -and $Repair) {
                Write-Host '[REPAIR] 正在重新注册 Win11 原生一级右键菜单……' -ForegroundColor Cyan
                try {
                    $regPkg | Remove-AppxPackage -ErrorAction SilentlyContinue
                    Add-AppxPackage -Register $manifestFile -ExternalLocation $win11Dir -ErrorAction Stop
                    $regPkg = @(Get-AppxPackage -Name $win11PkgName -ErrorAction SilentlyContinue)
                } catch { }
            }
            if ($regPkg.Count -eq 0) {
                Fail "Win11 原生一级右键菜单未注册：$win11PkgName"
            } elseif ((Get-FullPath ([string]$regPkg[0].InstallLocation)) -ine (Get-FullPath $win11Dir)) {
                Fail ("Win11 原生一级右键菜单位置不匹配：{0}" -f $regPkg[0].InstallLocation)
            } else {
                $iniText = [IO.File]::ReadAllText($iniFile, (New-Object Text.UnicodeEncoding($false, $true)))
                if ($iniText -like "*PickerPath=$pickerPath*") {
                    Pass "Win11 原生一级右键菜单：$win11PkgName（无需「显示更多选项」，运行时动态解析 wt.exe 兼容自动更新）"
                } else {
                    Fail "Win11 原生菜单配置未指向当前启动器：$iniFile"
                }
            }
        }
    } else {
        if ($win11Mode -eq 'ClassicOverride') {
            $inprocPath = Join-Path $Win11ClassicMenuClsidPath 'InprocServer32'
            if (Test-Path -LiteralPath $inprocPath) {
                Pass 'Win11 经典右键菜单回退：已启用（右击直接显示）'
            } else {
                Fail "Win11 经典右键菜单回退项缺失：$inprocPath"
            }
        }
        $classicChecks = @(
            [pscustomobject]@{ path='HKCU:\Software\Classes\Directory\shell\AITerminalHere'; variable='%1' },
            [pscustomobject]@{ path='HKCU:\Software\Classes\Directory\Background\shell\AITerminalHere'; variable='%V' }
        )
        foreach ($entry in $classicChecks) {
            $path = $entry.path
            if (-not (Test-Path -LiteralPath $path)) { Fail "右键项缺失：$path"; continue }
            $prop = Get-ItemProperty -LiteralPath $path -Name 'AIContextLauncherManaged' -ErrorAction SilentlyContinue
            $marker = if ($prop -and $prop.PSObject.Properties['AIContextLauncherManaged']) { [string]$prop.AIContextLauncherManaged } else { '' }
            $command = (Get-Item -LiteralPath (Join-Path $path 'command')).GetValue('')
            $launcherExe = ''
            if ($command -match '^"([^"]+)"') { $launcherExe = $Matches[1] }
            elseif ($command -match '^(\S+)') { $launcherExe = $Matches[1] }
            $brokenExe = (-not $launcherExe) -or (-not (Test-Path -LiteralPath $launcherExe -PathType Leaf)) -or ($launcherExe -like '*\Program Files\WindowsApps\*')
            if ($brokenExe -and $Repair -and $marker -eq $PackageId) {
                $wtRep = Resolve-WindowsTerminal
                $shellRep = Resolve-ShellPath
                $newCmd = if ($wtRep) {
                    '"{0}" -d "{1}" "{2}" -NoExit -NoProfile -ExecutionPolicy Bypass -File "{3}" -WorkingDir "{1}"' -f $wtRep, $entry.variable, $shellRep, $pickerPath
                } else {
                    '"{0}" -NoExit -NoProfile -ExecutionPolicy Bypass -File "{1}" -WorkingDir "{2}"' -f $shellRep, $pickerPath, $entry.variable
                }
                Set-Item -LiteralPath (Join-Path $path 'command') -Value $newCmd
                $command = $newCmd
                $launcherExe = if ($wtRep) { $wtRep } else { $shellRep }
                $brokenExe = $false
                Write-Host ("[REPAIR] 已自动修复右键项启动路径：{0} -> {1}" -f $path, $launcherExe) -ForegroundColor Cyan
            }
            if ($marker -ne $PackageId -or $command -notlike "*$pickerPath*") {
                Fail "右键项内容不匹配：$path"
            } elseif (-not $launcherExe -or -not (Test-Path -LiteralPath $launcherExe -PathType Leaf)) {
                Fail "右键项启动程序不存在：$launcherExe（$path）"
            } elseif ($launcherExe -like '*\Program Files\WindowsApps\*') {
                Fail "右键项指向带版本号的 WindowsApps 路径，Windows Terminal 升级后会失效：$launcherExe"
            } else {
                Pass "右键项：$path"
            }
        }
    }
}

Write-Host ''
if ($script:Warnings.Count -gt 0) {
    Write-Host "提示：$($script:Warnings.Count) 项（不影响通过，按需处理）。" -ForegroundColor Yellow
}
if ($script:Failures.Count -gt 0) {
    Write-Host "检查失败：$($script:Failures.Count) 项。" -ForegroundColor Red
    if (-not $Repair) {
        Write-Host '提示：可运行 .\检查安装.ps1 -Repair 或重新双击 安装.cmd 自动排查并修复。' -ForegroundColor Yellow
    }
    exit 1
}
Write-Host '检查完成：全部通过。' -ForegroundColor Green
exit 0
