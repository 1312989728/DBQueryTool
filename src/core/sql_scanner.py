"""Shared lexical boundaries for SQL safety, editing and literal conversion."""


def is_mysql_hash_comment(sql: str, index: int, db_type: str) -> bool:
    return db_type == "mysql" and index < len(sql) and sql[index] == "#"


def is_sql_line_comment(sql: str, index: int, db_type: str) -> bool:
    if sql.startswith("--", index):
        after_marker = index + 2
        return db_type != "mysql" or after_marker >= len(sql) or sql[after_marker].isspace()
    return is_mysql_hash_comment(sql, index, db_type)


def block_comment_end(sql: str, start: int, db_type: str = "") -> int | None:
    depth = 1
    index = start + 2
    while index < len(sql):
        if sql.startswith("/*", index) and db_type in {"postgresql", "sqlserver"}:
            depth += 1
            index += 2
        elif sql.startswith("*/", index):
            depth -= 1
            index += 2
            if not depth:
                return index
        else:
            index += 1
    return None


def dollar_quote_tag(sql: str, index: int) -> str:
    if index >= len(sql) or sql[index] != "$":
        return ""
    if index and (sql[index - 1].isalnum() or sql[index - 1] in "_$"):
        return ""
    cursor = index + 1
    if cursor < len(sql) and sql[cursor] != "$" and not (
        sql[cursor].isalpha() or sql[cursor] == "_"
    ):
        return ""
    while cursor < len(sql) and (sql[cursor].isalnum() or sql[cursor] == "_"):
        cursor += 1
    return sql[index:cursor + 1] if cursor < len(sql) and sql[cursor] == "$" else ""


def dollar_quote_end(sql: str, index: int) -> int | None:
    tag = dollar_quote_tag(sql, index)
    if not tag:
        return None
    end = sql.find(tag, index + len(tag))
    return len(sql) if end < 0 else end + len(tag)


def oracle_quoted_string_end(sql: str, index: int) -> int | None:
    if index + 2 >= len(sql) or sql[index].casefold() != "q" or sql[index + 1] != "'":
        return None
    if index and (sql[index - 1].isalnum() or sql[index - 1] in "_$#"):
        return None
    opening = sql[index + 2]
    closing = {"[": "]", "{": "}", "(": ")", "<": ">"}.get(opening, opening)
    end = sql.find(closing + "'", index + 3)
    return len(sql) if end < 0 else end + 2


def uses_backslash_escapes(sql: str, index: int, db_type: str) -> bool:
    if db_type == "mysql":
        return sql[index] in "'\""
    return (
        db_type == "postgresql" and sql[index] == "'" and index > 0
        and sql[index - 1].casefold() == "e"
        and (index < 2 or not (sql[index - 2].isalnum() or sql[index - 2] in "_$"))
    )


def quoted_value(sql: str, start: int, closing=None, backslash_escapes=False):
    closing = closing or ("]" if sql[start] == "[" else sql[start])
    index = start + 1
    value = []
    while index < len(sql):
        char = sql[index]
        if backslash_escapes and char == "\\" and index + 1 < len(sql):
            value.extend((char, sql[index + 1]))
            index += 2
            continue
        if char == closing:
            if index + 1 < len(sql) and sql[index + 1] == closing:
                value.append(closing)
                index += 2
                continue
            return index + 1, "".join(value)
        value.append(char)
        index += 1
    return len(sql), None


def expand_mysql_executable_comments(sql: str, db_type: str, include_body=True) -> str:
    """Expose potentially executed comment bodies for analysis, never execution."""
    if db_type != "mysql" or ("/*!" not in sql and "/*M!" not in sql):
        return sql
    output = []
    index = 0
    while index < len(sql):
        if is_sql_line_comment(sql, index, db_type):
            end = index
            while end < len(sql) and sql[end] not in "\r\n":
                end += 1
        elif sql.startswith("/*", index):
            end = block_comment_end(sql, index, db_type) or len(sql)
            marker_size = 3 if sql.startswith("/*!", index) else (
                4 if sql.startswith("/*M!", index) else 0
            )
            if marker_size:
                body_start = index + marker_size
                while body_start < end and sql[body_start].isdigit():
                    body_start += 1
                version = int(sql[index + marker_size:body_start] or "0")
                family = "mariadb" if marker_size == 4 else "mysql"
                enabled = include_body(family, version) if callable(include_body) else include_body
                body_end = end - 2 if sql[end - 2:end] == "*/" else end
                output.append(" " + (sql[body_start:body_end] if enabled else "") + " ")
                index = end
                continue
        elif sql[index] in "'\"`":
            end, _ = quoted_value(
                sql, index, backslash_escapes=uses_backslash_escapes(sql, index, db_type)
            )
        else:
            end = index + 1
        output.append(sql[index:end])
        index = end
    return "".join(output)


def mysql_analysis_variants(sql: str, db_type: str) -> list[str]:
    if db_type != "mysql" or ("/*!" not in sql and "/*M!" not in sql):
        return [sql]
    versions = {0}

    def collect(_family, version):
        versions.add(version)
        return True

    expanded = expand_mysql_executable_comments(sql, db_type, collect)
    variants = dict.fromkeys([expanded])
    for family in ("mysql", "mariadb"):
        for server_version in sorted(versions):
            def enabled(comment_family, version):
                if comment_family == "mariadb":
                    return family == "mariadb" and server_version >= version
                if family == "mariadb" and 50700 <= version <= 99999:
                    return False
                return server_version >= version

            variants[expand_mysql_executable_comments(sql, db_type, enabled)] = None
    return list(variants)
