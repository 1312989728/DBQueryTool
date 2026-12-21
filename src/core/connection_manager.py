"""数据库连接管理器 — 负责建立、测试、断开数据库连接，以及元数据查询"""

import os
import re
import sys
import threading
import time
import weakref
import uuid
from dataclasses import dataclass
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import quote_plus
from typing import Optional, Callable, Any, List, Tuple
from models.connection_config import ConnectionConfig
from core.crypto_utils import decrypt_password
from core.logging_utils import audit_event
from core.metadata_cache import connection_metadata_key
from core.sql_scanner import (
    block_comment_end, quoted_value, uses_backslash_escapes,
    expand_mysql_executable_comments, mysql_analysis_variants,
    dollar_quote_tag as _dollar_quote_tag,
    is_mysql_hash_comment as _is_mysql_hash_comment,
    is_sql_line_comment as _is_sql_line_comment,
    oracle_quoted_string_end as _oracle_quoted_string_end,
)
from config.app_settings import (
    CONNECTION_TIMEOUT,
    DEFAULT_TABLE_QUERY_LIMIT,
    PREVIEW_ROW_LIMIT,
)


_SQLSERVER_DRIVER_PRIORITY = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "SQL Server Native Client 11.0",
    "SQL Server Native Client 10.0",
    "SQL Native Client",
)
_ORACLE_INIT_LOCK = threading.Lock()
_ORACLE_CLIENT_DIR = None
# 达梦 dmssl 目录的 DLL 搜索路径句柄，需持有到进程退出
_DM_SSL_DLL_HANDLE = None
QUERY_CANCELLED_MESSAGE = "查询已取消"
LOCK_WAIT_SECONDS = 5
_ROLLBACK_UNCONFIRMED = "，无法确认回滚，已停用该连接。请核对数据库，勿直接重试"
_UNSPECIFIED_CELL_VALUE = object()


@dataclass
class QueryExecutionResult:
    columns: list
    rows: list | None
    total_count: int
    affected_rows: int | None
    statement_type: str
    has_result_set: bool
    committed: bool = False
    row_source: Any = None
    # 本次执行实际提交的语句条数；脚本（多条语句）时大于 1
    statement_count: int = 1
    edit_table: str = ""
    edit_table_quoted: bool = False
    edit_columns: list | None = None
    edit_primary_keys: list | None = None
    edit_schema: str | None = None


@dataclass(frozen=True)
class TableDdlResult:
    """建表 SQL 及其获取方式，供 UI 明确展示结果可信度。"""

    ddl: str
    source: str
    status: str


class _QueryCancelled(Exception):
    pass


class _StatementError(Exception):
    """把脚本中第几条语句失败的信息带出来，便于定位。"""

    def __init__(self, position: int, total: int, statement: str, original: Exception):
        self.position = position
        self.total = total
        self.statement = statement
        snippet = re.sub(r"\s+", " ", statement or "").strip()
        if len(snippet) > 80:
            snippet = snippet[:80] + "…"
        if total > 1:
            text = f"第 {position}/{total} 条语句执行失败（{snippet}）: {original}"
        else:
            text = str(original)
        super().__init__(text)


class _ThreadConnectionOwner:
    def __init__(self):
        self.config_keys = {}


# 这些数据库执行 DDL 时会隐式提交，ROLLBACK 撤不掉已经建好的对象。
_AUTOCOMMIT_DDL_DB_TYPES = {"mysql", "oracle", "dm"}
_AUTOCOMMIT_DDL_LABELS = {"mysql": "MySQL", "oracle": "Oracle", "dm": "达梦"}
_DDL_STATEMENT_TYPES = {
    "CREATE", "ALTER", "DROP", "RENAME", "COMMENT",
    "TRUNCATE", "GRANT", "REVOKE",
}


def _ddl_rollback_hint(db_type: str, executed_statements: list[str]) -> str:
    """脚本中途失败时，提示哪些已执行的 DDL 其实撤不回来。"""
    if db_type not in _AUTOCOMMIT_DDL_DB_TYPES:
        return ""
    ddl_count = sum(
        1
        for statement in executed_statements
        if classify_sql_statement(statement, db_type) in _DDL_STATEMENT_TYPES
    )
    if ddl_count == 0:
        return ""
    dialect = _AUTOCOMMIT_DDL_LABELS[db_type]
    return (
        f"⚠️ 注意：{dialect} 执行 DDL 时会隐式提交，前面已执行的 {ddl_count} 条 DDL "
        f"语句不会被回滚，请手工核对数据库状态（例如已建好的表需要手动删除）。"
    )


