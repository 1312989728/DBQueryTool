# Windows 构建与发布

## 1. 准备隔离环境

1.2.7 使用 Windows x64、Python 3.11 x64 构建。推荐在全新的虚拟环境中构建。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-build-lock.txt
```

依赖锁文件用于可重复构建；升级依赖必须先通过测试和漏洞扫描，不能直接修改生产环境。

图标源文件为 `assets/dbquerytool.svg`。修改后运行 `.\.venv\Scripts\python.exe tools\render_icon.py`，同步生成 EXE 使用的多尺寸 ICO 和应用窗口使用的 PNG。构建直接使用这两个文件。

## 2. 自动化检查

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

`build.ps1` 也会自动执行上述测试，任何测试失败都会停止打包。
构建同时执行 `pip-audit`，发现已知依赖漏洞会停止，并生成 CycloneDX `SBOM.cdx.json`。

MySQL 实库回归独立于单元测试。传入已解压的 Windows MySQL 目录（包含 `bin\mysqld.exe`），脚本在临时目录启动仅监听本机随机端口的实例，使用要求 TLS 的只读账号验证登录、中文密码、库表视图、查询和会话锁等待，结束后关闭实例。不要传入生产连接信息。

```powershell
.\.venv\Scripts\python.exe -m tests.manual_mysql_connections C:\mysql-8.0.46-winx64
.\.venv\Scripts\python.exe -m tests.manual_mysql_connections C:\mysql-8.4.11-winx64
```

如需在开发机上验收实际 GUI 查询流程（单元格确认/提交/冲突检测、复制完整列、CSV、多页签、提交/回滚、错误登录提示和中文数据），可在**保存本机测试连接的同一 Windows 用户**下运行：

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m tests.manual_mysql_app_acceptance
```

脚本仅接受发布目录 `DBQueryTool_1.2.7\data\connections.json` 中指向 `127.0.0.1:3306/db_query_tool_crud_test` 的 `dbqtcrud` 专用测试连接。它在该专用数据库中创建随机名称的 InnoDB 临时表、完成检查并在 `finally` 中删除；不写入业务表，也不修改连接配置。脱敏结果写到 `build\mysql-application-acceptance.json`。Windows DPAPI 密码不能跨用户解密。

> **快速迭代构建**：`pip-audit` 需要联网遍历 `requirements-lock.txt` 中全部依赖的元数据，网络慢时会稳定占用 7～10 分钟（甚至因单个请求挂死而无限等待），而此时尚未开始编译。本地反复调试界面时可用 `-SkipAudit` 跳过该步，直接复用上一次生成的 `build\SBOM.cdx.json`（该文件不存在则报错退出）：
>
> ```powershell
> .\build.ps1 -Python .\.venv\Scripts\python.exe -SkipAudit
> ```
>
> 正式出包/对外分发必须跑一次**不带** `-SkipAudit` 的完整构建，确保审计与 SBOM 是新生成的。

## 3. 开发验收包

如需附带微软简体中文 ODBC 18.7.1.1 x64 离线安装包，使用 `-OdbcInstaller C:\packages\msodbcsql.msi`。构建时校验签名和固定 SHA256。安装 DB Query Tool 不会自动安装 ODBC。对外分发前确认许可条件。

```powershell
.\build.ps1 -Python .\.venv\Scripts\python.exe
```

输出为源码目录同级的 `..\DBQueryTool` 文件夹。必须分发整个文件夹，不能只复制 EXE。

构建脚本只允许发布到不存在的新目录，避免覆盖已保存查询、备份和其他文件。若上次构建中断并留下 `build\dist\DBQueryTool_1.2.7`，请先检查并归档该目录。正式构建禁止 `-SkipAudit`，需要有效的签名证书。

若默认目录已在使用，可安全生成到另一个源码同级目录：

```powershell
.\build.ps1 `
  -Python .\.venv\Scripts\python.exe `
  -OutputDirectory (Join-Path (Resolve-Path ..).Path 'DBQueryTool_1.2.7')
```

### 随包附带的使用辅助资料

发布目录根下会额外带上以下三项，源文件在 `tools\`，由 `build.ps1` 复制；**源文件缺失会导致构建直接失败**，避免发出缺物料的包：

| 文件 | 作用 |
| --- | --- |
| `create_shortcut.ps1` | 按 exe 版本信息生成桌面快捷方式（必须保存为 UTF-8 with BOM，否则 PowerShell 5.1 会按 GBK 读中文而解析失败） |
| `创建桌面快捷方式.cmd` | 双击入口，纯 ASCII，只负责调用上面的 ps1 并 `pause` |
| `版本升级日志.md` | 初始版本 → 当前版本的功能演进（加入 / 变更 / 移除 / 修复） |

## 4. 正式生产包

```powershell
.\build.ps1 `
  -Python .\.venv\Scripts\python.exe `
  -Production `
  -CertificateThumbprint "代码签名证书指纹"
```

