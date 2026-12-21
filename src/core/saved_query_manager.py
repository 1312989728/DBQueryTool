"""已保存 SQL 查询的 JSON 持久化管理。"""

import os
from datetime import datetime

from config.app_settings import SAVED_QUERIES_FILE
from core.json_storage import atomic_write_json, load_json_with_recovery
from models.saved_query import SavedQuery


class SavedQueryManager:
    def __init__(self, file_path: str = SAVED_QUERIES_FILE):
        self.file_path = file_path
        self._queries: list[SavedQuery] = []
        self.load_warning = ""

    def load(self):
        self.load_warning = ""
        try:
            data, source = load_json_with_recovery(
                self.file_path,
                {"version": "1.0", "queries": []},
                lambda value: (
                    isinstance(value, dict)
                    and isinstance(value.get("queries", []), list)
                ),
            )
            if source == "backup":
                self.load_warning = "已保存查询损坏，已从备份自动恢复。"
            elif source == "unrecoverable":
                self.load_warning = "已保存查询及备份均已损坏，未加载任何查询。"
            self._queries = [
                SavedQuery.from_dict(item)
                for item in data.get("queries", [])
                if isinstance(item, dict)
            ]
        except (OSError, ValueError, TypeError):
            self.load_warning = "加载已保存查询失败。"
            self._queries = []

    def save(self):
        os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
        payload = {
            "version": "1.0",
            "queries": [query.to_dict() for query in self._queries],
        }
        atomic_write_json(self.file_path, payload)

    def search_index(self):
        return [(query.connection_id, query.database, query.name, query.id)
                for query in self._queries]

    def list_queries(self, connection_id: str, database: str) -> list[SavedQuery]:
        return sorted(
            [
                query for query in self._queries
                if query.connection_id == connection_id
                and query.database == database
            ],
            key=lambda query: query.name.casefold(),
        )

    def get(self, query_id: str) -> SavedQuery | None:
        return next(
            (query for query in self._queries if query.id == query_id), None
        )

    def find_by_name(
        self, connection_id: str, database: str, name: str
    ) -> SavedQuery | None:
        target = name.strip().casefold()
        return next(
            (
                query for query in self._queries
                if query.connection_id == connection_id
                and query.database == database
                and query.name.casefold() == target
            ),
            None,
        )

    def upsert(
        self,
        name: str,
        connection_id: str,
        database: str,
        sql: str,
        query_id: str = "",
    ) -> SavedQuery:
        query = self.get(query_id) if query_id else None
        now = datetime.now().isoformat(timespec="seconds")
        if query is None:
            query = SavedQuery(
                name=name.strip(),
                connection_id=connection_id,
                database=database,
                sql=sql,
                created_at=now,
                updated_at=now,
            )
            self._queries.append(query)
        else:
            query.name = name.strip()
            query.connection_id = connection_id
            query.database = database
            query.sql = sql
            query.updated_at = now
        self.save()
        return query

    def delete(self, query_id: str) -> bool:
        old_count = len(self._queries)
        self._queries = [query for query in self._queries if query.id != query_id]
        if len(self._queries) == old_count:
            return False
        self.save()
        return True