def _top_level_sql_keywords(sql: str, db_type: str = "", *, groups=None) -> list[str]:
    """Collect outer keywords and optionally the bodies of outer parentheses."""
    sql = expand_mysql_executable_comments(sql, db_type)
    words = []
    index = 0
    depth = 0
    length = len(sql or "")
    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""
        if _is_sql_line_comment(sql, index, db_type):
            index += 2 if sql.startswith("--", index) else 1
            while index < length and sql[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and next_char == "*":
            index = block_comment_end(sql, index, db_type) or length
            continue
        if char == "$":
            tag = _dollar_quote_tag(sql, index)
            if tag:
                end = sql.find(tag, index + len(tag))
                index = length if end < 0 else end + len(tag)
                continue
        if char.casefold() == "q":
            end = _oracle_quoted_string_end(sql, index)
            if end is not None:
                index = end
                continue
        if char in "'\"`" or (char == "[" and db_type in {"", "sqlserver"}):
            index, _ = quoted_value(
                sql, index, backslash_escapes=uses_backslash_escapes(sql, index, db_type)
            )
            continue
        if char == "(":
            if depth == 0:
                group_start = index + 1
            depth += 1
            index += 1
            continue
        if char == ")":
            if depth == 1 and groups is not None:
                groups.append(sql[group_start:index])
            depth = max(0, depth - 1)
            index += 1
            continue
        if depth == 0 and (char.isalpha() or char == "_"):
            start = index
            index += 1
            while index < length and (sql[index].isalnum() or sql[index] in "_$"):
                index += 1
            words.append(sql[start:index].upper())
            continue
        index += 1
    return words


def classify_sql_statement(sql: str, db_type: str = "") -> str:
    keywords = _top_level_sql_keywords(sql, db_type)
    return _statement_type(keywords)


def _statement_type(keywords):
    if not keywords:
        return "UNKNOWN"
    if keywords[0] != "WITH":
        return keywords[0]
    for keyword in keywords[1:]:
        if keyword in {"SELECT", "INSERT", "UPDATE", "DELETE", "MERGE"}:
            return keyword
    return "WITH"


def statement_has_where(sql: str, db_type: str = "") -> bool:
    return "WHERE" in _top_level_sql_keywords(sql, db_type)


def _postgres_write_bodies(statement, db_type):
    if db_type != "postgresql" or not re.search(r"\bWITH\b", statement, re.I):
        return
    groups = []
    keywords = _top_level_sql_keywords(statement, db_type, groups=groups)
    if keywords[:1] != ["WITH"]:
        return
    for body in groups:
        if classify_sql_statement(body, db_type) in {"DELETE", "UPDATE", "INSERT", "MERGE"}:
            yield body


def get_transaction_confirmation_statements(
    sql: str, db_type: str = ""
) -> list[tuple[int, str, str, str]]:
    """返回脚本中需要确认的写语句及其高风险标记。"""
    confirmations = {}
    for variant in mysql_analysis_variants(sql, db_type):
        for position, statement in enumerate(split_sql_statements(variant, db_type=db_type), 1):
            for item in _statement_confirmations(statement, db_type):
                _, kind, text, risk = item
                key = (position, kind)
                previous = confirmations.get(key)
                if previous is None or (risk and not previous[3]):
                    confirmations[key] = (position, kind, text, risk)
    return list(confirmations.values())


def _statement_confirmations(sql: str, db_type: str):
    confirmation_types = {"INSERT", "UPDATE", "DELETE", "MERGE"}
    statements = split_sql_statements(sql, db_type=db_type)
    confirmations = []
    for position, statement in enumerate(statements, 1):
        for body in _postgres_write_bodies(statement, db_type):
            confirmations.extend(_statement_confirmations(body, db_type))
        keywords = _top_level_sql_keywords(statement, db_type)
        statement_type = _statement_type(keywords)
        if statement_type in confirmation_types:
            risk_reason = (
                "missing_where"
                if statement_type in {"UPDATE", "DELETE"}
                and not statement_has_where(statement, db_type)
                else "tautological_where"
                if statement_type == "UPDATE"
                and _filter_has_obvious_tautology(statement, db_type)
                else ""
            )
            confirmations.append(
                (position, statement_type, statement, risk_reason)
            )
        elif (
            statement_type in {"CALL", "EXEC", "EXECUTE"}
            or (db_type == "postgresql" and statement_type == "DO")
            or (
                db_type in {"oracle", "dm"}
                and statement_type in {"BEGIN", "DECLARE"}
            )
        ):
            confirmations.append(
                (position, "PROCEDURAL", statement, "opaque_procedural_block")
            )
        elif statement_type == "DROP" and not _single_statement_error(
            statement, db_type
        ):
            confirmations.append(
                (position, "DROP", statement, "destructive_ddl")
            )
        elif statement_type in {"COPY", "LOAD", "BULK"}:
            confirmations.append(
                (position, "EXTERNAL_DATA", statement, "external_data_access")
            )
        elif statement_type in {"GRANT", "REVOKE"} or (
            statement_type in {"ALTER", "CREATE"}
            and len(keywords) > 1 and keywords[1] in {"USER", "ROLE", "LOGIN"}
        ):
            confirmations.append(
                (position, "PRIVILEGE", statement, "privilege_change")
            )
        elif statement_type in {"ALTER", "CREATE", "RENAME"}:
            confirmations.append((position, "DDL", statement, "schema_change"))
    return confirmations


def _plsql_block_end(sql: str, start: int, db_type: str) -> tuple[int, int]:
    """Return the outer END semicolon and next script position for a PL/SQL block."""
    tokens: list[tuple[str, str, int]] = []
    index = start
    length = len(sql)
    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""
        if _is_sql_line_comment(sql, index, db_type):
            index += 2 if sql.startswith("--", index) else 1
            while index < length and sql[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and next_char == "*":
            index = block_comment_end(sql, index, db_type) or length
            continue
        if char.casefold() == "q":
            end = _oracle_quoted_string_end(sql, index)
            if end is not None:
                index = end
                continue
        if char == "$":
            tag = _dollar_quote_tag(sql, index)
            if tag:
                end = sql.find(tag, index + len(tag))
                index = length if end < 0 else end + len(tag)
                continue
        if char in "'\"`[":
            index, _ = quoted_value(
                sql, index, backslash_escapes=uses_backslash_escapes(sql, index, db_type)
            )
            continue
        if char.isalpha() or char == "_":
            token_start = index
            index += 1
            while index < length and (sql[index].isalnum() or sql[index] in "_$#"):
                index += 1
            tokens.append(("word", sql[token_start:index].upper(), token_start))
            continue
        if char == ";":
            tokens.append(("semicolon", char, index))
        index += 1

    block_depth = 0
    case_depth = 0
    token_index = 0
    while token_index < len(tokens):
        kind, value, _ = tokens[token_index]
        if kind != "word":
            token_index += 1
            continue
        next_token = tokens[token_index + 1] if token_index + 1 < len(tokens) else None
        if value == "BEGIN":
            block_depth += 1
        elif value == "CASE":
            previous_token = tokens[token_index - 1] if token_index else None
            if not previous_token or previous_token[1] != "END":
                case_depth += 1
        elif value == "END":
            if next_token and next_token[0] == "word" and next_token[1] in {
                "IF", "LOOP"
            }:
                token_index += 2
                continue
            if next_token and next_token[0] == "word" and next_token[1] == "CASE":
                case_depth = max(0, case_depth - 1)
                token_index += 2
                continue
            if case_depth:
                case_depth -= 1
            else:
                block_depth -= 1
                if block_depth <= 0:
                    for closing_token in tokens[token_index + 1:]:
                        if closing_token[0] == "semicolon":
                            end = closing_token[2]
                            resume = end + 1
                            cursor = resume
                            while cursor < length and sql[cursor].isspace():
                                cursor += 1
                            if (
                                cursor < length
                                and sql[cursor] == "/"
                                and (cursor == 0 or sql[cursor - 1] in "\r\n")
                                and (
                                    cursor + 1 == length
                                    or sql[cursor + 1].isspace()
                                )
                            ):
                                line_end = sql.find("\n", cursor)
                                resume = length if line_end < 0 else line_end + 1
                            return end, resume
                    return length, length
        token_index += 1
    return length, length


def split_sql_statements(
    sql: str, keep_block_body: bool = True, db_type: str = ""
) -> list[str]:
    """按顶层分号把 SQL 脚本拆成单条语句。

    拆分时忽略注释、字符串字面量、引号标识符、括号内部以及 $$/$tag$ 块中的分号，
    所以 `SELECT ';'`、`CHECK (x IN ('a;b'))`、`PRIMARY KEY ("ID")` 都不会被误拆；
    MySQL 模式同时识别 `#` 行注释。只由空白或注释组成的片段会被丢弃。

    keep_block_body=True 时，若脚本首关键字为 BEGIN/DECLARE（Oracle/达梦的
    PL/SQL 匿名块），整体作为一条语句返回，避免把块内分号当成语句边界。
    """
    text = sql or ""
    if not text.strip():
        return []

    statements: list[str] = []
    start = 0
    index = 0
    depth = 0
    has_code = False
    length = len(text)
    while index < length:
        char = text[index]
        next_char = text[index + 1] if index + 1 < length else ""
        if _is_sql_line_comment(text, index, db_type):
            index += 2 if text.startswith("--", index) else 1
            while index < length and text[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and next_char == "*":
            if db_type == "mysql" and text.startswith(("/*!", "/*M!"), index):
                has_code = True
            index = block_comment_end(text, index, db_type) or length
            continue
        if (
            keep_block_body
            and db_type in {"", "oracle", "dm"}
            and not has_code
            and (char.isalpha() or char == "_")
        ):
            word_end = index + 1
            while word_end < length and (
                text[word_end].isalnum() or text[word_end] in "_$#"
            ):
                word_end += 1
            if text[index:word_end].upper() in {"BEGIN", "DECLARE"}:
                block_end, resume = _plsql_block_end(text, index, db_type)
                statement_end = (
                    block_end + 1
                    if block_end < length and text[block_end] == ";"
                    else block_end
                )
                if text[start:statement_end].strip():
                    statements.append(text[start:statement_end])
                start = resume
                index = resume
                has_code = False
                continue
        if char == "$":
            tag = _dollar_quote_tag(text, index)
            if tag:
                end = text.find(tag, index + len(tag))
                index = length if end < 0 else end + len(tag)
                has_code = True
                continue
        if char.casefold() == "q":
            end = _oracle_quoted_string_end(text, index)
            if end is not None:
                index = end
                has_code = True
                continue
        if char in "'\"`[":
            index, _ = quoted_value(
                text, index, backslash_escapes=uses_backslash_escapes(text, index, db_type)
            )
            has_code = True
            continue
        if char == "(":
            depth += 1
            has_code = True
        elif char == ")":
            depth = max(0, depth - 1)
            has_code = True
        elif char == ";" and depth == 0:
            if has_code:
                statements.append(text[start:index])
            start = index + 1
            has_code = False
        elif not char.isspace():
            has_code = True
        index += 1
    if has_code:
        statements.append(text[start:])
    return [piece.strip() for piece in statements if piece.strip()]


def _strip_sql_comments(sql: str, db_type: str = "") -> str:
    sql = expand_mysql_executable_comments(sql, db_type)
    output = []
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        if _is_sql_line_comment(sql, index, db_type):
            output.append(" ")
            index += 2 if sql.startswith("--", index) else 1
            while index < length and sql[index] not in "\r\n":
                index += 1
            continue
        if sql.startswith("/*", index):
            output.append(" ")
            index = block_comment_end(sql, index, db_type) or length
            continue
        if char.casefold() == "q":
            end = _oracle_quoted_string_end(sql, index)
            if end is not None:
                output.append(sql[index:end])
                index = end
                continue
        if char == "$":
            tag = _dollar_quote_tag(sql, index)
            if tag:
                closing = sql.find(tag, index + len(tag))
                end = length if closing < 0 else closing + len(tag)
                output.append(sql[index:end])
                index = end
                continue
        if char in "'\"`[":
            end, _ = quoted_value(
                sql, index, backslash_escapes=uses_backslash_escapes(sql, index, db_type)
            )
            output.append(sql[index:end])
            index = end
            continue
        output.append(char)
        index += 1
    return "".join(output)


def _filter_has_obvious_tautology(sql: str, db_type: str = "") -> bool:
    cleaned = _strip_sql_comments(sql, db_type)
    match = re.search(r"\bWHERE\b(.*)$", cleaned, flags=re.I | re.S)
    if not match:
        return False
    clause = re.split(
        r"\b(?:RETURNING|ORDER\s+BY|LIMIT)\b",
        match.group(1),
        maxsplit=1,
        flags=re.I,
    )[0]
    compact = re.sub(r"\s+", "", clause).rstrip(";")
    while compact.startswith("(") and compact.endswith(")"):
        compact = compact[1:-1]
    def is_always_true(expression: str) -> bool:
        expression = expression.strip()
        while expression.startswith("(") and expression.endswith(")"):
            expression = expression[1:-1].strip()
        upper = expression.upper()
        if upper in {"TRUE", "1=1", "0=0", "'1'='1'", "'A'='A'"}:
            return True
        numeric_literal = re.fullmatch(
            r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
            expression,
        )
        if numeric_literal:
            return Decimal(expression) != 0
        numeric = re.fullmatch(
            r"(-?\d+(?:\.\d+)?)(=|<>|!=|<=|>=|<|>)(-?\d+(?:\.\d+)?)",
            expression,
        )
        if numeric:
            left = float(numeric.group(1))
            right = float(numeric.group(3))
            operator = numeric.group(2)
            comparisons = {
                "=": left == right,
                "<>": left != right,
                "!=": left != right,
                "<=": left <= right,
                ">=": left >= right,
                "<": left < right,
                ">": left > right,
            }
            return comparisons[operator]
        quoted = re.fullmatch(r"(['\"])(.*?)\1=\1\2\1", expression)
        if quoted:
            return True
        same_identifier = re.fullmatch(
            r"([A-Z_][A-Z0-9_$.]*)=\1", upper
        )
        if same_identifier:
            return True
        return bool(re.fullmatch(r"[A-Z_][A-Z0-9_$.]*LIKE['\"]%['\"]", upper))

    if is_always_true(compact):
        return True
    # A true OR branch makes the complete filter true for every row.
    return any(
        is_always_true(re.sub(r"\s+", "", part))
        for part in re.split(r"(?i)\bOR\b", clause)
    )


def _single_statement_error(statement: str, db_type: str = "") -> str:
    """返回单条语句被禁止的原因；空串表示允许执行。"""
    keywords = _top_level_sql_keywords(statement, db_type)
    statement_type = _statement_type(keywords)
    for body in _postgres_write_bodies(statement, db_type):
        reason = _single_statement_error(body, db_type)
        if reason:
            return f"WITH 子句中{reason}"
    if statement_type == "LOCK" or keywords[:2] == ["FLUSH", "TABLES"]:
        return "此查询窗口不支持显式锁表。"
    if db_type == "mysql" and statement_type == "SET" and "AUTOCOMMIT" in keywords:
        return "查询窗口统一管理事务，不能更改自动提交设置。"
    if db_type in {"mysql", "postgresql"} and re.search(
        r"\b(?:get_lock|pg_(?:try_)?advisory_lock(?:_shared)?)\b", statement, re.I
    ):
        pending = [statement]
        while pending:
            words = _top_level_sql_keywords(pending.pop(), db_type, groups=pending)
            if any(word in {
                "GET_LOCK", "PG_ADVISORY_LOCK", "PG_TRY_ADVISORY_LOCK",
                "PG_ADVISORY_LOCK_SHARED", "PG_TRY_ADVISORY_LOCK_SHARED",
            } for word in words):
                return "不支持获取提交后仍可能持有的会话锁。"
    if statement_type == "DELETE":
        if not statement_has_where(statement, db_type):
            return "DELETE 必须包含有效的 WHERE 筛选条件，不能删除整表数据。"
        if _filter_has_obvious_tautology(statement, db_type):
            return "DELETE 的 WHERE 条件恒为真，可能删除整表数据。"

    if statement_type == "TRUNCATE":
        return "不允许使用 TRUNCATE 删除整表数据。"

    if statement_type == "DROP" and len(keywords) > 1:
        object_type = keywords[1]
        if object_type in {"TABLE", "DATABASE", "SCHEMA", "USER", "TABLESPACE"}:
            labels = {
                "TABLE": "表",
                "DATABASE": "数据库",
                "SCHEMA": "数据库架构",
                "USER": "Oracle 用户/Schema",
                "TABLESPACE": "Oracle 表空间",
            }
            return f"不允许删除{labels[object_type]}。"
    return ""


def validate_sql_safety(sql: str, db_type: str = "") -> tuple[bool, str]:
    """在数据库执行边界统一拦截危险操作。

    支持一次粘贴多条语句（脚本），但会逐条校验：任一条命中禁止规则，
    整个脚本都会被拒绝，且提示里会指明是第几条。
    """
    has_statements = False
    for variant in mysql_analysis_variants(sql, db_type):
        statements = split_sql_statements(variant, db_type=db_type)
        has_statements |= bool(statements)
        total = len(statements)
        for position, statement in enumerate(statements, 1):
            reason = _single_statement_error(statement, db_type)
            if reason:
                where = f"第 {position}/{total} 条语句：" if total > 1 else ""
                return False, f"已禁止执行：{where}{reason}"
    if not has_statements:
        return False, "已禁止执行：没有可执行的 SQL 语句。"
    return True, ""


def _discard_connection(conn) -> None:
    with ConnectionManager._connections_guard:
        for key, cached in list(ConnectionManager._active_connections.items()):
            if cached is conn:
                del ConnectionManager._active_connections[key]
    try:
        conn.close()
    except Exception:
        pass


def _commit_transaction(conn) -> str:
    try:
        conn.commit()
    except Exception as exc:
        _discard_connection(conn)
        return f"提交结果未知，已停用该连接。请先核对数据库，勿直接重试。驱动错误：{exc}"
    return ""


def _rollback_status(conn) -> str:
    if conn is None:
        return ""
    try:
        conn.rollback()
        return "，当前事务已回滚"
    except Exception:
        _discard_connection(conn)
        return _ROLLBACK_UNCONFIRMED


def _finish_read_transaction(conn) -> None:
    """清理只读操作开启的事务，避免缓存会话长期空闲在事务中。"""
    _rollback_status(conn)


def sqlserver_drivers(pyodbc_module=None) -> list[str]:
    try:
        if pyodbc_module is None:
            import pyodbc as pyodbc_module
        installed = [str(name).strip() for name in pyodbc_module.drivers()]
    except Exception as exc:
        raise RuntimeError(f"无法读取本机 ODBC 驱动列表：{exc}") from exc
    drivers = {name.casefold(): name for name in installed if name.casefold() != "sql server"
               and ("sql server" in name.casefold() or "sql native client" in name.casefold())}
    ordered = [drivers.pop(name.casefold()) for name in _SQLSERVER_DRIVER_PRIORITY
               if name.casefold() in drivers]
    return ordered + list(drivers.values())


def _select_sqlserver_driver(pyodbc_module, preferred="") -> str:
    drivers = sqlserver_drivers(pyodbc_module)
    if preferred:
        for driver in drivers:
            if driver.casefold() == preferred.casefold():
                return driver
        raise RuntimeError(
            f"指定的 64 位驱动不可用：{preferred}。请安装对应版本，"
            "或在连接的高级选项中重新选择 ODBC 驱动。"
        )
    if drivers:
        return drivers[0]
    raise RuntimeError(
        "未检测到可用的 64 位 SQL Server ODBC 驱动。系统自带的旧版 SQL Server 驱动"
        "无法确保加密与证书验证。请安装 Microsoft ODBC Driver 17 或 18 (x64)。"
    )


def _odbc_value(value) -> str:
    """用 ODBC 花括号转义连接参数，兼容密码中的分号。"""
    return "{" + str(value).replace("}", "}}") + "}"


def _build_sqlserver_connection_string(
    config: ConnectionConfig, password: str, pyodbc_module
) -> tuple[str, str]:
    driver = _select_sqlserver_driver(pyodbc_module, config.sqlserver_driver)
    server = (
        f"{config.host}\\{config.instance}"
        if config.instance
        else f"{config.host},{config.port}"
    )
    parts = [
        f"DRIVER={_odbc_value(driver)}",
        f"SERVER={_odbc_value(server)}",
        f"DATABASE={_odbc_value(config.database or 'master')}",
        f"UID={_odbc_value(config.user)}",
        f"PWD={_odbc_value(password)}",
    ]
    parts.extend((
        "Encrypt=yes",
        "TrustServerCertificate="
        + ("yes" if config.trust_server_certificate else "no"),
    ))
    return ";".join(parts) + ";", driver


def _register_dm_ssl_dll_dir() -> None:
    """把发布包里的 ``dmssl`` 目录加入 DLL 搜索路径（兜底，实测对本问题无效）。

    ``dmssl\\ssleay32.dll`` 的导入表里有精确文件名的 ``libcrypto-3-x64.dll``，
    该依赖只按名字查找；wheel 只带 ``libeay32.dll``（OpenSSL 1.0），PyInstaller
    另行收进的又是 psycopg2 的哈希后缀版，按名找不到时连接报
    ``-70089 加密模块加载失败``。

    **真正的解决办法是「发布包根目录下存在 libcrypto-3-x64.dll」**，由
    ``build.ps1`` 保证。剥离 ``PATH`` 后实测（每项独立进程）：

    * ``cwd`` 为发布目录 → 连接成功（根目录副本被命中）；
    * ``cwd`` 为其它目录 → ``-70089``，此时 ``os.add_dll_directory`` 注册
      ``dmssl`` / 发布根目录 / 两者都注册，**全部仍然 -70089**；
    * 改用 ``SetDllDirectoryW(发布目录)`` → 连接成功。

    也就是说这条依赖链走的是传统搜索顺序（应用目录 → 系统目录 → 当前目录 →
    ``PATH``），``add_dll_directory`` 的用户目录对它不生效。冻结后 exe 所在目录
    就是应用目录，因此根目录副本必然被命中——这也是本问题在打包后能成立的原因。

    保留本函数仅为将来驱动更换加载方式时留一条路径，**不要依赖它解决 -70089**。
    仅 Windows 生效；非 Windows 或旧解释器上静默跳过。
    """
    if os.name != "nt":
        return
    add_dll_directory = getattr(os, "add_dll_directory", None)
    if add_dll_directory is None:  # Python < 3.8
        return
    base_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(
        sys, "frozen", False
    ) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ssl_dir = os.path.join(base_dir, "dmssl")
    if not os.path.isdir(ssl_dir):
        return
    global _DM_SSL_DLL_HANDLE
    if _DM_SSL_DLL_HANDLE is not None:
        return
    try:
        # 句柄必须持有到进程结束，否则目录会被移出搜索路径
        _DM_SSL_DLL_HANDLE = add_dll_directory(ssl_dir)
    except OSError:
        pass


def _import_dm_python():
    """导入达梦 Python 驱动，缺失时给出可操作的安装提示。"""
    try:
        import dmPython
    except ImportError as exc:
        raise RuntimeError(
            "未安装达梦 Python 驱动 dmPython。\n"
            "请执行 pip install dmPython 后重启应用；"
            "使用打包版时请确认发布包中的达梦驱动文件完整。\n"
            f"原始错误：{exc}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            "达梦驱动已安装但运行库加载失败，通常表示驱动文件不完整或"
            f"位数不匹配（需与 Python 同为 64 位）。\n原始错误：{exc}"
        ) from exc
    _register_dm_ssl_dll_dir()
    return dmPython


def _to_text(value) -> str:
    """把驱动返回的 CLOB/Lob/bytes 统一转成字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("gb18030", errors="replace")
    # dmPython / 部分驱动会把 CLOB 返回为带 read() 的 Lob 对象
    read = getattr(value, "read", None)
    if callable(read):
        try:
            data = read()
            return _to_text(data)
        except Exception:
            pass
    return str(value)


def _binary_lob_columns(description) -> set[int]:
    """从 DB-API 列描述中识别二进制列，避免把 BLOB 内容误解码为文本。"""
    columns = set()
    for index, column in enumerate(description or ()):
        try:
            type_code = column[1]
        except (IndexError, TypeError):
            continue
        names = [str(type_code)]
        for attribute in ("name", "__name__"):
            name = getattr(type_code, attribute, None)
            if name:
                names.append(str(name))
        normalized = " ".join(names).upper()
        if any(
            marker in normalized
            for marker in ("BLOB", "BINARY", "BYTEA", "LONG RAW", "IMAGE")
        ):
            columns.add(index)
    return columns


def _coerce_row_values(row, binary_lob_columns=()) -> list:
    """读取 LOB 句柄；文本 LOB 解码，二进制 LOB 保留字节内容。

    dmPython（以及 oracledb 的部分配置）对 CLOB/BLOB 列返回的是带 read()
    的 Lob 对象。这类对象一旦离开游标就失效，界面和导出只能拿到对象地址，
    所以取到行的第一时间就摊平成稳定的 Python 值。
    """
    values = list(row)
    for index, value in enumerate(values):
        if value is None or isinstance(value, (bool, int, float, str, bytes)):
            continue
        reader = getattr(value, "read", None)
        if not callable(reader):
            continue
        try:
            content = reader()
        except Exception:
            continue
        if index in binary_lob_columns and isinstance(
            content, (bytes, bytearray, memoryview)
        ):
            values[index] = bytes(content)
            continue
        if isinstance(content, (bytes, bytearray)):
            try:
                content = bytes(content).decode("utf-8")
            except UnicodeDecodeError:
                content = bytes(content).decode("gb18030", errors="replace")
        if content is not None:
            values[index] = content
    return values


def _format_connection_error(config: ConnectionConfig, error: Exception) -> str:
    """将常见驱动原始错误转换为可操作的中文提示。"""
    message = str(error)
    if config.db_type == "mysql":
        code = error.args[0] if error.args and isinstance(error.args[0], int) else None
        hint = {
            1045: "MySQL 拒绝登录，请核对账号、密码和允许登录的来源主机。",
            1049: "默认数据库不存在，请核对数据库名或留空后重试。",
            1251: "服务器要求的认证方式与客户端不兼容，请核对账号认证插件。",
            2003: "未能连接 MySQL 服务，请核对主机、端口和网络可达性。",
            2026: "TLS 握手失败，请核对服务器证书和 TLS 配置。",
            2059: "无法加载 MySQL 认证插件，请核对服务器要求的认证方式。",
            2061: "MySQL 认证失败，请核对账号认证插件和安全连接要求。",
            3159: "服务器要求安全连接，请核对 MySQL 的 TLS 配置。",
        }.get(code)
        if hint:
            return f"{hint}\n\n原始错误：{message}"
    if config.db_type == "dm":
        if "未安装达梦 Python 驱动" in message or "dmPython" in message:
            return message
        if "-70028" in message or "SOCKET" in message.upper():
            return (
                "无法与达梦数据库建立网络连接。\n\n"
                f"请确认：1) 数据库服务已启动；2) 主机地址与端口"
                f"（默认 5236）正确；3) 防火墙/网络策略已放通。\n"
                f"当前配置：{config.host}:{config.port}\n\n"
                f"原始错误：{message}"
            )
        if "-70089" in message or "加密模块" in message:
            return (
                "达梦驱动加密模块加载失败。\n\n"
                "请确认发布包完整：根目录需要有 dmPython 的 dmdpi*.dll 等运行库、"
                "dmssl 目录，以及一份精确命名的 libcrypto-3-x64.dll。\n"
                "可运行发布包里的「诊断达梦连接.cmd」逐项检查并查看具体缺失项。\n\n"
                f"原始错误：{message}"
            )
        return f"连接失败: {message}"
    if config.db_type == "oracle" and "DPY-3010" in message:
        return (
            "Oracle 服务器版本不受 Thin 模式支持。\n\n"
            "请安装与系统架构匹配的 Oracle Instant Client，然后在"
            "连接的“高级选项”中勾选“使用 Thick 模式”并选择"
            "Instant Client 目录。\n"
            "从 Thin 切换到 Thick 模式后，请保存连接并重启应用再测试。\n\n"
            f"原始错误：{message}"
        )
    if config.db_type == "oracle" and "DPY-2019" in message:
        return (
            "当前进程已启用 Oracle Thin 模式，无法在运行中切换为 "
            "Thick 模式。\n\n请保存当前连接配置，完全退出并重启应用，"
            "然后再测试连接。\n\n"
            f"原始错误：{message}"
        )
    if config.db_type == "oracle" and "DPI-1047" in message:
        return (
            "无法加载 Oracle Instant Client。请确认客户端与应用都为 "
            "64 位，并且所选目录中包含 oci.dll。\n\n"
            f"原始错误：{message}"
        )
    if config.db_type == "oracle" and (
        "DPY-6003" in message or "ORA-12505" in message
    ):
        identifier_type = (
            "Service Name"
            if config.oracle_mode == "service_name"
            else "SID"
        )
        switch_hint = (
            "请确认该 Service Name 已在监听器中注册。"
            if config.oracle_mode == "service_name"
            else "如果管理员提供的是服务名，请在“高级选项”中将连接模式切换为 Service Name。"
        )
        return (
            f"Oracle 监听器已响应，但未注册 {identifier_type} "
            f'“{config.oracle_sid}”。\n\n'
            "这不是 Oracle 驱动缺失。请向数据库管理员确认"
            f"实际的 SID 或 Service Name。{switch_hint}\n\n"
            f"当前配置：{config.host}:{config.port} / "
            f"{identifier_type}={config.oracle_sid}\n"
            f"原始错误：{message}"
        )
    return f"连接失败: {message}"


def _ensure_oracle_client_mode(oracledb_module, config: ConnectionConfig) -> None:
    """在首次 Oracle 连接前按配置启用 Thick 模式。"""
    global _ORACLE_CLIENT_DIR
    if not getattr(config, "oracle_thick_mode", False):
        return
    client_dir = os.path.abspath(
        os.path.expanduser(getattr(config, "oracle_client_dir", "").strip())
    ) if getattr(config, "oracle_client_dir", "").strip() else ""
    if client_dir:
        if not os.path.isdir(client_dir):
            raise RuntimeError(
                f"Oracle Instant Client 目录不存在：{client_dir}"
            )
        if os.name == "nt" and any(ord(char) > 127 for char in client_dir):
            raise RuntimeError(
                "Oracle Instant Client 路径不能包含中文或其他非 ASCII 字符。"
                "请移动到纯英文路径，例如 D:\\Oracle\\instantclient_19_31，"
                "然后重新选择。"
            )
        if os.name == "nt" and not os.path.isfile(
            os.path.join(client_dir, "oci.dll")
        ):
            raise RuntimeError(
                f"所选目录中未找到 oci.dll：{client_dir}"
            )

    with _ORACLE_INIT_LOCK:
        if not oracledb_module.is_thin_mode():
            if client_dir and os.path.normcase(client_dir) != _ORACLE_CLIENT_DIR:
                raise RuntimeError("当前进程已加载其他 Oracle 客户端。请保存配置并重启应用后再连接。")
            return
        try:
            if client_dir:
                oracledb_module.init_oracle_client(lib_dir=client_dir)
            else:
                oracledb_module.init_oracle_client()
            _ORACLE_CLIENT_DIR = os.path.normcase(client_dir)
        except Exception as exc:
            if "DPY-2019" in str(exc):
                raise RuntimeError(
                    "DPY-2019: 当前进程已使用 Thin 模式，"
                    "请保存配置并重启应用后再连接"
                ) from exc
            raise


class ConnectionManager:
    """数据库连接管理，支持 MySQL、SQL Server、Oracle、PostgreSQL"""

    # 保存活跃连接 {(connection_id, thread_owner_ref): connection_object}
    _active_connections: dict = {}
    _thread_state = threading.local()
    _connections_guard = threading.RLock()
    _persistent_thread_owners: dict = {}
    _connection_generations: dict = {}

    # DB-API 连接通常不支持跨线程并发使用。同一连接的探活、切库和查询必须串行。
    _locks_guard = threading.Lock()
    _connection_locks: dict = {}

    @staticmethod
    def _get_connection_lock(cache_key: tuple):
        with ConnectionManager._locks_guard:
            lock = ConnectionManager._connection_locks.get(cache_key)
            if lock is None:
                lock = threading.RLock()
                ConnectionManager._connection_locks[cache_key] = lock
            return lock

    # 用于标识查询失败（列名列表为空时也可能是无字段表，所以查询失败统一用此常量）
    _QUERY_ERROR = object()

    @staticmethod
    def _current_thread_cache_owner_ref():
        """返回当前线程生命周期令牌的弱引用。"""
        thread_ident = threading.get_ident()
        with ConnectionManager._connections_guard:
            persistent_owner = ConnectionManager._persistent_thread_owners.get(
                thread_ident
            )
        if persistent_owner is not None:
            return persistent_owner[1]
        owner_ref = getattr(ConnectionManager._thread_state, "owner_ref", None)
        if owner_ref is None or owner_ref() is None:
            owner = _ThreadConnectionOwner()
            owner_ref = weakref.ref(
                owner, ConnectionManager._cleanup_thread_connections
            )
            ConnectionManager._thread_state.owner = owner
            ConnectionManager._thread_state.owner_ref = owner_ref
        return owner_ref

    @staticmethod
    def retain_current_thread_connection_owner(thread_lifecycle_object):
        """Keep a reusable worker thread's connection owner until it is destroyed."""
        thread_ident = threading.get_ident()
        with ConnectionManager._connections_guard:
            existing = ConnectionManager._persistent_thread_owners.get(
                thread_ident
            )
            if existing is not None:
                return existing[1]
            owner = _ThreadConnectionOwner()
            owner_ref = weakref.ref(owner)
            ConnectionManager._persistent_thread_owners[thread_ident] = (
                owner,
                owner_ref,
            )
        try:
            thread_lifecycle_object.destroyed.connect(
                lambda *_args, ident=thread_ident, ref=owner_ref:
                    ConnectionManager._release_persistent_thread_owner(
                        ident, ref
                    )
            )
        except Exception:
            ConnectionManager._release_persistent_thread_owner(
                thread_ident, owner_ref
            )
            return ConnectionManager._current_thread_cache_owner_ref()
        return owner_ref

    @staticmethod
    def _release_persistent_thread_owner(thread_ident, owner_ref) -> None:
        with ConnectionManager._connections_guard:
            owner = ConnectionManager._persistent_thread_owners.get(thread_ident)
            if owner is None or owner[1] is not owner_ref:
                return
            ConnectionManager._persistent_thread_owners.pop(thread_ident, None)
        ConnectionManager._cleanup_thread_connections(owner_ref)

    @staticmethod
    def _cleanup_thread_connections(owner_ref) -> int:
        """在线程生命周期结束时关闭该线程拥有的所有连接。"""
        cache = ConnectionManager._active_connections
        with ConnectionManager._connections_guard:
            stale_keys = [
                key for key in tuple(cache)
                if isinstance(key, tuple) and len(key) == 2 and key[1] is owner_ref
            ]
            stale_connections = [cache.pop(key) for key in stale_keys]
        for conn in stale_connections:
            try:
                conn.close()
            except Exception:
                pass
        with ConnectionManager._locks_guard:
            stale_lock_keys = [
                key for key in tuple(ConnectionManager._connection_locks)
                if isinstance(key, tuple) and len(key) == 2 and key[1] is owner_ref
            ]
            for key in stale_lock_keys:
                ConnectionManager._connection_locks.pop(key, None)
        return len(stale_keys)

    @staticmethod
    def _prune_dead_thread_connections() -> int:
        """回收已失去线程生命周期令牌的连接，作为弱引用回调的兜底。"""
        cache = ConnectionManager._active_connections
        with ConnectionManager._connections_guard:
            if len(cache) < 8:
                return 0
            stale_keys = [
                key for key in tuple(cache)
                if isinstance(key, tuple)
                and len(key) == 2
                and (
                    not isinstance(key[1], weakref.ReferenceType)
                    or key[1]() is None
                )
            ]
            stale_connections = [
                (key, cache.pop(key)) for key in stale_keys if key in cache
            ]
        for key, conn in stale_connections:
            try:
                conn.close()
            except Exception:
                pass
        with ConnectionManager._locks_guard:
            for key in stale_keys:
                ConnectionManager._connection_locks.pop(key, None)
        return len(stale_connections)

    @staticmethod
    def get_sqlserver_driver_status(preferred="") -> tuple[bool, str]:
        """返回本机 SQL Server ODBC 驱动是否可用及驱动名/错误说明。"""
        try:
            import pyodbc
            return True, _select_sqlserver_driver(pyodbc, preferred)
        except (ImportError, RuntimeError) as exc:
            return False, str(exc)

    # ==================== 连接池 ====================

    @staticmethod
    def get_or_open_connection(config: ConnectionConfig):
        """获取或打开一个数据库连接（按 config.id 缓存，复用）

        失败时抛出异常，由调用方捕获。
        """
        cid = config.id
        # DB-API 连接不能在多个 QThread 间并发复用；按线程生命周期分别缓存。
        owner_ref = ConnectionManager._current_thread_cache_owner_ref()
        owner = owner_ref()
        cache_key = (cid, owner_ref)
        config_key = connection_metadata_key(config)
        ConnectionManager._prune_dead_thread_connections()
        with ConnectionManager._get_connection_lock(cache_key):
            with ConnectionManager._connections_guard:
                generation = ConnectionManager._connection_generations.setdefault(
                    cid, 0
                )
                conn = ConnectionManager._active_connections.get(cache_key)
                if conn is not None and owner.config_keys.get(cid) != config_key:
                    stale = ConnectionManager._active_connections.pop(cache_key)
                    conn = None
                else:
                    stale = None
            if stale is not None:
                try:
                    stale.close()
                except Exception:
                    pass
            if conn is not None:
                try:
                    # 简单探活：不同方言各跑一条极轻量语句
                    # 任一异常都说明连接已失效，需要重建
                    _ping(conn, config)
                    return conn
                except Exception:
                    # 失效则先关闭再重建
                    try:
                        conn.close()
                    except Exception:
                        pass
                    with ConnectionManager._connections_guard:
                        if ConnectionManager._active_connections.get(cache_key) is conn:
                            ConnectionManager._active_connections.pop(cache_key, None)
                        if (
                            ConnectionManager._connection_generations.get(cid, 0)
                            != generation
                        ):
                            raise RuntimeError("连接在探活期间已断开")

            conn = _open_connection(config)
            with ConnectionManager._connections_guard:
                if (
                    ConnectionManager._connection_generations.get(cid, 0)
                    != generation
                ):
                    disconnected = True
                else:
                    ConnectionManager._active_connections[cache_key] = conn
                    owner.config_keys[cid] = config_key
                    disconnected = False
            if disconnected:
                try:
                    conn.close()
                except Exception:
                    pass
                raise RuntimeError("连接在建立期间已断开")
            return conn

    @staticmethod
    def get_connection_string(config: ConnectionConfig) -> str:
        """生成连接字符串（仅用于测试连接时展示，不暴露明文密码）"""
        password = decrypt_password(config.encrypted_password)

        if config.db_type == "mysql":
            return (
                f"mysql+pymysql://{config.user}:****@{config.host}:{config.port}/{config.database}"
            )

        elif config.db_type == "sqlserver":
            try:
                import pyodbc
                driver = _select_sqlserver_driver(pyodbc, config.sqlserver_driver)
            except (ImportError, RuntimeError):
                driver = "Microsoft SQL Server ODBC Driver"
            return (
                f"mssql+pyodbc://{config.user}:****@{config.host}:{config.port}/"
                f"{config.database}?driver={quote_plus(driver)}"
            )

        elif config.db_type == "oracle":
            mode = config.oracle_mode if config.oracle_mode == "service_name" else "sid"
            return (
                f"oracle+oracledb://{config.user}:****@"
                f"{config.host}:{config.port}/?{mode}={config.oracle_sid}"
            )

        elif config.db_type == "postgresql":
            return (
                f"postgresql+psycopg2://{config.user}:****@"
                f"{config.host}:{config.port}/{config.database}"
            )

        elif config.db_type == "dm":
            # 达梦走官方 dmPython 驱动，没有通用 URL 规范，按驱动习惯展示
            return (
                f"dmPython://{config.user}:****@{config.host}:{config.port}"
                + (f"/{config.database}" if config.database else "")
            )

        return ""

    @staticmethod
    def test_connection(config: ConnectionConfig) -> tuple[bool, str]:
        """测试数据库连接（同步方法，由 UI 在线程中调用）

        Args:
            config: 连接配置

        Returns:
            (是否成功, 消息)
        """
        started_at = time.monotonic()
        password = decrypt_password(config.encrypted_password)
        try:
            if config.db_type == "mysql":
                result = ConnectionManager._test_mysql(config, password)
            elif config.db_type == "sqlserver":
                result = ConnectionManager._test_sqlserver(config, password)
            elif config.db_type == "oracle":
                result = ConnectionManager._test_oracle(config, password)
            elif config.db_type == "postgresql":
                result = ConnectionManager._test_postgresql(config, password)
            elif config.db_type == "dm":
                result = ConnectionManager._test_dm(config, password)
            else:
                result = False, f"不支持的数据库类型: {config.db_type}"
        except ImportError as e:
            result = False, f"缺少驱动，请安装对应依赖: {e}"
        except Exception as e:
            result = False, _format_connection_error(config, e)

        audit_event(
            "connection_tested",
            connection_id=config.id,
            db_type=config.db_type,
            database=config.database,
            success=bool(result[0]),
            duration_ms=round((time.monotonic() - started_at) * 1000, 2),
            error="" if result[0] else result[1],
        )
        return result

    @staticmethod
    def _test_mysql(config: ConnectionConfig, password: str) -> tuple[bool, str]:
        """测试 MySQL 连接"""
        conn = _connect_mysql(config, password, io_timeout=CONNECTION_TIMEOUT)
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                version = cursor.fetchone()[0]
            return True, f"MySQL 连接成功！版本: {version}"
        finally:
            conn.close()

    @staticmethod
    def _test_sqlserver(config: ConnectionConfig, password: str) -> tuple[bool, str]:
        """测试 SQL Server 连接"""
        import pyodbc

        conn_str, driver = _build_sqlserver_connection_string(
            config, password, pyodbc
        )

        conn = pyodbc.connect(conn_str, timeout=CONNECTION_TIMEOUT)
        conn.timeout = CONNECTION_TIMEOUT
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT @@VERSION")
            version = cursor.fetchone()[0]
            return True, f"SQL Server 连接成功！\n使用驱动：{driver}"
        finally:
            conn.close()

    @staticmethod
    def _test_oracle(config: ConnectionConfig, password: str) -> tuple[bool, str]:
        """测试 Oracle 连接"""
        import oracledb

        _ensure_oracle_client_mode(oracledb, config)

        params_kwargs = {
            "host": config.host,
            "port": config.port,
            "tcp_connect_timeout": CONNECTION_TIMEOUT,
            "retry_count": 0,
        }
        if config.oracle_mode == "service_name":
            params_kwargs["service_name"] = config.oracle_sid
        else:
            params_kwargs["sid"] = config.oracle_sid

        params = oracledb.ConnectParams(**params_kwargs)
        conn = oracledb.connect(
            user=config.user,
            password=password,
            params=params,
        )
        conn.call_timeout = CONNECTION_TIMEOUT * 1000
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT BANNER FROM v$version WHERE ROWNUM = 1")
                version = cursor.fetchone()[0]
            return True, f"Oracle 连接成功！版本: {version}"
        finally:
            conn.close()

    @staticmethod
    def _test_dm(config: ConnectionConfig, password: str) -> tuple[bool, str]:
        """测试达梦 DM 连接"""
        dmPython = _import_dm_python()

        conn = _dm_connect(dmPython, config, password)
        try:
            version = ""
            with conn.cursor() as cursor:
                try:
                    cursor.execute("SELECT BANNER FROM V$VERSION WHERE ROWNUM = 1")
                    row = cursor.fetchone()
                    version = _to_text(row[0]) if row else ""
                except Exception:
                    # 极老版本可能没有 V$VERSION，退回最轻量探测
                    cursor.execute("SELECT 1 FROM DUAL")
            suffix = f"版本: {version}" if version else "版本信息不可用"
            return True, f"达梦 DM 连接成功！{suffix}"
        finally:
            conn.close()

    @staticmethod
    def get_dm_driver_status() -> tuple[bool, str]:
        """返回达梦 Python 驱动是否可用，以及版本或错误说明。"""
        try:
            dmPython = _import_dm_python()
        except RuntimeError as exc:
            return False, str(exc)
        version = ""
        for attr in ("__version__", "version"):
            value = getattr(dmPython, attr, "")
            if value:
                version = str(value)
                break
        if version:
            return True, f"dmPython {version} 已就绪"
        return True, "dmPython 已就绪"

    @staticmethod
    def test_connection_async(
        config: ConnectionConfig,
        on_result: Callable[[bool, str], None],
    ) -> None:
        """异步测试连接（在后台线程中执行）

        Args:
            config: 连接配置
            on_result: 结果回调 (success, message)
        """
        def _run():
            result = ConnectionManager.test_connection(config)
            on_result(*result)

        t = threading.Thread(target=_run, daemon=True)
        t.start()

    @staticmethod
    def _test_postgresql(config: ConnectionConfig, password: str) -> tuple[bool, str]:
        """测试 PostgreSQL 连接"""
        import psycopg2

        conn = psycopg2.connect(
            host=config.host,
            port=config.port,
            user=config.user,
            password=password,
            dbname=config.database or "postgres",
            connect_timeout=CONNECTION_TIMEOUT,
            options=f"-c statement_timeout={CONNECTION_TIMEOUT * 1000}",
        )
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT VERSION()")
                version = cursor.fetchone()[0]
            return True, f"PostgreSQL 连接成功！版本: {version}"
        finally:
            conn.close()

    @staticmethod
    def close_connection(connection_id: str) -> None:
        """关闭并移除指定连接的所有线程级底层连接。"""
        with ConnectionManager._connections_guard:
            ConnectionManager._connection_generations[connection_id] = (
                ConnectionManager._connection_generations.get(connection_id, 0) + 1
            )
            keys = [
                key for key in tuple(ConnectionManager._active_connections)
                if key == connection_id
                or (
                    isinstance(key, tuple)
                    and key
                    and key[0] == connection_id
                )
            ]
            connections = [
                (key, ConnectionManager._active_connections.pop(key))
                for key in keys
                if key in ConnectionManager._active_connections
            ]
            for key in keys:
                if isinstance(key, tuple) and len(key) == 2 and isinstance(key[1], weakref.ReferenceType):
                    owner = key[1]()
                    if owner is not None:
                        owner.config_keys.pop(connection_id, None)
        for _key, conn in connections:
            try:
                conn.close()
            except Exception:
                pass

    @staticmethod
    def close_all_connections() -> None:
        """关闭当前缓存中的所有连接，安全复制连接 ID 后逐项清理。"""
        with ConnectionManager._connections_guard:
            connection_ids = set(ConnectionManager._connection_generations)
            connection_ids.update(
                key[0] if isinstance(key, tuple) and key else key
                for key in ConnectionManager._active_connections
            )
        for connection_id in connection_ids:
            ConnectionManager.close_connection(connection_id)

    # ==================== 元数据查询 ====================

    @staticmethod
    def list_databases(config: ConnectionConfig) -> Tuple[bool, Any]:
        """列出该服务器上的所有数据库(schema)

        Returns:
            (True, [db_name, ...]) 成功；(False, error_msg) 失败
        """
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            sql = _sql_list_databases(config.db_type)
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
            names = [r[0] for r in rows]
            return True, sorted(names)
        except Exception as e:
            return False, f"获取数据库列表失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def list_tables(config: ConnectionConfig, database: str) -> Tuple[bool, Any]:
        """列出指定数据库下的所有表"""
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            sql = _sql_list_tables(config.db_type)
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    _params_list_tables(
                        config.db_type, _effective_owner(conn, config, database)
                    ),
                )
                rows = cur.fetchall()
            names = [r[0] for r in rows]
            return True, sorted(names)
        except Exception as e:
            return False, f"获取表列表失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def list_views(config: ConnectionConfig, database: str) -> Tuple[bool, Any]:
        """列出指定数据库下的所有视图"""
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            sql = _sql_list_views(config.db_type)
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    _params_list_views(
                        config.db_type, _effective_owner(conn, config, database)
                    ),
                )
                rows = cur.fetchall()
            names = [r[0] for r in rows]
            return True, sorted(names)
        except Exception as e:
            return False, f"获取视图列表失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def get_table_columns(
        config: ConnectionConfig, database: str, table: str
    ) -> Tuple[bool, Any]:
        """获取表的字段列表，返回 [{name, type, comment}, ...]"""
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            sql = _sql_table_columns(config.db_type)
            params = _params_table_columns(config.db_type, database, table)
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    rows = cur.fetchall()
            except Exception:
                # 达梦的注释系统表在个别版本/权限下不可读，退化到无注释查询，
                # 至少把字段名和类型带出来，不要整块失败
                if config.db_type != "dm":
                    raise
                with conn.cursor() as cur:
                    cur.execute(_sql_table_columns_no_comment(config.db_type), params)
                    rows = cur.fetchall()
            cols = []
            for r in rows:
                cols.append({
                    "name": r[0],
                    "type": r[1] if len(r) > 1 else "",
                    "comment": r[2] if len(r) > 2 else "",
                })
            return True, cols
        except Exception as e:
            return False, f"获取字段列表失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def get_table_primary_keys(
        config: ConnectionConfig, database: str, table: str,
        table_is_quoted: bool = False,
        table_schema: str | None = None,
    ) -> Tuple[bool, Any]:
        """获取表主键列，编辑查询结果时用作唯一行标识。"""
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            with conn.cursor() as cur:
                if config.db_type == "mysql":
                    cur.execute(
                        "SELECT column_name FROM information_schema.key_column_usage "
                        "WHERE table_schema = %s AND table_name = %s "
                        "AND constraint_name = 'PRIMARY' ORDER BY ordinal_position",
                        (table_schema if table_schema is not None else database, table),
                    )
                    return True, [str(row[0]) for row in cur.fetchall()]
                if config.db_type == "postgresql":
                    relation = (
                        '"' + table.replace('"', '""') + '"'
                        if table_is_quoted
                        else table
                    )
                    if table_schema is not None:
                        relation = (
                            f'{_quote_ident(config.db_type, table_schema)}.'
                            f'{_quote_ident(config.db_type, table)}'
                        )
                    cur.execute(
                        "SELECT a.attname FROM pg_index i "
                        "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                        "AND a.attnum = ANY(i.indkey) "
                        "WHERE i.indrelid = to_regclass(%s) AND i.indisprimary "
                        "ORDER BY array_position(i.indkey, a.attnum)",
                        (relation,),
                    )
                    return True, [str(row[0]) for row in cur.fetchall()]
                params = _params_ddl_columns(
                    config.db_type, database, table, table_is_quoted,
                    table_schema=table_schema,
                )
                if table_schema is not None and config.db_type in {"oracle", "dm"}:
                    params = (table_schema, table)
                cur.execute(_sql_ddl_columns(config.db_type), params)
                columns = _ddl_column_records(cur.fetchall())
            return True, [column["name"] for column in columns if column["primary_key"]]
        except Exception as e:
            return False, f"获取主键失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def update_table_cell(
        config: ConnectionConfig,
        database: str,
        table: str,
        column: str,
        value,
        primary_keys: list[str],
        key_values: list,
        expected_old_value: Any = _UNSPECIFIED_CELL_VALUE,
        table_is_quoted: bool = False,
        table_schema: str | None = None,
    ) -> Tuple[bool, Any]:
        """Update a row only if its primary key and optional old value match."""
        if not primary_keys or len(primary_keys) != len(key_values):
            return False, "缺少完整主键，已拒绝更新"
        conn = None
        if expected_old_value is not _UNSPECIFIED_CELL_VALUE:
            try:
                if value == expected_old_value:
                    return True, 0
            except (TypeError, ValueError):
                pass
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            names = [column, *primary_keys]
            quoted = [_quote_ident(config.db_type, name) for name in names]
            if config.db_type == "oracle":
                markers = [f":{index}" for index in range(1, len(names) + 1)]
            elif config.db_type in {"sqlserver", "dm"}:
                markers = ["?"] * len(names)
            else:
                markers = ["%s"] * len(names)
            predicates = " AND ".join(
                f"{quoted[index + 1]} = {markers[index + 1]}"
                for index in range(len(primary_keys))
            )
            params = [value, *key_values]
            if expected_old_value is not _UNSPECIFIED_CELL_VALUE:
                if expected_old_value is None:
                    predicates += f" AND {quoted[0]} IS NULL"
                else:
                    if config.db_type == "oracle":
                        marker = f":{len(params) + 1}"
                    elif config.db_type in {"sqlserver", "dm"}:
                        marker = "?"
                    else:
                        marker = "%s"
                    predicates += f" AND {quoted[0]} = {marker}"
                    params.append(expected_old_value)
            if table_schema is not None:
                target_table = (
                    f"{_quote_ident(config.db_type, table_schema)}."
                    f"{_quote_ident(config.db_type, table)}"
                )
            elif config.db_type in {"sqlserver", "postgresql"}:
                target_table = _quote_ident(config.db_type, table)
            elif config.db_type in {"oracle", "dm"}:
                table_name = table if table_is_quoted else table.upper()
                target_table = _qualified_table_name(
                    config.db_type, database.upper(), table_name
                )
            else:
                target_table = _qualified_table_name(
                    config.db_type, database, table
                )
            sql = f"UPDATE {target_table} SET {quoted[0]} = {markers[0]} WHERE {predicates}"
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                affected = getattr(cur, "rowcount", -1)
            if affected != 1:
                reason = (
                    "记录已变化或不存在，请重新查询"
                    if affected == 0
                    else f"更新影响行数异常（{affected}）"
                )
                return False, reason + _rollback_status(conn)
        except Exception as e:
            return False, f"更新失败{_rollback_status(conn)}: {e}"
        error = _commit_transaction(conn)
        return (False, error) if error else (True, affected)

    @staticmethod
    def get_table_ddl(
        config: ConnectionConfig, database: str, table: str
    ) -> Tuple[bool, Any]:
        """获取建表 SQL，并标明其来自原生元数据还是应用生成的回退。"""
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            with conn.cursor() as cur:
                if config.db_type == "mysql":
                    cur.execute(
                        "SHOW CREATE TABLE "
                        f"{_qualified_table_name('mysql', database, table)}"
                    )
                    row = cur.fetchone()
                    ddl = row[1] if row and len(row) > 1 else ""
                    if not ddl:
                        raise RuntimeError("数据库未返回建表 SQL")
                    return True, TableDdlResult(
                        _ensure_sql_terminator(str(ddl)), "MySQL SHOW CREATE TABLE", "原生 DDL"
                    )

                if config.db_type == "dm":
                    # 三级回退：原生 DBMS_METADATA → 原生 SP_TABLEDEF → 应用生成
                    native_errors = []
                    attempts = (
                        (
                            "SELECT DBMS_METADATA.GET_DDL('TABLE', ?, ?) FROM DUAL",
                            "达梦 DBMS_METADATA.GET_DDL",
                        ),
                        ("CALL SP_TABLEDEF(?, ?)", "达梦 SP_TABLEDEF"),
                    )
                    for ddl_sql, ddl_source in attempts:
                        try:
                            cur.execute(
                                ddl_sql, (table.upper(), database.upper())
                            )
                            row = cur.fetchone()
                            ddl = _to_text(row[0]) if row else ""
                            if ddl.strip():
                                return True, TableDdlResult(
                                    _ensure_sql_terminator(ddl),
                                    ddl_source,
                                    "原生 DDL",
                                )
                            native_errors.append(f"{ddl_source} 未返回内容")
                        except Exception as native_error:
                            native_errors.append(
                                f"{ddl_source}: {native_error}"
                            )
                    return ConnectionManager._generated_table_ddl(
                        cur, config.db_type, database, table,
                        "原生 DDL 不可用，已生成回退 DDL："
                        + "；".join(native_errors),
                    )

                if config.db_type == "oracle":
                    try:
                        cur.execute(
                            "SELECT DBMS_METADATA.GET_DDL('TABLE', :1, :2) FROM DUAL",
                            (table.upper(), database.upper()),
                        )
                        row = cur.fetchone()
                        ddl = row[0] if row else ""
                        if ddl:
                            return True, TableDdlResult(
                                _ensure_sql_terminator(str(ddl)),
                                "Oracle DBMS_METADATA.GET_DDL",
                                "原生 DDL",
                            )
                        raise RuntimeError("DBMS_METADATA 未返回建表 SQL")
                    except Exception as native_error:
                        return ConnectionManager._generated_table_ddl(
                            cur, config.db_type, database, table,
                            f"DBMS_METADATA 不可用，已生成回退 DDL：{native_error}",
                        )

                return ConnectionManager._generated_table_ddl(
                    cur, config.db_type, database, table,
                    "应用根据系统元数据生成",
                    table_schema="dbo" if config.db_type == "sqlserver" else None,
                )
        except Exception as e:
            return False, f"获取建表 SQL 失败: {e}"
        finally:
            _finish_read_transaction(conn)

    @staticmethod
    def _generated_table_ddl(cur, db_type: str, database: str, table: str,
                             status: str, table_schema: str | None = None) -> Tuple[bool, Any]:
        """用系统目录生成包含列、默认值、NULL 与主键的基础建表 SQL。"""
        cur.execute(
            _sql_ddl_columns(db_type),
            _params_ddl_columns(
                db_type, database, table, table_schema=table_schema
            ),
        )
        columns = _ddl_column_records(cur.fetchall())
        if not columns:
            raise RuntimeError("未找到表或无权读取表定义")
        ddl = _build_generated_table_ddl(db_type, database, table, columns)
        source = {
            "postgresql": "PostgreSQL 系统目录",
            "sqlserver": "SQL Server 系统目录",
            "oracle": "Oracle 数据字典",
            "dm": "达梦数据字典",
        }.get(db_type, "系统元数据")
        return True, TableDdlResult(ddl, source, status)


    @staticmethod
    def query_table_preview(
        config: ConnectionConfig, database: str, table: str,
        limit: int = DEFAULT_TABLE_QUERY_LIMIT,
    ) -> Tuple[bool, Any]:
        """按数据库方言查询表的前 limit 条数据。

        Returns:
            (True, (columns, rows))：columns 为列名列表，rows 为行数据列表
            (False, error_msg) 失败
        """
        conn = None
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            _select_database(conn, config, database)
            sql = _sql_select_star(config.db_type, database, table, limit)
            with conn.cursor() as cur:
                cur.execute(sql)
                columns = (
                    [d[0] for d in cur.description] if cur.description else []
                )
                binary_lob_columns = _binary_lob_columns(cur.description)
                rows = cur.fetchall()
            return True, (
                columns,
                [_coerce_row_values(row, binary_lob_columns) for row in rows],
            )
        except Exception as e:
            return False, f"查询表数据失败: {e}"
        finally:
            _finish_read_transaction(conn)


    @staticmethod
    def execute_query(
        config: ConnectionConfig, database: str, sql: str,
        limit: int = PREVIEW_ROW_LIMIT,
        cancel_event=None,
        connection_callback=None,
        cursor_callback=None,
        row_callback=None,
    ) -> Tuple[bool, Any]:
        """执行脚本并提交，失败或提交前取消时尝试回滚当前事务。"""
        sql = (sql or "").strip()
        while sql.endswith(";"):
            sql = sql[:-1].rstrip()
        is_safe, safety_message = validate_sql_safety(sql, config.db_type)
        if not is_safe:
            return False, safety_message
        statements = split_sql_statements(sql, db_type=config.db_type)
        if not statements:
            return False, "已禁止执行：没有可执行的 SQL 语句。"
        total_statements = len(statements)
        statement_type = classify_sql_statement(statements[-1], config.db_type)
        conn = None
        position = 0
        try:
            conn = ConnectionManager.get_or_open_connection(config)
            if connection_callback is not None:
                connection_callback(conn)
            if cancel_event is not None and cancel_event.is_set():
                raise _QueryCancelled()
            _select_database(conn, config, database)

            columns: list = []
            rows: list = []
            total_count = 0
            has_result_set = False
            affected_rows: int | None = None
            with _execution_cursor(conn, config, row_callback is not None, statements) as cur:
                if cursor_callback is not None:
                    cursor_callback(cur)
                for position, statement in enumerate(statements, 1):
                    if cancel_event is not None and cancel_event.is_set():
                        raise _QueryCancelled()
                    try:
                        first_batch = None
                        cur.execute(statement)
                        if config.db_type == "postgresql" and getattr(cur, "name", None):
                            if cancel_event is not None and cancel_event.is_set():
                                raise _QueryCancelled()
                            first_batch = cur.fetchmany(256)
                    except Exception as exc:
                        raise _StatementError(
                            position, total_statements, statement, exc
                        ) from exc
                    is_last = position == total_statements
                    if cur.description is None:
                        # 无结果集的语句（DDL/DML）累加影响行数；
                        # 只有最后一条决定界面是否展示表格。
                        rowcount = getattr(cur, "rowcount", -1)
                        if isinstance(rowcount, int) and rowcount >= 0:
                            affected_rows = (affected_rows or 0) + int(rowcount)
                        if is_last:
                            has_result_set = False
                            columns = []
                        continue
                    if not is_last:
                        # 中间语句若返回结果集，仅排空不展示（界面只显示最后一条）
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise _QueryCancelled()
                            if not cur.fetchmany(256):
                                break
                        continue
                    columns = [d[0] for d in cur.description]
                    binary_lob_columns = _binary_lob_columns(cur.description)
                    has_result_set = True
                    total_count = 0
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise _QueryCancelled()
                        if first_batch is not None:
                            batch = first_batch
                            first_batch = None
                        else:
                            batch = cur.fetchmany(256)
                        if not batch:
                            break
                        total_count += len(batch)
                        batch = [
                            _coerce_row_values(item, binary_lob_columns)
                            for item in batch
                        ]
                        if row_callback is None:
                            rows.extend(batch)
                        else:
                            row_callback(batch)
            result = QueryExecutionResult(
                columns=columns,
                rows=(
                    []
                    if not has_result_set
                    else (
                        None
                        if row_callback is not None
                        else [list(r) for r in rows]
                    )
                ),
                total_count=total_count,
                affected_rows=None if has_result_set else affected_rows,
                statement_type=statement_type,
                has_result_set=has_result_set,
                statement_count=total_statements,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise _QueryCancelled()
        except Exception as exc:
            status = _rollback_status(conn)
            completed = exc.position - 1 if isinstance(exc, _StatementError) else position
            hint = _ddl_rollback_hint(config.db_type, statements[:completed])
            if isinstance(exc, _QueryCancelled) or (cancel_event is not None and cancel_event.is_set()):
                message = QUERY_CANCELLED_MESSAGE
                if status == _ROLLBACK_UNCONFIRMED:
                    message += status
            else:
                error = (
                    _format_connection_error(config, exc)
                    if position == 0 and not isinstance(exc, _StatementError)
                    else str(exc)
                )
                message = f"执行失败{status}: {error}"
            return False, f"{message}\n{hint}" if hint else message
        error = _commit_transaction(conn)
        if error:
            return False, error
        result.committed = True
        return True, result

    @staticmethod
    def default_select_sql(
        config: ConnectionConfig, database: str, table: str,
        limit: int | None = DEFAULT_TABLE_QUERY_LIMIT,
    ) -> str:
        """生成默认 SELECT 语句；传入 limit 时可生成方言分页语句。"""
        return _sql_select_star(config.db_type, database, table, limit)


# ==================== 模块级辅助函数 ====================

@contextmanager
def _execution_cursor(conn, config, streaming, statements=None):
    unbuffered = False
    server_cursor = False
    if streaming and config.db_type == "mysql":
        import pymysql

        unbuffered = isinstance(conn, pymysql.connections.Connection)
    if streaming and config.db_type == "postgresql" and statements and len(statements) == 1:
        import psycopg2

        keywords = _top_level_sql_keywords(statements[0], config.db_type)
        server_cursor = (
            isinstance(conn, psycopg2.extensions.connection)
            and bool(keywords) and keywords[0] == "SELECT" and "INTO" not in keywords
        )
    if server_cursor:
        cursor = conn.cursor(name="dbqt_" + uuid.uuid4().hex, scrollable=False, withhold=False)
        cursor.itersize = 256
    else:
        cursor = conn.cursor(pymysql.cursors.SSCursor) if unbuffered else conn.cursor()
    if not unbuffered:
        with cursor:
            yield cursor
        return
    try:
        yield cursor
    except BaseException:
        try:
            conn.close()
        except Exception:
            pass
        cursor.connection = None
        raise
    else:
        cursor.close()


def _connect_mysql(config: ConnectionConfig, password: str, *, io_timeout=None):
    import pymysql

    if config.encrypted_password and not password:
        raise ValueError("无法解密已保存的 MySQL 密码，请在当前 Windows 用户下重新输入密码并保存连接。")
    return pymysql.connect(
        host=config.host,
        port=config.port,
        user=config.user,
        password=password.encode("utf-8"),
        database=config.database or None,
        connect_timeout=CONNECTION_TIMEOUT,
        read_timeout=io_timeout,
        write_timeout=io_timeout,
        charset="utf8mb4",
        autocommit=False,
        init_command=(
            "SET SESSION innodb_lock_wait_timeout = "
            f"CAST(LEAST(@@session.innodb_lock_wait_timeout, {LOCK_WAIT_SECONDS}) AS UNSIGNED), "
            "SESSION lock_wait_timeout = "
            f"CAST(LEAST(@@session.lock_wait_timeout, {LOCK_WAIT_SECONDS}) AS UNSIGNED)"
        ),
    )


def _open_connection(config: ConnectionConfig):
    """根据 db_type 打开一个新的底层连接（不做探活）"""
    password = decrypt_password(config.encrypted_password)
    if config.db_type == "mysql":
        return _connect_mysql(config, password)
    if config.db_type == "postgresql":
        import psycopg2
        conn = psycopg2.connect(
            host=config.host,
            port=config.port,
            user=config.user,
            password=password,
            dbname=config.database or "postgres",
            connect_timeout=CONNECTION_TIMEOUT,
        )
        try:
            conn.autocommit = True
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('lock_timeout', %s, false) FROM pg_settings "
                    "WHERE name = 'lock_timeout' AND (setting::bigint = 0 OR setting::bigint > %s)",
                    (f"{LOCK_WAIT_SECONDS}s", LOCK_WAIT_SECONDS * 1000),
                )
            conn.autocommit = False
            return conn
        except Exception:
            conn.close()
            raise
    if config.db_type == "sqlserver":
        import pyodbc
        conn_str, _driver = _build_sqlserver_connection_string(
            config, password, pyodbc
        )
        conn = pyodbc.connect(
            conn_str, timeout=CONNECTION_TIMEOUT, autocommit=False
        )
        conn.timeout = CONNECTION_TIMEOUT
        return conn
    if config.db_type == "oracle":
        import oracledb
        _ensure_oracle_client_mode(oracledb, config)
        params_kwargs = {
            "host": config.host,
            "port": config.port,
            "tcp_connect_timeout": CONNECTION_TIMEOUT,
            "retry_count": 0,
        }
        if config.oracle_mode == "service_name":
            params_kwargs["service_name"] = config.oracle_sid
        else:
            params_kwargs["sid"] = config.oracle_sid
        params = oracledb.ConnectParams(**params_kwargs)
        conn = oracledb.connect(
            user=config.user, password=password, params=params
        )
        conn.autocommit = False
        conn.call_timeout = CONNECTION_TIMEOUT * 1000
        return conn
    if config.db_type == "dm":
        dmPython = _import_dm_python()
        # dmPython 2.6+ 的 wheel 自带 DPI 运行库，无需安装达梦客户端；
        # 若本机另装了客户端，驱动会优先使用客户端提供的 DPI。
        return _dm_connect(dmPython, config, password)
    raise ValueError(f"不支持的数据库类型: {config.db_type}")


