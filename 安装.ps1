[CmdletBinding()]
param(
    [string]$UserHome = $env:USERPROFILE,
    [string]$RulesDir = '',
    [string]$LauncherDir = '',
    [string]$ClaudeExe = '',
    [string]$CodexExe = '',
    [string]$AntigravityExe = '',
    [string]$DshExe = '',
    [string]$DshPurgeTarball = '',
    [string]$TestRoot = '',
    [ValidateSet('Auto', 'Native', 'Classic', 'LegacyOnly')]
    [string]$Win11MenuMode = 'Auto',
    [switch]$SkipTerminalInstall,
    [switch]$SkipRegistry,
    [switch]$SkipDshPurge,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$PackageId = 'ai-global-rules-context-launcher-v1'
$ManagedBegin = '<!-- AI-GLOBAL-RULES:BEGIN -->'
$ManagedEnd = '<!-- AI-GLOBAL-RULES:END -->'
$RegistryKeyName = 'AITerminalHere'
$Win11PackageName = 'AITerminalContextMenu'
$Win11ClassicMenuClsidPath = 'HKCU:\Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}'
$MenuText = '在此打开 AI 终端'

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host "    $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text) { Write-Host "    $Text" -ForegroundColor Yellow }
function Write-Utf8NoBom([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}
function Write-Utf8Bom([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($true)))
}
function Write-Utf16LeBom([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UnicodeEncoding($false, $true)))
}
function Test-IsWindows11 {
    $v = [Environment]::OSVersion.Version
    return ($v.Major -gt 10) -or ($v.Major -eq 10 -and $v.Build -ge 22000)
}
function Test-IsInteractiveConsole {
    try {
        return ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected)
    } catch {
        return $false
    }
}
function Invoke-ShellRefresh {
    try {
        if (-not ('AIShellNotify' -as [type])) {
            Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class AIShellNotify { [DllImport("shell32.dll")] public static extern void SHChangeNotify(int wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2); }' -ErrorAction Stop | Out-Null
        }
        [AIShellNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
    } catch { }
}
function Restart-ExplorerShell {
    try {
        Stop-Process -Name explorer -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 700
        if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue)) {
            Start-Process -FilePath 'explorer.exe' | Out-Null
        }
    } catch { }
}
function Resolve-WindowsTerminal {
    # 始终优先使用无版本号的应用执行别名，避免微软商店自动更新 Windows Terminal 后路径失效。
    foreach ($alias in @(
        '%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe',
        '%LOCALAPPDATA%\Microsoft\WindowsApps\Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe'
    )) {
        $expanded = [Environment]::ExpandEnvironmentVariables($alias)
        if (Test-Path -LiteralPath $expanded -PathType Leaf) { return (Get-FullPath $expanded) }
    }
    $resolved = Resolve-Executable '' @('wt.exe') @()
    if ($resolved -and $resolved -like '*\Program Files\WindowsApps\*') { return '' }
    return $resolved
}
function Test-LocalProxyReachable([int]$Port = 7899) {
    try {
        $tcp = New-Object Net.Sockets.TcpClient
        $iar = $tcp.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(400, $false)
        if ($ok) { $tcp.EndConnect($iar) }
        $tcp.Close()
        return [bool]$ok
    } catch {
        return $false
    }
}
function Install-WindowsTerminalFromGitHub {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    } catch { }
    $headers = @{ 'User-Agent' = 'ai-manage-installer/0.0.9' }
    $apiUrl = 'https://api.github.com/repos/microsoft/terminal/releases/latest'
    $proxyUrl = ''
    if ($env:HTTPS_PROXY) { $proxyUrl = $env:HTTPS_PROXY }
    elseif ($env:HTTP_PROXY) { $proxyUrl = $env:HTTP_PROXY }

    $release = $null
    $tryProxies = @($proxyUrl)
    if (-not $proxyUrl -and (Test-LocalProxyReachable 7899)) { $tryProxies += 'http://127.0.0.1:7899' }
    elseif ($proxyUrl) { $tryProxies += '' }

    $usedProxy = ''
    foreach ($p in $tryProxies) {
        try {
            $irmParams = @{ Uri = $apiUrl; Headers = $headers; TimeoutSec = 20; ErrorAction = 'Stop' }
            if ($p) { $irmParams['Proxy'] = $p }
            $release = Invoke-RestMethod @irmParams
            $usedProxy = $p
            if ($release) { break }
        } catch { }
    }
    if (-not $release -or -not $release.PSObject.Properties['assets']) { return $false }

    $bundles = @($release.assets | Where-Object { $_.name -match '\.msixbundle$' -and $_.name -notmatch 'PreinstallKit' })
    if ($bundles.Count -eq 0) { return $false }
    $isW11 = Test-IsWindows11
    $picked = if ($isW11) {
        ($bundles | Where-Object { $_.name -match 'Win11' } | Select-Object -First 1)
    } else {
        ($bundles | Where-Object { $_.name -match 'Win10' } | Select-Object -First 1)
    }
    if (-not $picked) { $picked = $bundles | Select-Object -First 1 }
    if (-not $picked -or -not $picked.browser_download_url) { return $false }

    $tempBundle = Join-Path ([IO.Path]::GetTempPath()) $picked.name
    try {
        Write-Warn2 ("正在从 GitHub 官方发行版下载 Windows Terminal（{0}）……" -f $picked.name)
        $dlParams = @{ Uri = [string]$picked.browser_download_url; OutFile = $tempBundle; Headers = $headers; TimeoutSec = 180; ErrorAction = 'Stop' }
        if ($usedProxy) { $dlParams['Proxy'] = $usedProxy }
        Invoke-WebRequest @dlParams
        if (-not (Test-Path -LiteralPath $tempBundle -PathType Leaf)) { return $false }
        Write-Warn2 '正在安装下载的 Windows Terminal 安装包……'
        Add-AppxPackage -Path $tempBundle -ErrorAction Stop
        return $true
    } catch {
        Write-Warn2 ("GitHub 官方包下载/安装失败：{0}" -f $_.Exception.Message)
        return $false
    } finally {
        if (Test-Path -LiteralPath $tempBundle -PathType Leaf) {
            Remove-Item -LiteralPath $tempBundle -Force -ErrorAction SilentlyContinue
        }
    }
}
function Ensure-WindowsTerminal([string]$PackageRoot, [bool]$SkipDownload) {
    Write-Step '自动排查 Windows Terminal（兼容自动版本更新）'
    $pkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
    $wt = Resolve-WindowsTerminal
    if ($wt) {
        $verText = if ($pkg.Count -gt 0) { "v$($pkg[0].Version)" } else { '独立版' }
        Write-Ok ("已检测到 Windows Terminal（{0}），稳定入口：{1}" -f $verText, $wt)
        return $wt
    }

    if ($pkg.Count -eq 0 -and -not $SkipDownload) {
        Write-Warn2 '未检测到 Windows Terminal，开始自动下载安装……'
        $winget = Resolve-Executable '' @('winget.exe') @('%LOCALAPPDATA%\Microsoft\WindowsApps\winget.exe')
        if ($winget) {
            Write-Warn2 '尝试通过 winget 安装官方 Microsoft.WindowsTerminal（后续自动兼容版本更新）……'
            try {
                & $winget install --id Microsoft.WindowsTerminal -e --accept-package-agreements --accept-source-agreements
            } catch {
                Write-Warn2 ("winget 安装异常：{0}" -f $_.Exception.Message)
            }
            $pkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
            $wt = Resolve-WindowsTerminal
        }

        if (-not $wt -and $pkg.Count -eq 0) {
            if (Install-WindowsTerminalFromGitHub) {
                $pkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
                $wt = Resolve-WindowsTerminal
            }
        }

        if (-not $wt -and $pkg.Count -eq 0) {
            $terminalInstaller = Join-Path $PackageRoot 'Windows Terminal Installer.exe'
            if (Test-Path -LiteralPath $terminalInstaller -PathType Leaf) {
                Write-Warn2 '在线自动安装未完成，已回退打开包内自带的 Windows Terminal Installer.exe。'
                Start-Process -FilePath $terminalInstaller | Out-Null
                if (Test-IsInteractiveConsole) {
                    Write-Warn2 '请在打开的窗口中完成安装；安装完成后回到此窗口按回车继续。'
                    [void](Read-Host '完成安装后按回车继续')
                }
                $pkg = @(Get-AppxPackage -Name 'Microsoft.WindowsTerminal' -ErrorAction SilentlyContinue)
                $wt = Resolve-WindowsTerminal
            }
        }
    }

    if ($wt) {
        $verText = if ($pkg.Count -gt 0) { "v$($pkg[0].Version)" } else { '独立版' }
        Write-Ok ("Windows Terminal 已就绪（{0}），稳定入口：{1}" -f $verText, $wt)
        return $wt
    }

    if ($pkg.Count -gt 0) {
        Write-Warn2 ("已检测到 Windows Terminal（v{0}），但未找到无版本号 wt.exe 别名。请在「设置 -> 应用 -> 高级应用设置 -> 应用执行别名」启用「终端 / wt.exe」。" -f $pkg[0].Version)
        Write-Warn2 '为避免 Windows Terminal 升级后右键失效，安装器不会写死 Program Files\WindowsApps 带版本号路径；当前将回退使用 Windows PowerShell。'
    } else {
        Write-Warn2 '未能自动安装 Windows Terminal，当前将回退使用 Windows PowerShell；后续安装好 Windows Terminal 后可运行 检查安装.ps1 -Repair 自动切换。'
    }
    return ''
}
function Get-TextEncoding([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return (New-Object Text.UTF8Encoding($false)) }
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        return (New-Object Text.UTF8Encoding($true))
    }
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
        return (New-Object Text.UnicodeEncoding($false, $true))
    }
    if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) {
        return (New-Object Text.UnicodeEncoding($true, $true))
    }
    return (New-Object Text.UTF8Encoding($false))
}
function Get-FullPath([string]$Path) {
    return [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($Path)).TrimEnd('\')
}
function ConvertTo-ForwardPath([string]$Path) { return $Path.Replace('\', '/') }
function Assert-ChildPath([string]$Child, [string]$Parent, [string]$Name) {
    $childFull = (Get-FullPath $Child) + '\'
    $parentFull = (Get-FullPath $Parent) + '\'
    if (-not $childFull.StartsWith($parentFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "$Name 必须位于用户目录内：$Child"
    }
}
function Get-RelativePath([string]$Root, [string]$FullName) {
    $rootFull = (Get-FullPath $Root) + '\'
    $fileFull = Get-FullPath $FullName
    if (-not $fileFull.StartsWith($rootFull, [StringComparison]::OrdinalIgnoreCase)) {
        throw "文件不在根目录内：$FullName"
    }
    return $fileFull.Substring($rootFull.Length).Replace('\', '/')
}
function Resolve-Executable([string]$Explicit, [string[]]$Names, [string[]]$Fallbacks) {
    if ($Explicit) {
        $expanded = [Environment]::ExpandEnvironmentVariables($Explicit)
        if (-not (Test-Path -LiteralPath $expanded -PathType Leaf)) {
            throw "指定的可执行文件不存在：$expanded"
        }
        return (Get-FullPath $expanded)
    }
    foreach ($name in $Names) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) {
            $candidate = if ($cmd.Path) { $cmd.Path } else { $cmd.Source }
            if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
                return (Get-FullPath $candidate)
            }
        }
    }
    foreach ($fallback in $Fallbacks) {
        $expanded = [Environment]::ExpandEnvironmentVariables($fallback)
        if (Test-Path -LiteralPath $expanded -PathType Leaf) { return (Get-FullPath $expanded) }
    }
    return ''
}
function Test-PackageManifest([string]$Root) {
    $manifestPath = Join-Path $Root 'manifest.sha256'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw '缺少 manifest.sha256，请完整解压后再安装。'
    }
    $count = 0
    foreach ($line in [IO.File]::ReadAllLines($manifestPath, [Text.Encoding]::UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line -notmatch '^([0-9a-f]{64})  (.+)$') { throw "清单格式错误：$line" }
        $expected = $Matches[1]
        $relative = $Matches[2]
        if ([IO.Path]::IsPathRooted($relative) -or $relative -split '/' -contains '..') {
            throw "清单含不安全路径：$relative"
        }
        $path = Join-Path $Root ($relative.Replace('/', '\'))
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "清单文件缺失：$relative" }
        $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected) { throw "清单校验失败：$relative" }
        $count++
    }
    if ($count -lt 5) { throw '清单条目异常过少。' }
    return $count
}
function ConvertTo-NativeRegistryPath([string]$Path) {
    if (-not $Path.StartsWith('HKCU:\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "只允许备份 HKCU：$Path"
    }
    return 'HKEY_CURRENT_USER\' + $Path.Substring(6)
}
function Get-RegistrySnapshot([string]$Path, [string]$ExportFile) {
    if (-not (Test-Path -LiteralPath $Path)) {
        return [pscustomobject]@{ path = $Path; exists = $false; exportFile = '' }
    }
    New-Item -ItemType Directory -Path (Split-Path -Parent $ExportFile) -Force | Out-Null
    & reg.exe export (ConvertTo-NativeRegistryPath $Path) $ExportFile /y | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ExportFile -PathType Leaf)) {
        throw "注册表完整导出失败：$Path"
    }
    return [pscustomobject]@{ path = $Path; exists = $true; exportFile = $ExportFile }
}
function Backup-IfExists([string]$Path, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $parent = Split-Path -Parent $Destination
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    if (Test-Path -LiteralPath $Path -PathType Container) {
        Copy-Item -LiteralPath $Path -Destination $Destination -Recurse -Force
    } else {
        Copy-Item -LiteralPath $Path -Destination $Destination -Force
    }
    return $true
}
function Assert-ManagedBlockHealthy([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $text = [IO.File]::ReadAllText($Path, (Get-TextEncoding $Path))
    $beginCount = [regex]::Matches($text, [regex]::Escape($ManagedBegin)).Count
    $endCount = [regex]::Matches($text, [regex]::Escape($ManagedEnd)).Count
    if ($beginCount -ne $endCount -or $beginCount -gt 1) {
        throw "受管块损坏或重复，尚未写入任何安装文件：$Path"
    }
}
function Update-ManagedBlock([string]$Path, [string]$Block, [string]$BackupDir) {
    $text = ''
    $encoding = New-Object Text.UTF8Encoding($false)
    $fileExisted = Test-Path -LiteralPath $Path -PathType Leaf
    if ($fileExisted) {
        $encoding = Get-TextEncoding $Path
        $text = [IO.File]::ReadAllText($Path, $encoding)
        [void](Backup-IfExists $Path (Join-Path $BackupDir ([IO.Path]::GetFileName($Path))))
    } else {
        New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force | Out-Null
    }
    $beginCount = [regex]::Matches($text, [regex]::Escape($ManagedBegin)).Count
    $endCount = [regex]::Matches($text, [regex]::Escape($ManagedEnd)).Count
    if ($beginCount -ne $endCount -or $beginCount -gt 1) {
        throw "受管块损坏或重复，拒绝覆盖：$Path"
    }
    if ($beginCount -eq 1) {
        $pattern = '(?s)' + [regex]::Escape($ManagedBegin) + '.*?' + [regex]::Escape($ManagedEnd)
        $newText = [regex]::Replace($text, $pattern, [Text.RegularExpressions.MatchEvaluator]{ param($m) $Block }, 1)
        $metadata = [pscustomobject]@{ appended=$false; fileExisted=[bool]$fileExisted; separator=''; suffix='' }
    } else {
        $separator = if ($text.Length -eq 0 -or $text.EndsWith("`n")) { '' } else { "`r`n" }
        $suffix = "`r`n"
        $newText = $text + $separator + $Block + $suffix
        $metadata = [pscustomobject]@{ appended=$true; fileExisted=[bool]$fileExisted; separator=$separator; suffix=$suffix }
    }
    [IO.File]::WriteAllText($Path, $newText, $encoding)
    return $metadata
}
function New-InstalledManifest([string]$Root) {
    $manifestPath = Join-Path $Root '.installed-manifest.sha256'
    $lines = @()
    foreach ($file in Get-ChildItem -LiteralPath $Root -Recurse -File | Sort-Object FullName) {
        if ($file.FullName -eq $manifestPath -or $file.Name -eq '.portable-package-owner.json') { continue }
        $relative = Get-RelativePath $Root $file.FullName
        $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $lines += "$hash  $relative"
    }
    Write-Utf8NoBom $manifestPath (($lines -join "`n") + "`n")
    return $lines.Count
}

if ($TestRoot) {
    $testFull = Get-FullPath $TestRoot
    $UserHome = Join-Path $testFull 'User'
    $SkipRegistry = $true
}
$UserHome = Get-FullPath $UserHome
New-Item -ItemType Directory -Path $UserHome -Force | Out-Null
if (-not $RulesDir) { $RulesDir = Join-Path $UserHome '.ai-global-rules' }
if (-not $LauncherDir) { $LauncherDir = Join-Path $UserHome '.local\bin' }
$RulesDir = Get-FullPath $RulesDir
$LauncherDir = Get-FullPath $LauncherDir
Assert-ChildPath $RulesDir $UserHome 'RulesDir'
Assert-ChildPath $LauncherDir $UserHome 'LauncherDir'

$payloadRules = Join-Path $PSScriptRoot 'payload\global-rules'
$payloadLauncher = Join-Path $PSScriptRoot 'payload\launcher\ai-picker.ps1'
$configTemplate = Join-Path $PSScriptRoot 'payload\launcher\ai-tools.template.json'
$payloadAgyPlugins = Join-Path $PSScriptRoot 'payload\agy-plugins'
$payloadWin11Menu = Join-Path $PSScriptRoot 'payload\win11-menu'
foreach ($required in @($payloadRules, $payloadLauncher, $configTemplate, $payloadAgyPlugins, $payloadWin11Menu)) {
    if (-not (Test-Path -LiteralPath $required)) { throw "安装包缺少：$required" }
}

Write-Step '验证安装包完整性'
$verifiedFiles = Test-PackageManifest $PSScriptRoot
Write-Ok "SHA-256 清单通过（$verifiedFiles 个文件）"

$detectedWt = ''
if (-not $TestRoot) {
    $detectedWt = Ensure-WindowsTerminal $PSScriptRoot ([bool]$SkipTerminalInstall)
}

$claudePath = Resolve-Executable $ClaudeExe @('claude.exe','claude.cmd','claude') @('%APPDATA%\npm\claude.cmd','%APPDATA%\npm\claude.exe')
$codexPath = Resolve-Executable $CodexExe @('codex.exe','codex.cmd','codex') @('%APPDATA%\npm\codex.cmd','%APPDATA%\npm\codex.exe')
$antigravityPath = Resolve-Executable $AntigravityExe @('agy.exe','agy.cmd','agy','antigravity.cmd','antigravity.exe') @('%LOCALAPPDATA%\agy\bin\agy.exe','%APPDATA%\npm\agy.cmd')
$dshPath = Resolve-Executable $DshExe @('dsh-tui.cmd','dsh-tui.exe','dsh-tui') @('%APPDATA%\npm\dsh-tui.cmd','%LOCALAPPDATA%\Programs\dsh-tui\dsh-tui.exe')

$statePath = Join-Path $UserHome '.ai-global-rules-install.json'
$priorState = $null
if (Test-Path -LiteralPath $statePath -PathType Leaf) {
    try { $priorState = [IO.File]::ReadAllText($statePath, [Text.Encoding]::UTF8) | ConvertFrom-Json } catch { throw "已有安装状态损坏：$statePath" }
    if ($priorState.packageId -ne $PackageId -and -not $Force) { throw '检测到其他安装器的状态文件；如确认覆盖请加 -Force。' }
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupRoot = Join-Path $UserHome '.ai-global-rules-backup'
$operationBackup = Join-Path $backupRoot ($stamp + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $operationBackup -Force | Out-Null

$pickerPath = Join-Path $LauncherDir 'ai-picker.ps1'
$configPath = Join-Path $LauncherDir 'ai-tools.json'
$win11MenuDir = Join-Path $LauncherDir 'win11-menu'
$claudeEntry = Join-Path $UserHome '.claude\CLAUDE.md'
$codexEntry = Join-Path $UserHome '.codex\AGENTS.md'
$agyPluginsDir = Join-Path $UserHome '.gemini\config\plugins'
$agyPluginDirs = @(Get-ChildItem -LiteralPath $payloadAgyPlugins -Directory | Sort-Object Name)
$agyPluginNames = @($agyPluginDirs | ForEach-Object { $_.Name })
$ownerMarker = Join-Path $RulesDir '.portable-package-owner.json'
Assert-ManagedBlockHealthy $claudeEntry
Assert-ManagedBlockHealthy $codexEntry

if ($priorState -and $priorState.packageId -eq $PackageId) {
    $original = $priorState.original
    if (-not $SkipRegistry) {
        $existingSnapPaths = @($original.registrySnapshots | ForEach-Object { [string]$_.path })
        if ($existingSnapPaths -notcontains $Win11ClassicMenuClsidPath) {
            $regBackupDir = Join-Path ([string]$original.backupDir) 'registry'
            $classicSnap = Get-RegistrySnapshot $Win11ClassicMenuClsidPath (Join-Path $regBackupDir 'win11-classic-menu.reg')
            $original.registrySnapshots = @($original.registrySnapshots) + @($classicSnap)
        }
    }
    if (-not $original.PSObject.Properties['win11MenuExisted']) {
        $win11Ex = Backup-IfExists $win11MenuDir (Join-Path ([string]$original.backupDir) 'win11-menu')
        $original | Add-Member -NotePropertyName 'win11MenuExisted' -NotePropertyValue ([bool]$win11Ex) -Force
    }
} else {
    $originalDir = Join-Path $operationBackup 'original'
    New-Item -ItemType Directory -Path $originalDir -Force | Out-Null
    $rulesExisted = Test-Path -LiteralPath $RulesDir -PathType Container
    if ($rulesExisted) {
        $existingMarker = Join-Path $RulesDir '.portable-package-owner.json'
        if (-not (Test-Path -LiteralPath $existingMarker -PathType Leaf) -and -not $Force) {
            throw "规则目录已存在且不是本安装器所有：$RulesDir。确认覆盖请加 -Force。"
        }
        [void](Backup-IfExists $RulesDir (Join-Path $originalDir 'global-rules'))
    }
    $pickerExisted = Backup-IfExists $pickerPath (Join-Path $originalDir 'ai-picker.ps1')
    $configExisted = Backup-IfExists $configPath (Join-Path $originalDir 'ai-tools.json')
    $win11MenuExisted = Backup-IfExists $win11MenuDir (Join-Path $originalDir 'win11-menu')
    $stateExisted = Backup-IfExists $statePath (Join-Path $originalDir 'install-state.json')
    $agyPluginsExisted = @()
    foreach ($pluginName in $agyPluginNames) {
        $existingPlugin = Join-Path $agyPluginsDir $pluginName
        if (Backup-IfExists $existingPlugin (Join-Path $originalDir (Join-Path 'agy-plugins' $pluginName))) {
            $agyPluginsExisted += $pluginName
        }
    }
    $registrySnapshots = @()
    if (-not $SkipRegistry) {
        $registryBackupDir = Join-Path $originalDir 'registry'
        $registrySnapshots = @(
            (Get-RegistrySnapshot "HKCU:\Software\Classes\Directory\shell\$RegistryKeyName" (Join-Path $registryBackupDir 'directory-shell.reg'))
            (Get-RegistrySnapshot "HKCU:\Software\Classes\Directory\Background\shell\$RegistryKeyName" (Join-Path $registryBackupDir 'directory-background.reg'))
            (Get-RegistrySnapshot $Win11ClassicMenuClsidPath (Join-Path $registryBackupDir 'win11-classic-menu.reg'))
        )
    }
    $original = [pscustomobject]@{
        backupDir = $originalDir
        rulesExisted = [bool]$rulesExisted
        pickerExisted = [bool]$pickerExisted
        configExisted = [bool]$configExisted
        win11MenuExisted = [bool]$win11MenuExisted
        stateExisted = [bool]$stateExisted
        agyPluginsExisted = @($agyPluginsExisted)
        registrySnapshots = @($registrySnapshots)
    }
}

Write-Step '安装全局规则'
$stageRules = Join-Path $UserHome ('.ai-global-rules.installing-' + [guid]::NewGuid().ToString('N'))
Copy-Item -LiteralPath $payloadRules -Destination $stageRules -Recurse -Force
$tokenMap = [ordered]@{
    '{{GLOBAL_RULES_ROOT}}' = ConvertTo-ForwardPath $RulesDir
    '{{CLAUDE_ENTRY_PATH}}' = ConvertTo-ForwardPath $claudeEntry
    '{{LAUNCHER_PATH}}' = ConvertTo-ForwardPath $pickerPath
    '{{BACKUP_ROOT}}' = ConvertTo-ForwardPath $backupRoot
}
$textExtensions = @('.md','.py','.ps1','.tsv','.txt','.json','.yaml','.yml')
foreach ($file in Get-ChildItem -LiteralPath $stageRules -Recurse -File) {
    if ($textExtensions -notcontains $file.Extension.ToLowerInvariant()) { continue }
    $text = [IO.File]::ReadAllText($file.FullName, [Text.Encoding]::UTF8)
    foreach ($token in $tokenMap.Keys) { $text = $text.Replace($token, [string]$tokenMap[$token]) }
    if ($file.Extension -ieq '.ps1') { Write-Utf8Bom $file.FullName $text }
    else { Write-Utf8NoBom $file.FullName $text }
}
$owner = [pscustomobject]@{ packageId=$PackageId; installedAt=[datetimeoffset]::Now.ToString('o'); sourcePackage=$PSScriptRoot }
Write-Utf8NoBom (Join-Path $stageRules '.portable-package-owner.json') ($owner | ConvertTo-Json -Depth 4)
[void](New-InstalledManifest $stageRules)
if (Test-Path -LiteralPath $RulesDir) {
    Move-Item -LiteralPath $RulesDir -Destination (Join-Path $operationBackup 'replaced-global-rules')
}
Move-Item -LiteralPath $stageRules -Destination $RulesDir
Write-Ok $RulesDir

Write-Step ("安装 Antigravity 全局技能插件（{0}）" -f ($agyPluginNames -join ' / '))
New-Item -ItemType Directory -Path $agyPluginsDir -Force | Out-Null
foreach ($pluginDir in $agyPluginDirs) {
    $pluginDst = Join-Path $agyPluginsDir $pluginDir.Name
    Assert-ChildPath $pluginDst $agyPluginsDir ("AGY 插件 $($pluginDir.Name)")
    if (Test-Path -LiteralPath $pluginDst) {
        $pluginBackup = Join-Path (Join-Path $operationBackup 'replaced-agy-plugins') $pluginDir.Name
        New-Item -ItemType Directory -Path (Split-Path -Parent $pluginBackup) -Force | Out-Null
        Move-Item -LiteralPath $pluginDst -Destination $pluginBackup
    }
    Copy-Item -LiteralPath $pluginDir.FullName -Destination $pluginDst -Recurse -Force
    Write-Ok $pluginDst
}

Write-Step '安装并启用 dsh-purge 插件（DeepSeek (DSH) 默认增强）'
$purgeHelper = Join-Path $RulesDir 'tools\install-dsh-purge.ps1'
$purgeState = [pscustomobject]@{ status = 'skipped'; version = ''; profile = 'dsh-tui'; detail = '' }
if ($TestRoot -or $SkipDshPurge) {
    $purgeState.detail = if ($TestRoot) { '隔离测试' } else { '-SkipDshPurge' }
    Write-Warn2 ("跳过 dsh-purge：{0}" -f $purgeState.detail)
} elseif (-not (Test-Path -LiteralPath $purgeHelper -PathType Leaf)) {
    $purgeState.detail = '缺少 tools\install-dsh-purge.ps1'
    Write-Warn2 ("跳过 dsh-purge：{0}" -f $purgeState.detail)
} else {
    try {
        $purgeParams = @{}
        if ($DshPurgeTarball) { $purgeParams['TarballPath'] = $DshPurgeTarball }
        $purge = & $purgeHelper @purgeParams
        if ($purge) {
            $purgeState = [pscustomobject]@{
                status = [string]$purge.status
                version = [string]$purge.version
                profile = [string]$purge.profile
                detail = [string]$purge.detail
            }
        }
        if ($purgeState.status -eq 'pending-profile') {
            Write-Warn2 'DeepSeek (DSH) 还没启动过；首次启动后会自动补齐 dsh-purge。'
        } elseif ($purgeState.status -eq 'applied') {
            Write-Ok 'dsh-purge 已安装并应用；重启 DeepSeek (DSH) 后生效。'
        } elseif ($purgeState.status -eq 'installed') {
            Write-Warn2 'dsh-purge 已安装，补丁未应用；可在插件面板点「应用」后重启。'
        } else {
            Write-Warn2 ("dsh-purge 状态：{0} {1}" -f $purgeState.status, $purgeState.detail)
        }
    } catch {
        $purgeState = [pscustomobject]@{ status = 'failed'; version = ''; profile = 'dsh-tui'; detail = $_.Exception.Message }
        Write-Warn2 ("dsh-purge 安装失败：{0}" -f $purgeState.detail)
    }
}

Write-Step '安装右键启动器'
New-Item -ItemType Directory -Path $LauncherDir -Force | Out-Null
[void](Backup-IfExists $pickerPath (Join-Path $operationBackup 'current-ai-picker.ps1'))
[void](Backup-IfExists $configPath (Join-Path $operationBackup 'current-ai-tools.json'))
Copy-Item -LiteralPath $payloadLauncher -Destination $pickerPath -Force

$template = [IO.File]::ReadAllText($configTemplate, [Text.Encoding]::UTF8)
$template = $template.Replace('{{CLAUDE_EXE}}', (ConvertTo-ForwardPath $claudePath).Replace('\','\\'))
$template = $template.Replace('{{CODEX_EXE}}', (ConvertTo-ForwardPath $codexPath).Replace('\','\\'))
$template = $template.Replace('{{ANTIGRAVITY_EXE}}', (ConvertTo-ForwardPath $antigravityPath).Replace('\','\\'))
$template = $template.Replace('{{DSH_EXE}}', (ConvertTo-ForwardPath $dshPath).Replace('\','\\'))
$toolConfig = $template | ConvertFrom-Json
foreach ($item in @($toolConfig.tools)) {
    if ($item.id -eq 'claude') { $item.exe = $claudePath }
    if ($item.id -eq 'codex') { $item.exe = $codexPath }
    if ($item.id -eq 'antigravity') { $item.exe = $antigravityPath }
    if ($item.id -eq 'dsh') { $item.exe = $dshPath }
}
Write-Utf8NoBom $configPath ($toolConfig | ConvertTo-Json -Depth 16)
Write-Ok '已配置 Claude、Codex、Grok、Antigravity 和 DeepSeek (DSH)；启动时检测是否安装。'

Write-Step '接入 Claude Code 与 Codex 全局入口'
$rulesForward = ConvertTo-ForwardPath (Join-Path $RulesDir 'CLAUDE.md')
$memoryForward = ConvertTo-ForwardPath (Join-Path $RulesDir 'memory\README.md')
$claudeBlock = $ManagedBegin + "`r`n@" + $rulesForward + "`r`n" + $ManagedEnd
$codexBlock = @"
$ManagedBegin
# 通用记忆宫殿

每次开始实质任务前，先完整读取 $rulesForward，再读取 $memoryForward 并按问题路由加载相关模块；之后再读取项目级规则和用户当轮指令。默认使用简体中文与 UTF-8。平台系统/开发者指令优先于本地规则。
$ManagedEnd
"@.Trim()
$currentClaudeEntryInstall = Update-ManagedBlock $claudeEntry $claudeBlock (Join-Path $operationBackup 'entries')
$currentCodexEntryInstall = Update-ManagedBlock $codexEntry $codexBlock (Join-Path $operationBackup 'entries')
$entryInstall = if ($priorState -and $priorState.packageId -eq $PackageId -and $priorState.PSObject.Properties['entryInstall']) {
    $priorState.entryInstall
} else {
    [pscustomobject]@{ claude=$currentClaudeEntryInstall; codex=$currentCodexEntryInstall }
}
Write-Ok $claudeEntry
Write-Ok $codexEntry

$shell = Resolve-Executable '' @('pwsh.exe','powershell.exe') @('%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe')
$win11MenuIcon = Join-Path $win11MenuDir 'ai-terminal.ico'
# 部署 Win11 一级右键菜单运行时文件与图标（始终落盘，隔离测试也不注册到系统）
if (-not $SkipRegistry) {
    try {
        Get-AppxPackage -Name $Win11PackageName -ErrorAction SilentlyContinue | Remove-AppxPackage -ErrorAction SilentlyContinue
    } catch { }
}
if (Test-Path -LiteralPath $win11MenuDir) {
    [void](Backup-IfExists $win11MenuDir (Join-Path $operationBackup 'current-win11-menu'))
    Remove-Item -LiteralPath $win11MenuDir -Recurse -Force
}
New-Item -ItemType Directory -Path $win11MenuDir -Force | Out-Null
foreach ($menuFile in @('AppxManifest.xml', 'AITerminalShellExt.dll', 'AITerminalMenuHost.exe', 'ai-terminal.ico')) {
    Copy-Item -LiteralPath (Join-Path $payloadWin11Menu $menuFile) -Destination (Join-Path $win11MenuDir $menuFile) -Force
}
Copy-Item -LiteralPath (Join-Path $payloadWin11Menu 'Assets') -Destination (Join-Path $win11MenuDir 'Assets') -Recurse -Force
$iniContent = "[Launcher]`r`nMenuTitle=$MenuText`r`nPickerPath=$pickerPath`r`nShellPath=$shell`r`n"
Write-Utf16LeBom (Join-Path $win11MenuDir 'launcher-config.ini') $iniContent

$registryMode = '跳过（隔离测试）'
$win11MenuActualMode = 'Skipped'
if (-not $SkipRegistry) {
    Write-Step '写入右键菜单（仅 HKCU，无需管理员权限）'
    $wt = if ($detectedWt) { $detectedWt } else { Resolve-WindowsTerminal }
    $terminalLabel = if ($wt) { 'Windows Terminal' } else { 'Windows PowerShell' }
    $classicTargets = @(
        [pscustomobject]@{ path="HKCU:\Software\Classes\Directory\shell\$RegistryKeyName"; variable='%1' },
        [pscustomobject]@{ path="HKCU:\Software\Classes\Directory\Background\shell\$RegistryKeyName"; variable='%V' }
    )
    $writeClassicEntries = {
        foreach ($target in $classicTargets) {
            $command = if ($wt) {
                '"{0}" -d "{1}" "{2}" -NoExit -NoProfile -ExecutionPolicy Bypass -File "{3}" -WorkingDir "{1}"' -f $wt, $target.variable, $shell, $pickerPath
            } else {
                '"{0}" -NoExit -NoProfile -ExecutionPolicy Bypass -File "{1}" -WorkingDir "{2}"' -f $shell, $pickerPath, $target.variable
            }
            New-Item -Path $target.path -Force | Out-Null
            New-ItemProperty -Path $target.path -Name 'MUIVerb' -Value $MenuText -PropertyType String -Force | Out-Null
            New-ItemProperty -Path $target.path -Name 'AIContextLauncherManaged' -Value $PackageId -PropertyType String -Force | Out-Null
            if (Test-Path -LiteralPath $win11MenuIcon -PathType Leaf) {
                New-ItemProperty -Path $target.path -Name 'Icon' -Value "$win11MenuIcon,0" -PropertyType String -Force | Out-Null
            }
            New-Item -Path (Join-Path $target.path 'command') -Force | Out-Null
            Set-Item -LiteralPath (Join-Path $target.path 'command') -Value $command
        }
    }
    $removeOwnedClassicEntries = {
        foreach ($target in $classicTargets) {
            if (Test-Path -LiteralPath $target.path) {
                $prop = Get-ItemProperty -LiteralPath $target.path -Name 'AIContextLauncherManaged' -ErrorAction SilentlyContinue
                $owner = if ($prop -and $prop.PSObject.Properties['AIContextLauncherManaged']) { [string]$prop.AIContextLauncherManaged } else { '' }
                if ($owner -eq $PackageId) {
                    Remove-Item -LiteralPath $target.path -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
    $removeOwnedClassicMenuOverride = {
        if (Test-Path -LiteralPath $Win11ClassicMenuClsidPath) {
            $prop = Get-ItemProperty -LiteralPath $Win11ClassicMenuClsidPath -Name 'AIContextLauncherManaged' -ErrorAction SilentlyContinue
            $owner = if ($prop -and $prop.PSObject.Properties['AIContextLauncherManaged']) { [string]$prop.AIContextLauncherManaged } else { '' }
            if ($owner -eq $PackageId) {
                Remove-Item -LiteralPath $Win11ClassicMenuClsidPath -Recurse -Force -ErrorAction SilentlyContinue
                Restart-ExplorerShell
            }
        }
    }
    $enableClassicMenuOverride = {
        New-Item -Path $Win11ClassicMenuClsidPath -Force | Out-Null
        New-ItemProperty -Path $Win11ClassicMenuClsidPath -Name 'AIContextLauncherManaged' -Value $PackageId -PropertyType String -Force | Out-Null
        $inproc = Join-Path $Win11ClassicMenuClsidPath 'InprocServer32'
        New-Item -Path $inproc -Force | Out-Null
        Set-Item -LiteralPath $inproc -Value ''
        Restart-ExplorerShell
    }

    $isW11 = Test-IsWindows11
    $isX64 = [Environment]::Is64BitOperatingSystem -and ($env:PROCESSOR_ARCHITECTURE -eq 'AMD64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'AMD64')

    if ($isW11 -and $Win11MenuMode -in @('Auto', 'Native')) {
        $nativeRegistered = $false
        $nativeErr = ''
        if ($isX64) {
            try {
                Add-AppxPackage -Register (Join-Path $win11MenuDir 'AppxManifest.xml') -ExternalLocation $win11MenuDir -ErrorAction Stop
                $regPkg = Get-AppxPackage -Name $Win11PackageName -ErrorAction SilentlyContinue
                if ($regPkg) { $nativeRegistered = $true }
            } catch {
                $nativeErr = $_.Exception.Message
            }
        } else {
            $nativeErr = '当前系统非 x64 架构，跳过原生 Win11 COM 扩展。'
        }

        if ($nativeRegistered) {
            & $removeOwnedClassicEntries
            & $removeOwnedClassicMenuOverride
            Invoke-ShellRefresh
            $win11MenuActualMode = 'Native'
            $registryMode = "Win11 原生一级菜单（$terminalLabel）"
            Write-Ok "已注册 Win11 原生一级右键菜单（保留 Win11 新版右键样式，无需「显示更多选项」，动态解析 wt.exe 兼容自动更新）。"
        } else {
            & $writeClassicEntries
            Write-Warn2 ("Win11 原生一级菜单注册未成功（通常因为未开启 Windows 开发者模式）：{0}" -f $nativeErr)
            $useClassicFallback = $false
            if ($Win11MenuMode -eq 'Auto' -and (Test-IsInteractiveConsole)) {
                $ans = Read-Host '是否回退切换为 Win10 经典右键菜单以便右击直接显示（纯 HKCU，卸载自动还原）？[Y/n]'
                if ([string]::IsNullOrWhiteSpace($ans) -or $ans.Trim() -match '^(y|yes)$') {
                    $useClassicFallback = $true
                }
            }
            if ($useClassicFallback) {
                & $enableClassicMenuOverride
                $win11MenuActualMode = 'ClassicOverride'
                $registryMode = "Win11 经典右键回退（$terminalLabel）"
                Write-Ok '已切换为经典完整右键菜单，右击即可直接看到「在此打开 AI 终端」（卸载时自动还原）。'
            } else {
                $win11MenuActualMode = 'LegacyOnly'
                $registryMode = "传统右键菜单（$terminalLabel）"
                Write-Warn2 '已写入传统右键菜单（位于「显示更多选项」中）。如需 Win11 右击直接显示，可开启「设置 -> 系统 -> 开发者选项 -> 开发者模式」后重跑安装，或运行 .\安装.ps1 -Win11MenuMode Classic。'
            }
        }
    } elseif ($isW11 -and $Win11MenuMode -eq 'Classic') {
        & $writeClassicEntries
        & $enableClassicMenuOverride
        $win11MenuActualMode = 'ClassicOverride'
        $registryMode = "Win11 经典右键回退（$terminalLabel）"
        Write-Ok '已启用 Win11 经典完整右键菜单（卸载时自动还原）。'
    } else {
        & $writeClassicEntries
        $win11MenuActualMode = 'LegacyOnly'
        $registryMode = $terminalLabel
        Write-Ok "启动方式：$registryMode"
    }
}

$installedRulesManifest = Join-Path $RulesDir '.installed-manifest.sha256'
$state = [pscustomobject]@{
    version = 1
    packageId = $PackageId
    installedAt = [datetimeoffset]::Now.ToString('o')
    userHome = $UserHome
    rulesDir = $RulesDir
    launcherDir = $LauncherDir
    pickerPath = $pickerPath
    configPath = $configPath
    win11MenuDir = $win11MenuDir
    win11MenuMode = $win11MenuActualMode
    win11PackageName = $Win11PackageName
    claudeEntry = $claudeEntry
    codexEntry = $codexEntry
    agyPluginsDir = $agyPluginsDir
    agyPlugins = @($agyPluginNames)
    registrySkipped = [bool]$SkipRegistry
    registryMode = $registryMode
    operationBackup = $operationBackup
    original = $original
    entryInstall = $entryInstall
    purge = $purgeState
    hashes = [pscustomobject]@{
        picker = (Get-FileHash -LiteralPath $pickerPath -Algorithm SHA256).Hash.ToLowerInvariant()
        config = (Get-FileHash -LiteralPath $configPath -Algorithm SHA256).Hash.ToLowerInvariant()
        rulesManifest = (Get-FileHash -LiteralPath $installedRulesManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    }
}
Write-Utf8NoBom $statePath ($state | ConvertTo-Json -Depth 16)

Write-Step '运行安装后自检'
$selfTestOutput = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $pickerPath -SelfTest 2>&1
if ($LASTEXITCODE -ne 0 -or ($selfTestOutput -join "`n") -notmatch 'SELFTEST PASS') {
    throw "启动器自检失败：$($selfTestOutput -join ' ')"
}
$docsOutput = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RulesDir 'tools\check_docs.ps1') -ProjectRoot $RulesDir -SkipStateCheck 2>&1
if ($LASTEXITCODE -ne 0 -or ($docsOutput -join "`n") -notmatch 'PASS') {
    throw "规则文档自检失败：$($docsOutput -join ' ')"
}
$tokenLeak = Get-ChildItem -LiteralPath $RulesDir -Recurse -File | Select-String -SimpleMatch '{{GLOBAL_RULES_ROOT}}','{{CLAUDE_ENTRY_PATH}}','{{LAUNCHER_PATH}}','{{BACKUP_ROOT}}' -ErrorAction SilentlyContinue
if ($tokenLeak) { throw '安装后的规则仍含未替换令牌。' }
$watchdogScript = Join-Path $RulesDir 'tools\agy_watchdog.py'
if (-not (Test-Path -LiteralPath $watchdogScript -PathType Leaf)) { throw "缺少看门狗脚本：$watchdogScript" }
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
$peerScript = Join-Path $RulesDir 'tools\agy_peer_subagent.py'
if (-not (Test-Path -LiteralPath $peerScript -PathType Leaf)) { throw "缺少跨 AI 子代理桥接脚本：$peerScript" }
if ($pythonExe) {
    $wdOutput = & $pythonExe -X utf8 $watchdogScript --self-test 2>&1
    if ($LASTEXITCODE -ne 0 -or ($wdOutput -join "`n") -notmatch 'SELFTEST PASS') {
        throw "Antigravity 看门狗自检失败：$($wdOutput -join ' ')"
    }
    $peerTestOut = & $pythonExe -X utf8 $peerScript --self-test 2>&1
    if ($LASTEXITCODE -ne 0 -or ($peerTestOut -join "`n") -notmatch 'SELFTEST PASS') {
        throw "Antigravity 跨 AI 子代理自检失败：$($peerTestOut -join ' ')"
    }
    $peerInstallOut = & $pythonExe -X utf8 $peerScript --install-agy --user-home $UserHome --proxy-mode auto 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Antigravity 跨 AI 子代理全局安装失败：$($peerInstallOut -join ' ')"
    }
    Write-Ok '启动器 SELFTEST PASS；规则文档检查 PASS；看门狗 SELFTEST PASS；跨 AI 子代理 SELFTEST PASS；已配置 ~/.gemini/config。'
} else {
    Write-Warn2 '未检测到 Python 3，跳过 Antigravity 看门狗与跨 AI 子代理自检；需要时请安装 Python 3。'
    Write-Ok '启动器 SELFTEST PASS；规则文档检查 PASS；未发现残留令牌。'
}

Write-Host ''
Write-Host '安装完成。' -ForegroundColor Green
Write-Host "  全局规则：$RulesDir" -ForegroundColor Gray
Write-Host "  AGY 插件：$agyPluginsDir（$($agyPluginNames -join '、')）" -ForegroundColor Gray
Write-Host "  启动器：  $pickerPath" -ForegroundColor Gray
Write-Host "  右键菜单：$MenuText（$registryMode）" -ForegroundColor Gray
Write-Host "  dsh-purge： $($purgeState.status) $($purgeState.version)（profile $($purgeState.profile)）" -ForegroundColor Gray
Write-Host "  回退备份：$operationBackup" -ForegroundColor Gray
Write-Host ''
