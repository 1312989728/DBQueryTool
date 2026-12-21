<div align="center">

<img src="src/assets/dbquerytool.png" width="96" height="96" alt="DB Query Tool">

# DB Query Tool

**Windows 桌面数据库查询工具 — 多数据库连接、SQL 编辑、对象浏览、结果导出与安全写入**

当前源码及绿色版：**1.2.7** ｜ 平台：Windows 10/11 x64

> 本次 1.2.7 发布提供源码和最新绿色版 ZIP，**不提供修订版安装器**。本地保留的旧安装器不含最近的结果编辑框和 MySQL 1045 查询错误提示修复；不要用它替代最新 ZIP，也不要仅复制 EXE。

[下载 1.2.7 绿色版](https://github.com/1312989728/DBQueryTool/releases/latest/download/DBQueryTool_1.2.7.zip) ·
[1.2.7 发布说明](https://github.com/1312989728/DBQueryTool/releases/latest) ·
[下载源码 ZIP](https://github.com/1312989728/DBQueryTool/archive/refs/heads/main.zip) ·
[全部发布版本](https://github.com/1312989728/DBQueryTool/releases) ·
[源码说明](#方式-c源码运行与自行构建)

</div>

---

## 这是什么

DB Query Tool 是一个面向日常查询与运维排查的 Windows 桌面工具，基于 Python 3.11 + PySide6 开发。它把多数据库连接、库表浏览、SQL 编辑执行、结果预览/复制/导出、单表数据编辑和危险 SQL 防护放在同一个界面里，适合 DBA、开发和支持人员使用。

支持五类数据库：

| 数据库 | 驱动 / 依赖 | 说明 |
| --- | --- | --- |
| MySQL / MariaDB | PyMySQL（已打包） | 非缓冲游标流式读取大结果 |
| SQL Server | Microsoft ODBC Driver 18/17 for SQL Server | 新建连接默认启用 TLS 并验证证书 |
| Oracle | python-oracledb（Thin 模式） | 旧版 Oracle 需另装同架构 Instant Client 并使用 Thick 模式 |
| PostgreSQL | psycopg2（已打包） | 单条 SELECT 使用服务端游标分批读取 |
| 达梦 DM8 | dmPython（随包附带 DPI 运行库） | 目标机无需安装达梦客户端，也无需配置 `DM_HOME` |

主要功能：

- 连接管理：MySQL、SQL Server、Oracle、PostgreSQL、达梦，多连接切换，密码用当前 Windows 用户 DPAPI 加密保存。
- 对象浏览：左侧树展示连接 / 数据库 / 模式 / 表 / 视图，支持本地筛选、全库对象搜索、右键菜单。
- SQL 编辑：多页签、语法高亮、执行选中或全部、取消执行、查询历史、保存查询。
- 结果处理：虚拟化表格预览、多选、整列复制、CSV / Excel 后台导出、大结果加密临时文件。
- 单表编辑：对带完整主键的单表查询结果做单元格修改，按主键 + 原值校验，冲突回滚。
- 安全防护：危险 SQL 静态检查、写操作确认、无 `WHERE` 更新高危提示、事务提交/回滚。
- 辅助工具：时间戳 / 时区转换、DDL 查看复制、连接测试、日志与操作审计。

## 下载

发行文件放在 [Releases](https://github.com/1312989728/DBQueryTool/releases) 页面，不放入 Git 源码仓库。当前源码和绿色版为 **1.2.7**。应用源码流程已通过本机 MySQL 8.0.46 实库验收，打包 EXE 已做启动/退出检查；不等同于所有生产数据库均已验收。

| 方式 | 文件 | 大小 | 适合谁 |
| --- | --- | --- | --- |
| **免安装版（最新修订）** | `DBQueryTool_1.2.7.zip` | 约 57 MB | 推荐；完整包含通过验收的 1.2.7 程序文件 |
| **源码** | `DBQueryTool-main.zip` / `git clone` | — | 需要审计、二次开发或自行构建 |

> 本次不发布 1.2.7 安装器。仓库中的 1.2.5 安装器保留在 [历史发布](https://github.com/1312989728/DBQueryTool/releases/tag/v1.2.5)，并不包含后续修复。绿色版 EXE 未签名；下载后请核对 SHA-256。

### 方式 B：免安装版（绿色版）

1. 从 [1.2.7 发布](https://github.com/1312989728/DBQueryTool/releases/latest) 下载 `DBQueryTool_1.2.7.zip`。
2. **把压缩包完整解压到一个新目录**，例如 `D:\Tools\DBQueryTool_1.2.7`。不要在压缩包里直接双击运行。
3. 进入解压后的 `DBQueryTool_1.2.7` 文件夹，双击 `DBQueryTool_1.2.7.exe`。
4. 首次运行会在 EXE 同级自动创建 `data\` 目录，保存连接配置、已保存查询和日志。

注意：

- **不能只复制 EXE**。程序依赖同目录下的 DLL、Qt 插件、`dmssl\`、`libcrypto-3-x64.dll` 等文件，必须分发/移动**整个文件夹**。
- 不建议放在 `C:\Program Files` 等需要管理员写入的目录；放在 `D:\Tools\...`、U 盘或用户目录更合适。
- 升级时不要覆盖旧目录：解压新版本到新目录，退出旧版本后把旧目录的 `data\` 复制过去。

### 方式 C：源码运行与自行构建

环境要求：**Windows 10/11 x64**、**Python 3.11 x64**、PowerShell 5.1。构建安装包还需要 Inno Setup 6。

```powershell
git clone https://github.com/1312989728/DBQueryTool.git
cd DBQueryTool\src

py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt

# 直接运行源码
.\.venv\Scripts\python.exe main.py
```

打包 Windows 目录版：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build-lock.txt
.\build.ps1 -Python .\.venv\Scripts\python.exe
```

`build.ps1` 会先跑自动化测试和依赖审计，再用 PyInstaller 生成同级 `..\DBQueryTool` 目录。完整构建、签名和验收步骤见 [`src/BUILD.md`](src/BUILD.md)。

## 校验文件

发布页每个文件都可用 SHA-256 核对：

```text
C334CD45F77AE5750CD9783BA24713A3FF4D2A6B991C027BCC9AC7AB80C17EE6  DBQueryTool_1.2.5_Setup_x64.exe
B0D2FD49B0E1C7D810D9F62A29A909EE8DA95AA18A964B471F568867D1D67CDA  DBQueryTool_1.2.5.zip
1DC73539A6C4518159F02AD493924813606FCFA93DD3C852E924CBFAD0A9783E  DBQueryTool_1.2.7\DBQueryTool_1.2.7.exe
23306881B0938FA582461FC3E263EA993E5868B5213A667213C2EB5F659DC0A5  DBQueryTool_1.2.7.zip
```

PowerShell 校验：

```powershell
Get-FileHash .\DBQueryTool_1.2.7.zip -Algorithm SHA256
```

1.2.7 公开验证范围与限制见 [`src/docs/verification/1.2.7/README.md`](src/docs/verification/1.2.7/README.md)。发布 ZIP 仅带空配置模板，不附运行日志或连接密码；本机清理清单、配置指纹及原始验收 JSON 不上传 GitHub。

## 数据、安全与备份

- 连接密码使用 **Windows DPAPI（当前用户）** 加密，保存在 `data\connections.json`；换电脑或换 Windows 用户后需要重新输入密码。
- `data\` 下还有 `saved_queries.json`、`logs\application.log`、`logs\audit.jsonl`、`logs\crash.log`。
- 审计日志不记录 SQL 原文，只记录语句类型和 SHA-256 指纹；应用日志会对常见密码字段脱敏。
- 大查询结果落盘时使用进程内随机 AES-256-GCM 密钥加密，关闭结果或退出后密钥不落盘。
- **不要把含真实连接配置的 `data\` 目录打包分发**。发布包必须是空配置。
- 备份/迁移：正常退出程序后，复制整个程序目录；恢复时使用同一 Windows 用户启动。

安全基线详见 [`src/SECURITY.md`](src/SECURITY.md)，生产运维（升级、回滚、锁等待、导出可靠性）详见 [`src/OPERATIONS.md`](src/OPERATIONS.md)。

## 系统要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10 / 11 x64（安装包 `MinVersion=10.0`） |
| 运行版 | 无需安装 Python；依赖已随包打包 |
| 源码版 | Python 3.11 x64 |
| SQL Server | Microsoft ODBC Driver 18 或 17 for SQL Server |
| Oracle 旧版 | 与程序同为 x64 的 Oracle Instant Client（Thick 模式） |
| 磁盘 | 安装版约 150 MB；免安装版解压后约 200 MB，另加查询结果临时空间 |
| 权限 | 安装版按当前用户安装，无需管理员；免安装版需对所在目录有写权限 |

## 仓库结构

```text
DBQueryTool/
├─ README.md                  # 本文件：下载、安装、构建说明
├─ SHA256SUMS.txt             # 1.2.5 发行文件校验值
├─ src/                       # 完整源码
│  ├─ main.py                 # 程序入口
│  ├─ config/                 # 应用配置
│  ├─ core/                   # 连接、查询、结果、导出、安全扫描
│  ├─ models/                 # 数据模型
│  ├─ ui/                     # PySide6 界面
│  ├─ tests/                  # 自动化测试（389 项）
│  ├─ tools/                  # 构建、图标、安装脚本、诊断脚本
│  ├─ assets/                 # 图标资源
│  ├─ BUILD.md                # Windows 构建与发布
│  ├─ ARCHITECTURE.md         # 架构与重构边界
│  ├─ OPERATIONS.md           # 生产运维手册
│  ├─ PERFORMANCE.md          # 性能说明
│  ├─ SECURITY.md             # 安全基线
│  └─ CHANGELOG.md            # 完整变更记录
└─ .gitignore
```

## 常见问题

**Q：双击 EXE 没反应或闪退？**
先看 `data\logs\crash.log` 和 `data\logs\application.log`；确认解压完整、没有被杀毒软件隔离 DLL。

**Q：提示缺少 `libcrypto-3-x64.dll` 或达梦报 `-70089 加密模块加载失败`？**
说明免安装包被拆开复制了。请重新完整解压官方 ZIP，确保 `libcrypto-3-x64.dll` 位于 EXE 同级根目录。

**Q：SQL Server 连不上？**
安装 Microsoft ODBC Driver 18/17 for SQL Server（x64），并在连接配置里确认 TLS/证书选项。

**Q：换电脑后连接密码要重输？**
正常。密码由原电脑当前 Windows 用户的 DPAPI 保护，跨机器/跨用户无法解密。

**Q：安装版和免安装版能共存吗？**
可以，但请放在不同目录，避免 `data\` 混用。

**Q：为什么安装包没有数字签名？**
当前 1.2.5 为试用包，未申请代码签名证书；正式对外分发前应按 `src/BUILD.md` 完成 Authenticode 签名并重新校验哈希。

## 版本记录

- 当前版本 **1.2.5**（2026-12-13），完整变更见 [`src/CHANGELOG.md`](src/CHANGELOG.md)。
- 1.2.5 在 Windows 隔离环境通过 389 项自动化测试；PostgreSQL 16.2 完成 8 项真实事务/并发实测；MySQL、SQL Server、Oracle、达梦尚未完成同等生产实测，建议先在预生产环境验证。

## 版权

本仓库用于 DB Query Tool 的源码归档与发行文件分发，未附带开源许可证，默认保留所有权利。如需对外开源或商业分发，请先确认授权与代码签名安排。