def _effective_owner(conn, config: ConnectionConfig, database: str) -> str:
    """返回字典视图过滤用的 OWNER。

    连接对话框里“默认模式”允许留空（提示语为“留空使用登录用户同名模式”）。
    达梦/Oracle 的字典视图按 ``OWNER`` 过滤，留空时会变成 ``OWNER = ''``
    从而返回空列表。这里按驱动报告的当前模式回退，回退失败则保持原样，
    不会比原来的行为更差。
    """
    owner = (database or "").strip()
    if owner or config.db_type not in ("dm", "oracle"):
        return owner
    try:
        current = getattr(conn, "current_schema", "")
    except Exception:
        return owner
    if isinstance(current, bytes):
        current = current.decode("utf-8", "ignore")
    return str(current or "").strip() or owner


def _dm_connect(dmPython, config: ConnectionConfig, password: str):
    """建立达梦连接，并显式给登录阶段设置超时。

    **``login_timeout`` 的单位是毫秒**（dmPython 2.6.1 实测）：
    - 真实服务器上 ``login_timeout`` 传 ``5``（=5ms）会把正常握手掐断，
      6 次连接里挂了 3 次，报 ``-70028`` / ``-70019``；传 1000/3000/5000
      都是 6/6 成功。所以必须按 ``秒 × 1000`` 传入。
    - 不可达地址上的实际封顶约为 ``login_timeout + 1s``（2000→3.02s，
      5000→6.02s），与不传时操作系统 SYN 重传的 6.02s 基本一致，因此并不
      宣称“大幅提速”；它解决的是服务端已建链但迟迟不返回认证结果时
      “测试连接”一直转圈的问题。
    - ``connection_timeout`` 实测对建链耗时无影响（不可达地址传 2/5 均为
      6.0s），故不传，避免造成“已设超时”的错觉。

    老版本 dmPython 可能不认 ``login_timeout``，此时退回不带超时的调用。
    """
    login_timeout_ms = int(CONNECTION_TIMEOUT * 1000)
    base_kwargs = {
        "user": config.user,
        "password": password,
        "server": config.host,
        "port": config.port,
        "autoCommit": False,
    }
    try:
        return dmPython.connect(**base_kwargs, login_timeout=login_timeout_ms)
    except TypeError:
        # 参数不被驱动支持：退回兼容写法，保证仍能连上
        return dmPython.connect(**base_kwargs)


