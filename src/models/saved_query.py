"""已保存 SQL 查询的数据模型。"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class SavedQuery:
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    name: str = "查询"
    connection_id: str = ""
    database: str = ""
    sql: str = ""
    created_at: str = field(default_factory=_now_text)
    updated_at: str = field(default_factory=_now_text)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "connection_id": self.connection_id,
            "database": self.database,
            "sql": self.sql,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SavedQuery":
        return cls(
            id=data.get("id") or uuid.uuid4().hex,
            name=data.get("name", "查询"),
            connection_id=data.get("connection_id", ""),
            database=data.get("database", ""),
            sql=data.get("sql", ""),
            created_at=data.get("created_at") or _now_text(),
            updated_at=data.get("updated_at") or _now_text(),
        )
