# 达梦驱动环境诊断（DB Query Tool）
#
# 用途：在报「达梦驱动加密模块加载失败」(-70089) 或「DLL load failed」的机器上，
#       逐项确认驱动文件是否齐全、能否被系统加载，并给出结论。
# 用法：双击同目录下的「诊断达梦连接.cmd」，或在当前目录执行：
#       powershell -NoProfile -ExecutionPolicy Bypass -File .\diagnose_dm.ps1
# 说明：只读检查，不修改任何文件、不连接数据库。

$ErrorActionPreference = 'Continue'

$ReleaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:problems = @()

function Add-Problem($text) { $script:problems += $text }

function Write-Section($title) {
    Write-Host ""
    Write-Host "== $title ==" -ForegroundColor Cyan
}

function Get-LoadResult($fullPath) {
    if (-not (Test-Path -LiteralPath $fullPath)) {
        return @{ Ok = $false; Reason = "文件不存在" }
    }
    try {
        $h = [NativeDll]::LoadLibraryW($fullPath)
        if ($h -ne [IntPtr]::Zero) {
            [void][NativeDll]::FreeLibrary($h)
            return @{ Ok = $true; Reason = "加载成功" }
        }
        $code = [System.Runtime.InteropServices.Marshal]::GetLastWin32Error()
        $msg = (New-Object System.ComponentModel.Win32Exception($code)).Message
        return @{ Ok = $false; Reason = "Win32 错误 $code : $msg" }
    }
    catch {
        return @{ Ok = $false; Reason = "调用失败: $($_.Exception.Message)" }
    }
}