def _ping(conn, config: ConnectionConfig) -> None:
    """简单探活：跑一条极轻量 SQL，失败则抛异常"""
    ping = {
        "mysql": "SELECT 1",
        "postgresql": "SELECT 1",
        "sqlserver": "SELECT 1",
        "oracle": "SELECT 1 FROM DUAL",
        "dm": "SELECT 1 FROM DUAL",
    }.get(config.db_type, "SELECT 1")
    with conn.cursor() as cur:
        cur.execute(ping)
        cur.fetchone()


def _select_database(conn, config: ConnectionConfig, database: str) -> None:
    """在当前连接上切换到指定 database/schema（按方言）"""
    if config.db_type == "postgresql":
        with conn.cursor() as cur:
            if database:
                cur.execute('SET search_path TO "%s"' % database.replace('"', '""'))
            else:
                cur.execute("RESET search_path")
        return
    if not database:
        return
    if config.db_type == "mysql":
        with conn.cursor() as cur:
            cur.execute(f"USE {_quote_ident(config.db_type, database)}")
    elif config.db_type == "sqlserver":
        with conn.cursor() as cur:
            cur.execute("USE [%s]" % database.replace("]", "]]"))
    # oracle / dm: schema 即 owner，查询语句里直接用 owner 过滤，无需显式切换。
    # 达梦的 SET SCHEMA 只允许切到当前用户自己的模式，因此同样不做切换。


