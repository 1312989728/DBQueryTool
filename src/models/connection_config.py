"""数据库连接配置数据类"""

from dataclasses import dataclass, field
@dataclass
class ConnectionConfig:
    """单个数据库连接的配置信息"""

    # 唯一标识
    id: str = ""

    # 连接显示名称
    name: str = ""

    # 数据库类型: mysql / sqlserver / oracle / postgresql / dm（达梦）
    db_type: str = "mysql"

    # 连接参数
    host: str = "localhost"
    port: int = 3306
    user: str = "root"
    encrypted_password: str = ""  # DPAPI/Fernet 保护后的密码（兼容旧配置）
    database: str = ""

    # SQL Server 专用
    instance: str = ""  # 命名实例（可选）
    trust_server_certificate: bool = False

    # Oracle 专用
    oracle_mode: str = "sid"  # sid 或 service_name
    oracle_sid: str = "ORCL"  # SID 或 Service Name 的值
    oracle_thick_mode: bool = False
    oracle_client_dir: str = ""

    # 备注
    notes: str = ""

    # 限定展示的数据库列表（空列表 = 展示全部）
    databases: list[str] = field(default_factory=list)
    sqlserver_driver: str = ""

    def to_dict(self) -> dict:
        """转为可序列化的字典"""
        return {
            "id": self.id,
            "name": self.name,
            "db_type": self.db_type,
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "encrypted_password": self.encrypted_password,
            "database": self.database,
            "instance": self.instance,
            "sqlserver_driver": self.sqlserver_driver,
            "trust_server_certificate": self.trust_server_certificate,
            "oracle_mode": self.oracle_mode,
            "oracle_sid": self.oracle_sid,
            "oracle_thick_mode": self.oracle_thick_mode,
            "oracle_client_dir": self.oracle_client_dir,
            "notes": self.notes,
            "databases": self.databases,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ConnectionConfig":
        """从字典恢复配置"""
        return cls(
            id=data.get("id", ""),
            name=data.get("name", ""),
            db_type=data.get("db_type", "mysql"),
            host=data.get("host", "localhost"),
            port=data.get("port", 3306),
            user=data.get("user", "root"),
            encrypted_password=data.get("encrypted_password", ""),
            database=data.get("database", ""),
            instance=data.get("instance", ""),
            sqlserver_driver=data.get("sqlserver_driver") or "",
            trust_server_certificate=bool(
                data.get(
                    "trust_server_certificate",
                    data.get("db_type") == "sqlserver",
                )
            ),
            oracle_mode=data.get("oracle_mode", "sid"),
            oracle_sid=data.get("oracle_sid", "ORCL"),
            oracle_thick_mode=bool(data.get("oracle_thick_mode", False)),
            oracle_client_dir=data.get("oracle_client_dir", ""),
            notes=data.get("notes", ""),
            databases=data.get("databases", []),
        )
