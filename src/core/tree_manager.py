"""树结构管理器 — 管理文件夹和连接的 CRUD + JSON 持久化"""

import os
from typing import Optional, List, Callable
from models.tree_item import TreeNode
from models.connection_config import ConnectionConfig
from config.app_settings import CONNECTIONS_FILE, MAX_FOLDER_DEPTH
from core.json_storage import atomic_write_json, load_json_with_recovery
from core.crypto_utils import (
    is_legacy_ciphertext,
    migrate_encrypted_password,
    remove_legacy_key,
)


class TreeManager:
    """树结构的数据管理器，负责所有树节点的增删改和持久化"""

    def __init__(self):
        # 根节点（不可见，是所有顶层节点的容器）
        self.root = TreeNode(
            id="__root__",
            type="folder",
            name="__root__",
        )
        self._change_callbacks: List[Callable] = []
        self.load_warning = ""

    # ==================== 持久化 ====================

    def load(self) -> None:
        """从 JSON 文件加载树结构"""
        self.load_warning = ""

        try:
            data, source = load_json_with_recovery(
                CONNECTIONS_FILE,
                {"version": "1.0", "items": []},
                lambda value: (
                    isinstance(value, dict)
                    and isinstance(value.get("items", []), list)
                ),
            )
            if source == "backup":
                self.load_warning = "连接配置损坏，已从备份自动恢复。"
            elif source == "unrecoverable":
                self.load_warning = "连接配置及备份均已损坏，未加载任何连接。"
            items = data.get("items", [])
            self.root.children = [
                TreeNode.from_dict(item, parent=self.root) for item in items
            ]
            if self._migrate_legacy_passwords():
                self.save()
        except (TypeError, ValueError, OSError) as e:
            print(f"[WARNING] 加载连接配置失败: {e}")
            self.load_warning = f"加载连接配置失败：{e}"
            self.root.children = []

    def _iter_connection_configs(self):
        pending = list(self.root.children)
        while pending:
            node = pending.pop()
            if node.is_connection() and node.connection is not None:
                yield node.connection
            pending.extend(node.children)

    def _migrate_legacy_passwords(self) -> bool:
        """Move readable Fernet values to current-user DPAPI protection."""
        changed = False
        for config in self._iter_connection_configs():
            migrated, did_migrate = migrate_encrypted_password(
                config.encrypted_password
            )
            if did_migrate:
                config.encrypted_password = migrated
                changed = True

        has_legacy_password = any(
            is_legacy_ciphertext(config.encrypted_password)
            for config in self._iter_connection_configs()
        )
        if not has_legacy_password:
            remove_legacy_key()
        return changed

    def save(self) -> None:
        """将树结构持久化到 JSON 文件"""
        data = {
            "version": "1.0",
            "items": [child.to_dict() for child in self.root.children],
        }
        atomic_write_json(CONNECTIONS_FILE, data)

    # ==================== 变更通知 ====================

    def on_changed(self, callback: Callable) -> None:
        """注册树结构变更回调"""
        self._change_callbacks.append(callback)

    def _notify_changed(self) -> None:
        """通知所有监听者树结构已变更"""
        self.save()
        for cb in self._change_callbacks:
            try:
                cb()
            except Exception as e:
                print(f"[ERROR] 回调执行失败: {e}")

    # ==================== 查找 ====================

    def find_node(self, node_id: str) -> Optional[TreeNode]:
        """根据 ID 查找节点"""
        return self.root.find_node_by_id(node_id)

    def get_top_level_items(self) -> List[TreeNode]:
        """获取根下的顶层节点列表"""
        return self.root.children

    # ==================== 文件夹操作 ====================

    def add_folder(self, name: str, parent_id: str = "__root__") -> Optional[TreeNode]:
        """在指定父节点下创建文件夹

        Args:
            name: 文件夹名称
            parent_id: 父节点 ID，默认为根节点

        Returns:
            新创建的文件夹节点，失败返回 None
        """
        parent = self.find_node(parent_id)
        if parent is None:
            print(f"[ERROR] 父节点不存在: {parent_id}")
            return None

        if not parent.is_folder():
            print(f"[ERROR] 父节点不是文件夹: {parent_id}")
            return None

        # 检查嵌套深度限制
        current_depth = parent.get_depth()
        if current_depth >= MAX_FOLDER_DEPTH:
            print(f"[ERROR] 已达到最大嵌套层数限制 ({MAX_FOLDER_DEPTH} 层)")
            return None

        new_folder = TreeNode(
            type="folder",
            name=name,
            parent=parent,
        )
        parent.children.append(new_folder)
        self._notify_changed()
        return new_folder

    def add_connection(
        self, config: ConnectionConfig, parent_id: str = "__root__"
    ) -> Optional[TreeNode]:
        """在根节点或指定分组下创建数据库连接。

        Args:
            config: 连接配置
            parent_id: 父分组 ID，默认为根节点

        Returns:
            新创建的连接节点，失败返回 None
        """
        parent = self.find_node(parent_id)
        if parent is None:
            print(f"[ERROR] 父节点不存在: {parent_id}")
            return None

        if not parent.is_folder():
            print(f"[ERROR] 父节点不是分组: {parent_id}")
            return None

        # 连接可直接位于根节点，也可位于任意合法分组下。
        # 加密密码
        if config.encrypted_password:
            # 如果传入的是明文（从对话框来的），需要加密
            pass  # 对话框那边负责加密

        new_node = TreeNode(
            id=config.id,
            type="connection",
            name=config.name,
            connection=config,
            parent=parent,
        )
        parent.children.append(new_node)
        self._notify_changed()
        return new_node

    def rename_node(self, node_id: str, new_name: str) -> bool:
        """重命名节点

        Args:
            node_id: 节点 ID
            new_name: 新名称

        Returns:
            是否成功
        """
        node = self.find_node(node_id)
        if node is None:
            return False
        node.name = new_name
        # 如果是连接节点，同步更新连接配置中的名称
        if node.is_connection() and node.connection:
            node.connection.name = new_name
        self._notify_changed()
        return True

    def delete_node(self, node_id: str) -> bool:
        """删除节点（递归删除子节点）"""
        node = self.find_node(node_id)
        if node is None or node.parent is None:
            return False

        if node.parent.remove_child(node_id):
            # 断开该节点及其所有子节点的数据库连接（如果有的话）
            self._notify_changed()
            return True
        return False

    def move_node(self, node_id: str, new_parent_id: str) -> bool:
        """将节点移动到另一个文件夹下

        Args:
            node_id: 要移动的节点 ID
            new_parent_id: 新父节点 ID

        Returns:
            是否成功
        """
        node = self.find_node(node_id)
        new_parent = self.find_node(new_parent_id)

        if node is None or new_parent is None:
            return False
        if not new_parent.is_folder():
            return False
        if node.parent is None:
            return False

        # 防止循环引用：不能把节点移到它自己的子节点下
        if new_parent.find_node_by_id(node_id) is not None:
            return False

        # 检查深度限制
        if node.is_folder():
            # 计算在新位置下最深子节点的深度
            new_depth = new_parent.get_depth() + 1
            if new_depth > MAX_FOLDER_DEPTH:
                return False

        # 从旧父节点移除
        node.parent.remove_child(node_id)
        # 添加到新父节点
        node.parent = new_parent
        new_parent.children.append(node)
        self._notify_changed()
        return True

    def update_connection(self, config: ConnectionConfig) -> bool:
        """更新连接配置

        Args:
            config: 更新后的连接配置

        Returns:
            是否成功
        """
        node = self.find_node(config.id)
        if node is None or not node.is_connection():
            return False
        node.connection = config
        node.name = config.name
        self._notify_changed()
        return True

    def check_folder_depth(self, parent_id: str) -> int:
        """检查指定父节点下新建文件夹后的深度，返回剩余可嵌套层数"""
        parent = self.find_node(parent_id)
        if parent is None:
            return -1
        current_depth = parent.get_depth() + 1  # 新文件夹的深度
        remaining = MAX_FOLDER_DEPTH - current_depth
        return max(0, remaining)

    # ==================== 浏览型节点（不持久化） ====================

    def add_browsable_child(
        self,
        parent: TreeNode,
        type_: str,
        name: str,
        meta: Optional[dict] = None,
    ) -> TreeNode:
        """在 parent 下创建浏览型子节点（库/表/视图等），不触发持久化

        Args:
            parent: 父节点（必须是已存在的 TreeNode 实例）
            type_: 节点类型（database / tables_folder / views_folder / table / view / column）
            name: 显示名称
            meta: 运行时元数据（如 database、table 名）

        Returns:
            新创建的节点
        """
        new_node = TreeNode(
            type=type_,
            name=name,
            parent=parent,
            meta=meta or {},
        )
        parent.children.append(new_node)
        return new_node

    def clear_browsable_children(self, node: TreeNode) -> None:
        """清空指定节点下所有浏览型子节点（不触发持久化）"""
        node.children = [
            child for child in node.children
            if child.type in ("folder", "connection")
        ]

    def is_browsable_loaded(self, node: TreeNode) -> bool:
        """浏览型节点是否已懒加载过子节点"""
        # 任何类型的节点，只要有子节点就视为已加载
        return len(node.children) > 0