def _sql_list_databases(db_type: str) -> str:
    return {
        "mysql": "SHOW DATABASES",
        "postgresql": "SELECT schema_name FROM information_schema.schemata "
                      "WHERE schema_name <> 'information_schema' "
                      "AND schema_name !~ '^pg_' ORDER BY schema_name",
        "sqlserver": "SELECT name FROM sys.databases ORDER BY name",
        "oracle": "SELECT username FROM all_users ORDER BY username",
        # 达梦是单库多模式：树中“数据库”层即模式（Schema）
        "dm": "SELECT NAME FROM SYSOBJECTS WHERE TYPE$='SCH' ORDER BY NAME",
    }[db_type]


def _sql_list_tables(db_type: str) -> str:
    if db_type == "sqlserver":
        return (
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = ? AND table_type = 'BASE TABLE' "
            "ORDER BY table_name"
        )
    if db_type == "dm":
        return (
            "SELECT TABLE_NAME FROM ALL_TABLES "
            "WHERE OWNER = ? ORDER BY TABLE_NAME"
        )
    if db_type == "oracle":
        return (
            "SELECT table_name FROM all_tables "
            "WHERE owner = :1 ORDER BY table_name"
        )
    return (
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = %s AND table_type = 'BASE TABLE' "
        "ORDER BY table_name"
    )


