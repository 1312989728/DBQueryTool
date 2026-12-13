# 生成桌面快捷方式（DB Query Tool）
#
# 用法：在发布目录里双击「创建桌面快捷方式.cmd」；
#       或在 PowerShell 里执行：
#         powershell -NoProfile -ExecutionPolicy Bypass -File .\create_shortcut.ps1
#
# 说明：
#   * 脚本必须与 exe 放在同一目录（发布目录根下）；
#   * 快捷方式名称、图标自动取自 exe 的版本信息，升级版本后重新运行即可覆盖；
#   * 桌面路径按当前用户的实际桌面取（兼容 OneDrive 重定向）。

$ErrorActionPreference = 'Stop'

function Write-Step($text) { Write-Host $text }

try {
    $ReleaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path

    $exe = Get-ChildItem -LiteralPath $ReleaseDir -Filter '*.exe' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -notmatch '(?i)unins|setup|vcredist' } |
        Sort-Object Length -Descending |
        Select-Object -First 1

    if (-not $exe) {
        throw "未在「$ReleaseDir」找到可执行文件。请把本脚本放在发布目录根下（与 exe 同级）。"
    }

    $info = $exe.VersionInfo
    $product = if ($info.ProductName) { $info.ProductName } else { 'DB Query Tool' }
    $version = if ($info.ProductVersion) { $info.ProductVersion } else { $info.FileVersion }
    $shortcutName = if ($version) { "$product $version" } else { $product }

    $desktop = [Environment]::GetFolderPath('Desktop')
    if ([string]::IsNullOrWhiteSpace($desktop) -or -not (Test-Path -LiteralPath $desktop)) {
        throw "无法定位当前用户的桌面目录，请手工创建快捷方式。"
    }

    $linkPath = Join-Path $desktop "$shortcutName.lnk"

    $shell = New-Object -ComObject WScript.Shell
    try {
        $link = $shell.CreateShortcut($linkPath)
        $link.TargetPath = $exe.FullName
        $link.WorkingDirectory = $ReleaseDir
        $link.IconLocation = "$($exe.FullName),0"
        $link.Description = "$product - 数据库查询工具 ($version)"
        $link.WindowStyle = 1
        $link.Save()
    }
    finally {
        if ($link) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($link) }
        if ($shell) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell) }
    }

    Write-Step ""
    Write-Step "✔ 桌面快捷方式已创建"
    Write-Step "  快捷方式：$linkPath"
    Write-Step "  指向程序：$($exe.FullName)"
    Write-Step "  起始位置：$ReleaseDir"
    Write-Step ""
    Write-Step "提示：程序的 data 目录（连接配置、已保存查询、日志）就在 exe 所在的这个文件夹里，"
    Write-Step "      由程序按 exe 位置自动定位，与启动时的工作目录无关。"
    Write-Step "      如果以后把整个发布文件夹搬到别处，重新运行本脚本即可刷新快捷方式。"
    exit 0
}
catch {
    Write-Host ""
    Write-Host "✘ 创建失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
