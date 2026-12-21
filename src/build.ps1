# 注意：本文件必须保存为「UTF-8 with BOM」。
# Windows PowerShell 5.1 会按系统 ANSI（简体中文为 GBK）读取无 BOM 的脚本，
# 中文注释末尾的字节会连换行一起吃掉，使下一行代码被并进注释而静默失效。
param(
    [string]$Python = "python",
    [switch]$Production,
    # 快速构建：跳过联网依赖审计（pip-audit 需遍历全部依赖元数据，联网慢时可能
    # 耗十几分钟甚至挂死），直接复用上一次生成的 build\SBOM.cdx.json。
    [switch]$SkipAudit,
    [string]$CertificateThumbprint = "",
    [string]$OutputDirectory = "",
    [string]$OdbcInstaller = ""
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PmDir = Split-Path -Parent $ProjectDir
$IconPath = Join-Path $ProjectDir "assets\dbquerytool.ico"
$WindowIcon = Join-Path $ProjectDir "assets\dbquerytool.png"
# 应用版本号（与 config/app_settings.py、tools/version_info.txt 保持一致）
$AppVersion = "1.2.7"
$ExeName = "DBQueryTool_$AppVersion"
$BuildWorkDir = Join-Path $ProjectDir "build"
$BuildDistDir = Join-Path $ProjectDir "build\dist"
$GeneratedReleaseDir = Join-Path $BuildDistDir $ExeName
$ReleaseDir = if ($OutputDirectory) {
    [System.IO.Path]::GetFullPath($OutputDirectory)
}
else {
    Join-Path $PmDir "DBQueryTool"
}
$env:PYINSTALLER_CONFIG_DIR = Join-Path $ProjectDir "build\pyinstaller-cache"

$ResolvedPmDir = [System.IO.Path]::GetFullPath($PmDir).TrimEnd('\')
$ResolvedReleaseDir = [System.IO.Path]::GetFullPath($ReleaseDir).TrimEnd('\')
if (-not $ResolvedReleaseDir.StartsWith(
    $ResolvedPmDir + '\',
    [System.StringComparison]::OrdinalIgnoreCase
)) {
    throw "Unsafe release directory: $ResolvedReleaseDir"
}
if ($ResolvedReleaseDir.Equals(
    [System.IO.Path]::GetFullPath($ProjectDir).TrimEnd('\'),
    [System.StringComparison]::OrdinalIgnoreCase
)) {
    throw "Release directory cannot be the source directory."
}
if (Test-Path -LiteralPath $ResolvedReleaseDir) {
    throw "Release target already exists. Choose a new -OutputDirectory: $ResolvedReleaseDir"
}
if (Test-Path -LiteralPath $GeneratedReleaseDir) {
    throw "Staging target already exists. Inspect and archive it before building: $GeneratedReleaseDir"
}
if ($Production -and $SkipAudit) {
    throw "Production build requires a fresh dependency audit."
}
if ($Production -and -not $CertificateThumbprint) {
    throw "Production build requires -CertificateThumbprint for code signing."
}

if (-not (Test-Path -LiteralPath $IconPath -PathType Leaf)) {
    throw "Missing application icon: $IconPath"
}

Push-Location $ProjectDir
try {
    New-Item -ItemType Directory -Path $BuildWorkDir -Force | Out-Null
    # unittest 会把用例进度写到 stderr。在 $ErrorActionPreference='Stop' 下，
    # PowerShell 5.1 会把原生程序的 stderr 当成 NativeCommandError 终止构建
    # （表现为 8~11 秒就失败、但用例其实全过）。这里临时放宽，改看退出码。
    $PreviousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Python -m unittest discover -s tests -v 2>&1 | Out-Host
    $TestExitCode = $LASTEXITCODE
    $ErrorActionPreference = $PreviousErrorAction
    if ($TestExitCode -ne 0) {
        throw "Automated tests failed with exit code $TestExitCode"
    }
    $SbomPath = Join-Path $ProjectDir "build\SBOM.cdx.json"
    if ($SkipAudit) {
        if (-not (Test-Path -LiteralPath $SbomPath -PathType Leaf)) {
            throw (
                "SkipAudit requires an existing SBOM at $SbomPath. " +
                "Run one full build (without -SkipAudit) first."
            )
        }
        Write-Host "SkipAudit: reusing existing SBOM -> $SbomPath"
    }
    else {
        & $Python -m pip_audit `
            -r (Join-Path $ProjectDir "requirements-lock.txt") `
            --cache-dir (Join-Path $ProjectDir "build\pip-audit-cache") `
            --timeout 30 `
            --format cyclonedx-json `
            --output $SbomPath
        if ($LASTEXITCODE -ne 0) {
            throw "Dependency vulnerability audit failed with exit code $LASTEXITCODE"
        }
    }
    # 校验用的 TOC 必须由本次构建生成，先删除上一次的旧文件避免误判。
    $AnalysisToc = Join-Path $BuildWorkDir (Join-Path $ExeName "Analysis-00.toc")
    Remove-Item -LiteralPath $AnalysisToc -Force -ErrorAction SilentlyContinue

    # 达梦 dmPython 2.6+ 的 wheel 自带 DPI 运行库：
    # - dmdpi*.dll / dmcfg*.dll 等散落在 site-packages 根目录，由 PyInstaller
    #   的依赖分析随 dmPython.pyd 一并收集；
    # - dmssl 目录是运行时动态加载的，PyInstaller 不会自动收集，
    #   构建完成后手工复制到发布目录（服务端启用 SSL 通信时必需）。
    $DmSslDir = ""
    try {
        $DmSitePackages = (& $Python -c "import site; print([p for p in site.getsitepackages() if p.endswith('site-packages')][0])").Trim()
        $CandidateDmSsl = Join-Path $DmSitePackages "dmssl"
        if (Test-Path -LiteralPath $CandidateDmSsl -PathType Container) {
            $DmSslDir = $CandidateDmSsl
        }
    } catch {
        $DmSslDir = ""
    }

    & $Python -m PyInstaller `
        --clean `
        --onedir `
        --contents-directory . `
        --windowed `
        --name $ExeName `
        --workpath $BuildWorkDir `
        --distpath $BuildDistDir `
        --specpath $BuildWorkDir `
        --icon $IconPath `
        --version-file (Join-Path $ProjectDir "tools\version_info.txt") `
        --add-data "$WindowIcon;assets" `
        --hidden-import pymysql `
        --hidden-import pyodbc `
        --hidden-import oracledb `
        --hidden-import psycopg2 `
        --hidden-import openpyxl `
        --hidden-import dmPython `
        --collect-submodules cryptography `
        --collect-data tzdata `
        --exclude-module tkinter `
        --exclude-module unittest `
        --exclude-module pydoc `
        --exclude-module numpy `
        --exclude-module PIL `
        --exclude-module docutils `
        --exclude-module pygments `
        --exclude-module jinja2 `
        --exclude-module win32com `
        --exclude-module pythoncom `
        --exclude-module pywintypes `
        --exclude-module PySide6.QtNetwork `
        --exclude-module PySide6.QtOpenGL `
        --exclude-module PySide6.QtOpenGLWidgets `
        --exclude-module PySide6.QtPdf `
        --exclude-module PySide6.QtPdfWidgets `
        --exclude-module PySide6.QtQml `
        --exclude-module PySide6.QtQuick `
        --exclude-module PySide6.QtQuickWidgets `
        main.py

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }

    # python-oracledb 的 thin 模式是在连接时才导入 cryptography.x509 等模块，
    # 一旦没被打进冻结包，用户侧连接会报 DPY-3016（cryptography 无法导入）。
    # 因此这里显式校验这些模块确实进入了冻结包，避免再次静默打出不可用的包。
    $AnalysisToc = Join-Path $BuildWorkDir (Join-Path $ExeName "Analysis-00.toc")
    if (-not (Test-Path -LiteralPath $AnalysisToc -PathType Leaf)) {
        throw "PyInstaller analysis output is missing: $AnalysisToc"
    }
    $AnalysisContent = Get-Content -LiteralPath $AnalysisToc -Raw
    $RequiredFrozenModules = @(
        "pymysql.connections",
        "pymysql._auth",
        "cryptography",
        "cryptography.x509",
        "cryptography.hazmat.primitives.kdf.pbkdf2"
    )
    foreach ($RequiredModule in $RequiredFrozenModules) {
        $Quoted = "'" + [Regex]::Escape($RequiredModule) + "'"
        if ($AnalysisContent -notmatch $Quoted) {
            throw "Frozen bundle is missing module '$RequiredModule'."
        }
    }

    if (-not (Test-Path -LiteralPath $GeneratedReleaseDir -PathType Container)) {
        throw "PyInstaller output is missing: $GeneratedReleaseDir"
    }

    # 达梦驱动校验：dmdpi*.dll 缺失会导致连接时报 -70089 / DLL load failed；
    # dmssl 目录用于服务端启用 SSL 通信的场景，手工补充到发布目录。
    $DmInstalled = (& $Python -c "import importlib.util; print(1 if importlib.util.find_spec('dmPython') else 0)").Trim()
    if ($DmInstalled -eq "1") {
        $DmDpiFiles = @(
            Get-ChildItem -LiteralPath $GeneratedReleaseDir -Filter "dmdpi*.dll" -File -ErrorAction SilentlyContinue
        )
        if ($DmDpiFiles.Count -eq 0) {
            throw (
                "Frozen bundle is missing dmPython DPI runtime (dmdpi*.dll). " +
                "Dameng (DM) connections would fail at runtime."
            )
        }
        if ($DmSslDir) {
            $TargetDmSsl = Join-Path $GeneratedReleaseDir "dmssl"
            Copy-Item -LiteralPath $DmSslDir -Destination $TargetDmSsl -Recurse -Force
        }

        # dmssl\ssleay32.dll 的导入表里有「精确文件名」的 libcrypto-3-x64.dll，
        # 而 dmPython 的 wheel 只带 libeay32.dll（OpenSSL 1.0），PyInstaller 另外
        # 收进来的又是 psycopg2 的哈希后缀版（libcrypto-3-x64-4b44…dll）。
        # 按名找不到 → 服务端启用了加密通信时连接报 -70089「加密模块加载失败」。
        #
        # 实测结论（剥离 PATH 后逐项对照）：
        #   * 副本放「包根目录」（与 dmPython.pyd / dmdpi*.dll 同级）→ 连接成功；
        #   * 副本只放 dmssl\ 并注册该目录 → 仍然 -70089。
        # 因此必须放到包根目录，且构建时缺这份文件应直接失败，不能带病出包。
        $OpenSslSource = @(
            Get-ChildItem -LiteralPath $GeneratedReleaseDir -Recurse `
                -Filter "libcrypto-3-x64-*.dll" -File -ErrorAction SilentlyContinue |
            Select-Object -First 1
        )
        if ($OpenSslSource.Count -eq 0) {
            throw (
                "未找到 libcrypto-3-x64-*.dll，无法补齐达梦加密模块的 OpenSSL 3 依赖。" +
                "打出来的包在服务端启用加密通信时会报 -70089（加密模块加载失败）。"
            )
        }
        Copy-Item -LiteralPath $OpenSslSource[0].FullName -Destination (
            Join-Path $GeneratedReleaseDir "libcrypto-3-x64.dll"
        ) -Force
    }

    $ReleaseParent = [System.IO.Path]::GetDirectoryName($ResolvedReleaseDir)
    New-Item -ItemType Directory -Path $ReleaseParent -Force | Out-Null
    [System.IO.Directory]::Move($GeneratedReleaseDir, $ResolvedReleaseDir)
    $ReleaseDir = $ResolvedReleaseDir

    # Qt 默认会带入 QML、PDF、OpenGL 和额外图像插件，本程序只使用 Widgets。
    # 删除前对每个绝对路径做边界检查，确保不会越出发布目录。
    $ReleaseRoot = [System.IO.Path]::GetFullPath($ReleaseDir).TrimEnd('\') + '\'
    $OptionalRuntimePaths = @(
        "PySide6\opengl32sw.dll",
        "PySide6\Qt6Network.dll",
        "PySide6\Qt6OpenGL.dll",
        "PySide6\Qt6Pdf.dll",
        "PySide6\Qt6Qml.dll",
        "PySide6\Qt6QmlMeta.dll",
        "PySide6\Qt6QmlModels.dll",
        "PySide6\Qt6QmlWorkerScript.dll",
        "PySide6\Qt6Quick.dll",
        "PySide6\Qt6Svg.dll",
        "PySide6\Qt6VirtualKeyboard.dll",
        "PySide6\plugins\iconengines",
        "PySide6\plugins\imageformats",
        "PySide6\plugins\platforminputcontexts",
        "PySide6\plugins\platforms\qdirect2d.dll",
        "PySide6\plugins\platforms\qoffscreen.dll"
    )
    foreach ($RelativePath in $OptionalRuntimePaths) {
        $TargetPath = [System.IO.Path]::GetFullPath(
            (Join-Path $ReleaseDir $RelativePath)
        )
        if (-not $TargetPath.StartsWith(
            $ReleaseRoot,
            [System.StringComparison]::OrdinalIgnoreCase
        )) {
            throw "Refusing to remove path outside release directory: $TargetPath"
        }
        if (Test-Path -LiteralPath $TargetPath) {
            try {
                Remove-Item -LiteralPath $TargetPath -Recurse -Force -ErrorAction Stop
            }
            catch {
                # 裁剪只是体积优化：某些环境（回收站不可用、文件被占用、权限受限）
                # 会拒绝删除，此时保留文件继续构建，不能因此让整个发布包作废。
                Write-Warning "跳过可选组件裁剪: $RelativePath - $($_.Exception.Message)"
            }
        }
    }

    New-Item -ItemType Directory -Path (Join-Path $ReleaseDir "data") -Force | Out-Null

    $Connections = @{
        version = "1.0"
        items = @()
    } | ConvertTo-Json -Depth 3
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText(
        (Join-Path $ReleaseDir "data\connections.json"),
        $Connections,
        $Utf8NoBom
    )

    $SavedQueries = @{
        version = "1.0"
        queries = @()
    } | ConvertTo-Json -Depth 3
    [System.IO.File]::WriteAllText(
        (Join-Path $ReleaseDir "data\saved_queries.json"),
        $SavedQueries,
        $Utf8NoBom
    )
    [System.IO.File]::WriteAllText(
        (Join-Path $ReleaseDir "data\connections.json.bak"),
        $Connections,
        $Utf8NoBom
    )
    [System.IO.File]::WriteAllText(
        (Join-Path $ReleaseDir "data\saved_queries.json.bak"),
        $SavedQueries,
        $Utf8NoBom
    )

    $LegacyKey = Join-Path $ReleaseDir "data\fernet.key"
    if (Test-Path -LiteralPath $LegacyKey) {
        throw "Release validation failed: legacy Fernet key is present."
    }
    $ConnectionCount = @(
        (Get-Content -LiteralPath (
            Join-Path $ReleaseDir "data\connections.json"
        ) -Raw | ConvertFrom-Json).items
    ).Count
    $SavedQueryCount = @(
        (Get-Content -LiteralPath (
            Join-Path $ReleaseDir "data\saved_queries.json"
        ) -Raw | ConvertFrom-Json).queries
    ).Count
    if ($ConnectionCount -ne 0 -or $SavedQueryCount -ne 0) {
        throw "Release validation failed: packaged user data is not empty."
    }

    $ExePath = Join-Path $ReleaseDir "$ExeName.exe"
    if ($CertificateThumbprint) {
        $CertificatePath = (
            "Cert:\CurrentUser\My\" + $CertificateThumbprint.Replace(" ", "")
        )
        $Certificate = Get-Item -LiteralPath $CertificatePath -ErrorAction Stop
        $Signature = Set-AuthenticodeSignature `
            -FilePath $ExePath `
            -Certificate $Certificate `
            -HashAlgorithm SHA256
        if ($Signature.Status -ne "Valid") {
            throw "Code signing failed: $($Signature.StatusMessage)"
        }
    }
    elseif ($Production) {
        throw "Production build is not signed."
    }

    $Hash = (Get-FileHash -LiteralPath $ExePath -Algorithm SHA256).Hash
    Copy-Item -LiteralPath $SbomPath -Destination (
        Join-Path $ReleaseDir "SBOM.cdx.json"
    ) -Force

    # 随包附带的使用辅助资料：桌面快捷方式脚本 + 版本升级日志。
    # 源文件放在 tools\ 下，缺失即视为构建失败，避免发出缺物料的包。
    $ExtraFiles = @(
        "create_shortcut.ps1",
        "创建桌面快捷方式.cmd",
        "diagnose_dm.ps1",
        "诊断达梦连接.cmd",
        "版本升级日志.md"
    )
    foreach ($ExtraFile in $ExtraFiles) {
        $ExtraSource = Join-Path (Join-Path $ProjectDir "tools") $ExtraFile
        if (-not (Test-Path -LiteralPath $ExtraSource -PathType Leaf)) {
            throw "Missing release extra file: $ExtraSource"
        }
        Copy-Item -LiteralPath $ExtraSource -Destination (
            Join-Path $ReleaseDir $ExtraFile
        ) -Force
    }
    Write-Host "Bundled extras: $($ExtraFiles -join ', ')"
    $DriverDir = Join-Path $ReleaseDir 'drivers'
    New-Item -ItemType Directory -Path (Join-Path $DriverDir 'Oracle') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $ProjectDir 'tools\驱动说明.md') -Destination $DriverDir
    if ($OdbcInstaller) {
        $InstallerDir = New-Item -ItemType Directory -Path (Join-Path $DriverDir 'SQLServer') -Force
        $InstallerFile = Join-Path $InstallerDir.FullName 'msodbcsql.msi'
        Copy-Item -LiteralPath $OdbcInstaller -Destination $InstallerFile
        $InstallerSignature = Get-AuthenticodeSignature -LiteralPath $InstallerFile
        if ($InstallerSignature.Status -ne 'Valid' -or
            $InstallerSignature.SignerCertificate.Subject -notmatch '^CN=Microsoft Corporation,' -or
            (Get-FileHash -LiteralPath $InstallerFile).Hash -ne '2C43B78001FE7661E3017237AF19BDCF030F41ACBDD4A4308A5F7736E37A80A4') {
            throw 'Unexpected SQL Server ODBC installer. Expected Microsoft 18.7.1.1 x64 (zh-CN).'
        }
    }
    [System.IO.File]::WriteAllText(
        (Join-Path $ReleaseDir "SHA256SUMS.txt"),
        "$Hash  $ExeName.exe`r`n",
        $Utf8NoBom
    )

    Write-Host "Build completed: $ReleaseDir"
}
finally {
    Pop-Location
}