def _params_list_tables(db_type: str, database: str) -> tuple:
    if db_type == "sqlserver":
        return ("dbo",)
    if db_type == "dm":
        return (database.upper(),)
    if db_type == "oracle":
        return (database.upper(),)
    return (database,)


def _sql_list_views(db_type: str) -> str:
    if db_type == "sqlserver":
        return (
            "SELECT table_name FROM information_schema.views "
            "WHERE table_schema = ? ORDER BY table_name"
        )
    if db_type == "dm":
        return (
            "SELECT VIEW_NAME FROM ALL_VIEWS "
            "WHERE OWNER = ? ORDER BY VIEW_NAME"
        )
    if db_type == "oracle":
        return (
            "SELECT view_name FROM all_views "
            "WHERE owner = :1 ORDER BY view_name"
        )
    return (
        "SELECT table_name FROM information_schema.views "
        "WHERE table_schema = %s ORDER BY table_name"
    )


def _params_list_views(db_type: str, database: str) -> tuple:
    if db_type == "sqlserver":
        return ("dbo",)
    if db_type == "dm":
        return (database.upper(),)
    if db_type == "oracle":
        return (database.upper(),)
    return (database,)


def _sql_table_columns(db_type: str) -> str:
    if db_type == "mysql":
        return (
            "SELECT column_name, column_type, column_comment "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position"
        )
    if db_type == "postgresql":
        return (
            "SELECT column_name, data_type, '' "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position"
        )
    if db_type == "sqlserver":
        return (
            "SELECT c.name, t.name, '' "
            "FROM sys.columns c JOIN sys.types t ON c.user_type_id = t.user_type_id "
            "WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id"
        )
    if db_type == "dm":
        # 现场实测（DM 8.1.5.60）：ALL_COL_COMMENTS 是空视图，COMMENT ON COLUMN
        # 之后也查不到任何行；USER_COL_COMMENTS / DBA_COL_COMMENTS 与系统表
        # SYSCOLUMNCOMMENTS 都能取到。这里用系统表左连接，取不到时由调用方
        # 退化到无注释查询。
        return (
            "SELECT c.COLUMN_NAME, c.DATA_TYPE, NVL(m.COMMENT$, '') "
            "FROM ALL_TAB_COLUMNS c "
            "LEFT JOIN SYSCOLUMNCOMMENTS m "
            "ON m.SCHNAME = c.OWNER AND m.TVNAME = c.TABLE_NAME "
            "AND m.COLNAME = c.COLUMN_NAME "
            "WHERE c.OWNER = ? AND c.TABLE_NAME = ? "
            "ORDER BY c.COLUMN_ID"
        )
    if db_type == "oracle":
        return (
            "SELECT column_name, data_type, '' "
            "FROM all_tab_columns "
            "WHERE owner = :1 AND table_name = :2 "
            "ORDER BY column_id"
        )
    return (
        "SELECT column_name, '' , '' FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s"
    )