if (-not ("NativeDll" -as [type])) {
    Add-Type -Namespace '' -Name 'NativeDll' -MemberDefinition @'
[DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
public static extern IntPtr LoadLibraryW(string lpFileName);
[DllImport("kernel32.dll", SetLastError = true)]
public static extern bool FreeLibrary(IntPtr hModule);
[DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
public static extern IntPtr SetDllDirectoryW(string lpPathName);
'@
}

Write-Host "达梦驱动环境诊断" -ForegroundColor Green
Write-Host "发布目录：$ReleaseDir"

Write-Section "1. 运行环境"
Write-Host ("操作系统   : " + [System.Environment]::OSVersion.VersionString)
Write-Host ("系统架构   : " + $env:PROCESSOR_ARCHITECTURE)
Write-Host ("PowerShell : " + $PSVersionTable.PSVersion)
Write-Host ("目录含中文 : " + ($ReleaseDir -match '[^\x00-\x7F]'))
Write-Host ("目录含空格 : " + ($ReleaseDir -match '\s'))
if ($ReleaseDir -match '[^\x00-\x7F]') {
    Write-Host "  提示：达梦客户端组件对非 ASCII 路径较敏感，建议移到 D:\DBQueryTool 这类纯英文路径再试。" -ForegroundColor Yellow
}

Write-Section "2. 必需文件"
$exe = Get-ChildItem -LiteralPath $ReleaseDir -Filter "DBQueryTool_*.exe" -File -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($exe) {
    Write-Host ("主程序     : " + $exe.Name + "  版本 " + $exe.VersionInfo.ProductVersion)
}
else {
    Write-Host "主程序     : 未找到 DBQueryTool_*.exe" -ForegroundColor Red
    Add-Problem "发布目录里没有找到主程序 exe"
}

$runtimes = @(Get-ChildItem -LiteralPath $ReleaseDir -File -Filter 'python3*.dll' |
    Where-Object { $_.BaseName -match '^python3[0-9]+$' })
if ($runtimes.Count -ne 1) {
    Add-Problem "无法确定唯一的 Python 运行库，请完整解压到新目录。"
    $abi = '3*'
} else {
    $abi = $runtimes[0].BaseName.Substring(6)
}
$required = @(
    @{ Path = "dmPython.cp${abi}-win_amd64.pyd"; Desc = "达梦驱动本体"; Critical = $true },
    @{ Path = "dmdpi-*.dll";                  Desc = "达梦 DPI 运行库"; Critical = $true },
    @{ Path = "libcrypto-3-x64.dll";          Desc = "OpenSSL 3 加密库（必须在根目录且叫这个名字）"; Critical = $true },
    @{ Path = "dmssl\ssleay32.dll";           Desc = "加密模块（SSL）"; Critical = $false },
    @{ Path = "dmssl\libeay32.dll";           Desc = "加密模块（crypto，OpenSSL 1.0）"; Critical = $false },
    @{ Path = "dmssl\msvcr100.dll";           Desc = "VC++ 2010 运行库"; Critical = $false }
)

foreach ($item in $required) {
    $pattern = Join-Path $ReleaseDir $item.Path
    $hits = @(Get-ChildItem -Path $pattern -File -ErrorAction SilentlyContinue)
    if ($hits.Count -eq 0) {
        Write-Host ("  [缺失] {0}  ({1})" -f $item.Path, $item.Desc) -ForegroundColor Red
        if ($item.Critical) {
            Add-Problem "缺少必需文件 $($item.Path)（$($item.Desc)）"
        }
        else {
            Add-Problem "缺少 $($item.Path)（$($item.Desc)），服务端要求加密通信时会报 -70089"
        }
    }
    else {
        $f = $hits[0]
        Write-Host ("  [OK]  {0}  {1:N0} 字节  ({2})" -f $f.Name, $f.Length, $item.Desc) -ForegroundColor Green
    }
}

# 常见误配：根目录只有 psycopg2 带哈希后缀的版本（libcrypto-3-x64-<hash>.dll），
# 或者把精确命名的副本只放进了 dmssl\ —— 两种情况实测都会报 -70089。
$rootExact = Test-Path -LiteralPath (Join-Path $ReleaseDir "libcrypto-3-x64.dll")
$hashed = @(
    Get-ChildItem -LiteralPath $ReleaseDir -Recurse -Filter "libcrypto-3-x64-*.dll" -File -ErrorAction SilentlyContinue
)
if (-not $rootExact -and $hashed.Count -gt 0) {
    Write-Host ("  [问题] 根目录只有带哈希后缀的 {0}，加载器按精确名找不到它" -f $hashed[0].Name) -ForegroundColor Red
    Add-Problem "根目录缺少精确命名的 libcrypto-3-x64.dll（只有哈希后缀版 $($hashed[0].Name)）"
}
$sslCopy = Join-Path $ReleaseDir "dmssl\libcrypto-3-x64.dll"
if ((Test-Path -LiteralPath $sslCopy) -and -not $rootExact) {
    Write-Host "  [问题] 精确命名的副本只在 dmssl\ 里，实测放这里不起作用，需要放到发布目录根下" -ForegroundColor Red
    Add-Problem "libcrypto-3-x64.dll 放在 dmssl\ 里无效，必须放在发布目录根下"
}

Write-Section "3. DLL 加载测试"
# 模拟主程序运行时的搜索环境：发布目录必须在 DLL 搜索路径上，
# 否则 dmdpi 的依赖（同目录 DLL）会被判定为「找不到指定的模块」。
[void][NativeDll]::SetDllDirectoryW($ReleaseDir)
$loadTargets = @(
    (Join-Path $ReleaseDir "dmdpi*.dll"),
    (Join-Path $ReleaseDir "libcrypto-3-x64.dll"),
    (Join-Path $ReleaseDir "dmssl\libeay32.dll"),
    (Join-Path $ReleaseDir "dmssl\ssleay32.dll")
)
foreach ($pattern in $loadTargets) {
    $files = @(Get-ChildItem -Path $pattern -File -ErrorAction SilentlyContinue)
    if ($files.Count -eq 0) {
        Write-Host ("  [跳过] {0} 不存在" -f (Split-Path -Leaf $pattern)) -ForegroundColor Yellow
        continue
    }
    foreach ($f in $files) {
        $r = Get-LoadResult $f.FullName
        if ($r.Ok) {
            Write-Host ("  [OK]  {0}" -f $f.Name) -ForegroundColor Green
        }
        else {
            Write-Host ("  [失败] {0} -> {1}" -f $f.Name, $r.Reason) -ForegroundColor Red
            Add-Problem "$($f.Name) 无法加载：$($r.Reason)"
        }
    }
}

Write-Section "4. 结论"
if ($script:problems.Count -eq 0) {
    Write-Host "驱动文件齐全，DLL 均可加载。若仍报 -70089，问题多半在服务端配置或网络链路，" -ForegroundColor Green
    Write-Host "请提供报错弹窗里的「原始错误」一行，以及服务端是否启用了通信加密。" -ForegroundColor Green
}
else {
    Write-Host "发现 $($script:problems.Count) 个问题：" -ForegroundColor Red
    $i = 0
    foreach ($p in $script:problems) {
        $i++
        Write-Host ("  $i) $p") -ForegroundColor Red
    }
    Write-Host ""
    Write-Host "处理建议：" -ForegroundColor Yellow
    Write-Host "  * 提示文件缺失：说明拷包时被跳过或被安全软件隔离，请重新完整复制整个文件夹；"
    Write-Host "  * 缺 libcrypto-3-x64.dll：到 psycopg2_binary.libs 目录找到 libcrypto-3-x64-<哈希>.dll，"
    Write-Host "    复制一份并改名为 libcrypto-3-x64.dll 放到【发布目录根下】（和 exe 同级），不要只放 dmssl\；"
    Write-Host "  * 路径含中文或空格：移动到纯英文路径（如 D:\DBQueryTool）后重试。"
}
Write-Host ""
if ($script:problems.Count) { exit 1 }
exit 0
