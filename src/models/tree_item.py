"""树节点数据模型"""

import uuid
from dataclasses import dataclass, field
from typing import Optional, List, Union
from models.connection_config import ConnectionConfig


# 需要持久化到 JSON 的节点类型；浏览型节点（库/表/视图等）不入库，
# 重启后由用户重新展开连接来重建。
_PERSISTENT_TYPES = {"folder", "connection"}

# 浏览型节点类型（连接展开后从数据库实时拉取，不持久化）
_BROWSABLE_TYPES = {
    "database",        # 数据库 / schema
    "tables_folder",   # 表分组
    "views_folder",    # 视图分组
    "queries_folder",  # 已保存查询分组
    "table",           # 表
    "view",            # 视图
    "saved_query",     # 已保存 SQL 查询
    "column",          # 字段（预留）
}


@dataclass
class TreeNode:
    """树节点 — 可以是文件夹、连接，或浏览型节点（库/表/视图）"""

    # 节点唯一标识
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    # 节点类型
    # 持久型: "folder" / "connection"
    # 浏览型: database / tables_folder / views_folder / queries_folder / table / view / saved_query / column
    type: str = "folder"

    # 显示名称
    name: str = "新建分组"

    # 连接配置（仅当 type == "connection" 时有效）
    connection: Optional[ConnectionConfig] = None

    # 子节点列表（folder / connection / 浏览型节点都可能有子节点）
    children: List["TreeNode"] = field(default_factory=list)

    # 父节点引用（运行时维护，不序列化）
    parent: Optional["TreeNode"] = field(default=None, repr=False)

    # 浏览型节点的运行时元数据（不序列化）
    # 例如: database 节点存 {"database": "mydb"}；table 节点存 {"database": "mydb", "table": "users"}
    meta: dict = field(default_factory=dict, repr=False)

    def is_folder(self) -> bool:
        return self.type == "folder"

    def is_connection(self) -> bool:
        return self.type == "connection"

    def is_browsable(self) -> bool:
        """是否为浏览型节点（库/表/视图等，不持久化）"""
        return self.type in _BROWSABLE_TYPES

    def get_depth(self) -> int:
        """计算当前节点在树中的深度（根层为0）"""
        depth = 0
        node = self
        while node.parent is not None:
            depth += 1
            node = node.parent
        return depth

    def to_dict(self) -> dict:
        """递归转为可序列化的字典（仅持久型节点；浏览型节点不入库）"""
        # 浏览型节点不持久化
        if self.type not in _PERSISTENT_TYPES:
            return {}

        result = {
            "id": self.id,
            "type": self.type,
            "name": self.name,
        }
        if self.type == "connection" and self.connection:
            result["connection"] = self.connection.to_dict()
        if self.type == "folder":
            # 仅序列化持久型子节点，过滤掉浏览型子节点（连接下展开产生的库/表等）
            result["children"] = [
                child.to_dict() for child in self.children
                if child.type in _PERSISTENT_TYPES
            ]
        return result

    @classmethod
    def from_dict(cls, data: dict, parent: Optional["TreeNode"] = None) -> "TreeNode":
        """从字典递归恢复节点"""
        node_type = data.get("type", "folder")
        node = cls(
            id=data.get("id", uuid.uuid4().hex[:8]),
            type=node_type,
            name=data.get("name", ""),
            parent=parent,
        )
        if node_type == "connection" and "connection" in data:
            node.connection = ConnectionConfig.from_dict(data["connection"])
            node.connection.id = node.id  # 保持 id 一致
        if node_type == "folder" and "children" in data:
            node.children = [
                cls.from_dict(child_data, parent=node)
                for child_data in data["children"]
            ]
        return node

    def find_node_by_id(self, node_id: str) -> Optional["TreeNode"]:
        """递归查找指定 ID 的节点"""
        if self.id == node_id:
            return self
        if self.type == "folder":
            for child in self.children:
                found = child.find_node_by_id(node_id)
                if found:
                    return found
        return None

    def remove_child(self, child_id: str) -> bool:
        """从文件夹中移除指定 ID 的子节点"""
        if self.type != "folder":
            return False
        for i, child in enumerate(self.children):
            if child.id == child_id:
                del self.children[i]
                return True
        return False