def _sql_table_columns_no_comment(db_type: str) -> str:
    """取字段但不取注释；注释字典不可读时的降级查询（目前仅达梦需要）。"""
    if db_type == "dm":
        return (
            "SELECT COLUMN_NAME, DATA_TYPE, '' "
            "FROM ALL_TAB_COLUMNS "
            "WHERE OWNER = ? AND TABLE_NAME = ? "
            "ORDER BY COLUMN_ID"
        )
    return _sql_table_columns(db_type)


def _params_table_columns(db_type: str, database: str, table: str):
    if db_type == "sqlserver":
        return (f"{_quote_ident(db_type, 'dbo')}.{_quote_ident(db_type, table)}",)
    if db_type == "dm":
        return (database.upper(), table.upper())
    if db_type == "oracle":
        return (database.upper(), table.upper())
    return (database, table)


def _quote_ident(db_type: str, name: str) -> str:
    """按方言引用标识符"""
    if db_type == "mysql":
        return "`" + name.replace("`", "``") + "`"
    if db_type == "sqlserver":
        return "[" + name.replace("]", "]]") + "]"
    return '"' + name.replace('"', '""') + '"'


def _qualified_table_name(db_type: str, database: str, table: str) -> str:
    """返回用于 DDL 的带架构限定表名。"""
    qtable = _quote_ident(db_type, table)
    if db_type == "sqlserver" and database:
        return f"{_quote_ident(db_type, database)}.dbo.{qtable}"
    if database:
        return f"{_quote_ident(db_type, database)}.{qtable}"
    return qtable