生产模式必须完成 Authenticode 签名，否则构建失败。成功后检查：

- `DBQueryTool_1.2.7.exe` 的签名状态为 `Valid`；
- 文件版本和产品版本为 `1.2.7`；
- `SHA256SUMS.txt` 与 EXE 哈希一致；
- `data/connections.json` 和 `data/saved_queries.json` 均为空；
- 发布包中不存在 `fernet.key`；
- 在干净 Windows x64 虚拟机完成启动和五类数据库验收（MySQL / SQL Server / Oracle / PostgreSQL / 达梦）。

## 5. 外部数据库组件

- SQL Server：Microsoft ODBC Driver 18/17 for SQL Server。
- Oracle 新版：默认使用 python-oracledb Thin 模式。
- Oracle 旧版：安装与应用同为 x64 的 Instant Client，并使用 Thick 模式。
- MySQL、PostgreSQL：Python 驱动已打包，但仍需验证服务器版本及 TLS 策略。
- 达梦 DM8：使用官方 `dmPython`，2.6 及以上版本的 wheel **自带 DPI 运行库**，目标机无需安装达梦客户端、也无需配置 `DM_HOME`。发布包需包含 site-packages 根目录下的 `dmdpi*.dll`、`dmcfg*.dll` 等文件，`dmssl\` 目录（服务端启用 SSL 通信时必需），以及**包根目录下一份精确命名的 `libcrypto-3-x64.dll`**（缺它换机后必报 `-70089 加密模块加载失败`）。

密码在 Windows 上使用当前用户 DPAPI。连接配置复制到另一台电脑或另一个 Windows 用户后，需要重新输入密码。

## 6. 打包约束（改 build.ps1 前必读）

- **build.ps1 必须保存为 UTF-8 with BOM。** Windows PowerShell 5.1 会按系统 ANSI（简体中文为 GBK）读取没有 BOM 的脚本，中文注释末尾的字节会把换行一起吃掉，下一行代码被并入注释后静默失效（不报语法错，构建照常在错误状态下继续）。改动后按磁盘行数核对一次：

  ```powershell
  (Get-Content .\build.ps1).Count   # 必须等于文件实际行数
  ```

- **必须保留 `--collect-submodules cryptography`。** python-oracledb 的 thin 模式在建立连接时才导入 `cryptography.x509`、`cryptography.hazmat.primitives.kdf.pbkdf2` 等模块。缺失这些模块可能导致打包后连接失败。

  ```text
  DPY-3016: python-oracledb thin mode cannot be used because the
  cryptography package cannot be imported
  cannot import name x509
  ```

  build.ps1 在打包后会读取 `build\<ExeName>\Analysis-00.toc`，校验 `cryptography`、`cryptography.x509`、`cryptography.hazmat.primitives.kdf.pbkdf2` 确实进入了冻结包，缺失即终止构建。

- **必须保证达梦驱动运行库进入冻结包。** `dmPython` 的 DPI 库（`dmdpi*.dll`、`dmcfg*.dll`、`dmcomm*.dll` 等）散落在 site-packages 根目录且带哈希后缀，由 PyInstaller 的依赖分析随 `dmPython.pyd` 收集；`dmssl\` 目录是运行时动态加载的，PyInstaller 不会自动识别，脚本会在构建完成后把它复制到发布目录。构建后会校验 `dmdpi*.dll` 是否存在，缺失即终止——否则用户侧连接达梦会报 `DLL load failed` 或 `[CODE:-70089]加密模块加载失败`。

- **`libcrypto-3-x64.dll` 必须放在发布包根目录，且必须叫这个名字。** `dmssl\ssleay32.dll` 的导入表按精确文件名引用它，但 wheel 自带的只有 OpenSSL 1.0 的 `libeay32.dll`，PyInstaller 另行收进来的是 psycopg2 的哈希后缀版（`libcrypto-3-x64-<hash>.dll`），两者名字对不上。`build.ps1` 会找到那个哈希后缀版，复制成精确命名的 `libcrypto-3-x64.dll` 放到**发布目录根下**（与 `dmPython.pyd`、`dmdpi*.dll` 同级），找不到就终止构建。实测（`PATH` 剥离到仅剩系统目录）：放根目录可正常连接；只放 `dmssl\` 并注册该目录仍报 `-70089` —— 所以**不要**把它只放进 `dmssl\`，那里放一份是不起作用的。打包机若恰好 `PATH` 里有 Git（`mingw64\bin`）或 MySQL Shell，它们自带的同名 DLL 会掩盖这个缺件问题，别因此认为包是完整的。换机排查见 `tools/诊断达梦连接.cmd`。

- PyInstaller 6.x 使用 `--contents-directory .` 保持平铺布局，达梦 DLL 校验与 Qt 组件裁剪依赖这个布局。
