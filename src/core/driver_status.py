import sys
from dataclasses import dataclass
from pathlib import Path

from config.app_settings import BASE_DIR, IS_FROZEN
from core.connection_manager import _import_dm_python, _select_sqlserver_driver, sqlserver_drivers


@dataclass(frozen=True)
class DriverStatus:
    name: str
    location: str
    detail: str
    available: bool = True


def missing_dm_files(directory):
    required = (
        f"dmPython.cp{sys.version_info.major}{sys.version_info.minor}-win_amd64.pyd",
        "dmdpi-*.dll", "libcrypto-3-x64.dll", "dmssl/ssleay32.dll",
        "dmssl/libeay32.dll", "dmssl/msvcr100.dll",
    )
    return [pattern for pattern in required if not any(file.is_file() for file in directory.glob(pattern))]


def inspect_driver(database):
    root = Path(BASE_DIR)
    try:
        if database == "mysql":
            import pymysql
            from pymysql import _auth

            location = sys.executable if IS_FROZEN else pymysql.__file__
            ready = _auth._have_cryptography
            detail = ("内置驱动，加密认证组件可用。无需安装 MySQL ODBC。" if ready else
                      "缺少 cryptography，加密认证可能失败。请重新解压完整发布包。")
            return DriverStatus(f"PyMySQL {pymysql.VERSION_STRING}", location, detail, ready)
        if database == "sqlserver":
            import pyodbc

            selected = _select_sqlserver_driver(pyodbc)
            detail = "可选驱动  " + "、".join(sqlserver_drivers(pyodbc))
            return DriverStatus(selected, f"Windows ODBC x64  ·  pyodbc {pyodbc.version}",
                                detail + "\n在连接的高级选项中可指定版本，选择自动可恢复默认。")
        if database == "oracle":
            import oracledb

            mode = "Thin" if oracledb.is_thin_mode() else "Thick"
            return DriverStatus(f"oracledb {oracledb.__version__} · {mode}",
                                str(Path(oracledb.__file__).parent),
                                "旧版数据库可在连接的高级选项中启用 Thick，选择含 oci.dll 的 64 位客户端目录。更换客户端后需重启。")
        if database == "dm":
            if IS_FROZEN:
                missing = missing_dm_files(root)
                if missing:
                    return DriverStatus("dmPython", str(root), "缺少组件  " + "、".join(missing)
                                        + "\n请完整解压发布包后运行「诊断达梦连接.cmd」。", False)
            driver = _import_dm_python()
            return DriverStatus(f"dmPython {driver.version}", driver.__file__,
                                "DPI 和 dmssl 随包提供。遇到加密错误可运行程序目录中的「诊断达梦连接.cmd」。")
        if database == "postgresql":
            import psycopg2

            return DriverStatus(f"psycopg2 {psycopg2.__version__.split()[0]}",
                                str(Path(psycopg2.__file__).parent),
                                f"内置驱动，libpq 版本号 {psycopg2.extensions.libpq_version()}。")
        raise ValueError(database)
    except (ImportError, OSError, RuntimeError, AttributeError) as error:
        if database == "sqlserver":
            return DriverStatus("ODBC x64", "Windows ODBC 驱动程序", str(error), False)
        return DriverStatus("加载失败", str(root), f"{error}\n请检查发布包是否完整。", False)