def _ensure_sql_terminator(ddl: str) -> str:
    return ddl.rstrip().rstrip(";").rstrip() + ";"


def _sql_ddl_columns(db_type: str) -> str:
    """返回生成 DDL 所需的列元数据查询。"""
    if db_type == "postgresql":
        return (
            "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), "
            "pg_get_expr(ad.adbin, ad.adrelid), NOT a.attnotnull, a.attnum, "
            "EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = a.attrelid "
            "AND i.indisprimary AND a.attnum = ANY(i.indkey)) "
            "FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid "
            "AND ad.adnum = a.attnum "
            "WHERE n.nspname = %s AND c.relname = %s "
            "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"
        )
    if db_type == "sqlserver":
        return (
            "SELECT c.name, "
            "CASE WHEN t.name IN ('varchar', 'char', 'varbinary', 'binary') "
            "THEN t.name + '(' + CASE WHEN c.max_length = -1 THEN 'max' "
            "ELSE CAST(c.max_length AS varchar(10)) END + ')' "
            "WHEN t.name IN ('nvarchar', 'nchar') THEN t.name + '(' + "
            "CASE WHEN c.max_length = -1 THEN 'max' ELSE CAST(c.max_length / 2 AS varchar(10)) END + ')' "
            "WHEN t.name IN ('decimal', 'numeric') THEN t.name + '(' + "
            "CAST(c.precision AS varchar(10)) + ',' + CAST(c.scale AS varchar(10)) + ')' "
            "WHEN t.name IN ('datetime2', 'datetimeoffset', 'time') THEN t.name + '(' + CAST(c.scale AS varchar(10)) + ')' "
            "ELSE t.name END, d.definition, c.is_nullable, c.column_id, "
            "CASE WHEN pk.column_id IS NULL THEN 0 ELSE 1 END "
            "FROM sys.columns c JOIN sys.types t ON c.user_type_id = t.user_type_id "
            "LEFT JOIN sys.default_constraints d ON c.default_object_id = d.object_id "
            "LEFT JOIN (SELECT ic.object_id, ic.column_id FROM sys.indexes i "
            "JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id "
            "WHERE i.is_primary_key = 1) pk ON pk.object_id = c.object_id AND pk.column_id = c.column_id "
            "WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id"
        )
    if db_type == "dm":
        # 只用 Oracle 兼容字典中的通用列，避免依赖达梦特有字段；
        # 仅在原生 DDL 不可用时作为最后一级回退。
        return (
            "SELECT c.COLUMN_NAME, c.DATA_TYPE || CASE "
            "WHEN c.DATA_TYPE IN ('VARCHAR','VARCHAR2','CHAR','NCHAR',"
            "'NVARCHAR2','VARBINARY') AND c.DATA_LENGTH IS NOT NULL "
            "AND c.DATA_LENGTH > 0 THEN '(' || c.DATA_LENGTH || ')' "
            "WHEN c.DATA_TYPE IN ('NUMBER','NUMERIC','DECIMAL','DEC') "
            "AND c.DATA_PRECISION IS NOT NULL THEN '(' || c.DATA_PRECISION || "
            "CASE WHEN c.DATA_SCALE IS NOT NULL THEN ',' || c.DATA_SCALE "
            "ELSE '' END || ')' ELSE '' END, c.DATA_DEFAULT, c.NULLABLE, "
            "c.COLUMN_ID, CASE WHEN pk.COLUMN_NAME IS NULL THEN 0 ELSE 1 END "
            "FROM ALL_TAB_COLUMNS c LEFT JOIN (SELECT acc.OWNER, "
            "acc.TABLE_NAME, acc.COLUMN_NAME FROM ALL_CONSTRAINTS ac "
            "JOIN ALL_CONS_COLUMNS acc ON ac.OWNER = acc.OWNER "
            "AND ac.CONSTRAINT_NAME = acc.CONSTRAINT_NAME "
            "WHERE ac.CONSTRAINT_TYPE = 'P') pk ON pk.OWNER = c.OWNER "
            "AND pk.TABLE_NAME = c.TABLE_NAME AND pk.COLUMN_NAME = c.COLUMN_NAME "
            "WHERE c.OWNER = ? AND c.TABLE_NAME = ? ORDER BY c.COLUMN_ID"
        )
    if db_type == "oracle":
        return (
            "SELECT c.column_name, c.data_type || "
            "CASE WHEN c.data_type IN ('VARCHAR2', 'CHAR', 'NVARCHAR2', 'NCHAR') "
            "THEN '(' || c.char_length || CASE WHEN c.char_used = 'C' THEN ' CHAR' ELSE '' END || ')' "
            "WHEN c.data_type = 'NUMBER' AND c.data_precision IS NOT NULL THEN "
            "'(' || c.data_precision || CASE WHEN c.data_scale IS NOT NULL THEN ',' || c.data_scale ELSE '' END || ')' "
            "ELSE '' END, c.data_default, c.nullable, c.column_id, "
            "CASE WHEN pk.column_name IS NULL THEN 0 ELSE 1 END "
            "FROM all_tab_columns c LEFT JOIN (SELECT acc.owner, acc.table_name, acc.column_name "
            "FROM all_constraints ac JOIN all_cons_columns acc ON ac.owner = acc.owner "
            "AND ac.constraint_name = acc.constraint_name WHERE ac.constraint_type = 'P') pk "
            "ON pk.owner = c.owner AND pk.table_name = c.table_name AND pk.column_name = c.column_name "
            "WHERE c.owner = :1 AND c.table_name = :2 ORDER BY c.column_id"
        )
    raise ValueError(f"不支持的数据库类型: {db_type}")


def _params_ddl_columns(
    db_type: str, database: str, table: str, table_is_quoted: bool = False,
    table_schema: str | None = None,
) -> tuple:
    if db_type == "sqlserver":
        if table_schema:
            return (
                f"{_quote_ident(db_type, table_schema)}.{_quote_ident(db_type, table)}",
            )
        return (table,)
    if db_type == "dm":
        return (database.upper(), table if table_is_quoted else table.upper())
    if db_type == "oracle":
        return (database.upper(), table if table_is_quoted else table.upper())
    return (database, table)


def _ddl_column_records(rows) -> list[dict]:
    return [
        {
            "name": str(row[0]), "type": str(row[1]), "default": row[2],
            "nullable": row[3] is True or row[3] in (1, "Y", "y"), "ordinal": int(row[4]),
            "primary_key": row[5] is True or row[5] in (1, "Y", "y"),
        }
        for row in rows
    ]


def _build_generated_table_ddl(db_type: str, database: str, table: str,
                               columns: list[dict]) -> str:
    """根据规范化列记录构建可执行的基础 CREATE TABLE 语句。"""
    lines = [f"CREATE TABLE {_qualified_table_name(db_type, database, table)} ("]
    definitions = []
    primary_keys = []
    for column in sorted(columns, key=lambda item: item["ordinal"]):
        definition = f"    {_quote_ident(db_type, column['name'])} {column['type']}"
        if column["default"] is not None and str(column["default"]).strip():
            definition += f" DEFAULT {str(column['default']).strip()}"
        if not column["nullable"]:
            definition += " NOT NULL"
        definitions.append(definition)
        if column["primary_key"]:
            primary_keys.append(_quote_ident(db_type, column["name"]))
    if primary_keys:
        definitions.append("    PRIMARY KEY (" + ", ".join(primary_keys) + ")")
    lines.append(",\n".join(definitions))
    lines.append(");")
    return "\n".join(lines)

def _sql_select_star(
    db_type: str, database: str, table: str, limit: int | None
) -> str:
    """生成 SELECT * 语句，可选按数据库方言附加行数限制。"""
    qtable = _quote_ident(db_type, table)
    # 不同方言库前缀写法
    if db_type == "mysql":
        qtable = f"{_quote_ident(db_type, database)}.{qtable}"
    elif db_type == "sqlserver":
        qtable = f"{_quote_ident(db_type, database)}.dbo.{qtable}"
    elif db_type == "postgresql":
        qtable = f"{_quote_ident(db_type, database)}.{qtable}"
    elif db_type == "oracle" and database:
        qtable = f"{_quote_ident(db_type, database)}.{qtable}"
    elif db_type == "dm" and database:
        qtable = f"{_quote_ident(db_type, database)}.{qtable}"

    if limit is None:
        return f"SELECT * FROM {qtable}"
    if db_type in ("oracle", "dm"):
        return f"SELECT * FROM {qtable} WHERE ROWNUM <= {int(limit)}"
    if db_type == "sqlserver":
        return f"SELECT TOP {int(limit)} * FROM {qtable}"
    return f"SELECT * FROM {qtable} LIMIT {int(limit)}"
