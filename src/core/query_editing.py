"""Conservative parsing for editable single-table SELECT results."""

from __future__ import annotations

from core.sql_scanner import (
    dollar_quote_tag as _dollar_quote_tag,
    is_sql_line_comment as _is_sql_line_comment,
    oracle_quoted_string_end as _oracle_quoted_string_end,
    block_comment_end, quoted_value, uses_backslash_escapes,
)


def _tokenize(sql: str, db_type: str = ""):
    tokens = []
    index = 0
    while index < len(sql):
        char = sql[index]
        if char.isspace():
            index += 1
            continue
        if _is_sql_line_comment(sql, index, db_type):
            while index < len(sql) and sql[index] not in "\r\n":
                index += 1
            continue
        if sql.startswith("/*", index):
            if db_type == "mysql" and sql.startswith(("/*!", "/*M!"), index):
                return None
            end = block_comment_end(sql, index, db_type)
            if end is None:
                return None
            index = end
            continue
        if db_type in {"oracle", "dm"} and char.casefold() == "q":
            end = _oracle_quoted_string_end(sql, index)
            if end is not None:
                tokens.append(("literal", sql[index:end]))
                index = end
                continue
        if db_type == "postgresql" and char == "$":
            tag = _dollar_quote_tag(sql, index)
            if tag:
                end = sql.find(tag, index + len(tag))
                if end < 0:
                    return None
                tokens.append(("literal", sql[index:end + len(tag)]))
                index = end + len(tag)
                continue
        if char == "'" or (db_type == "mysql" and char == '"'):
            index, value = quoted_value(
                sql, index, backslash_escapes=uses_backslash_escapes(sql, index, db_type)
            )
            if value is None:
                return None
            tokens.append(("literal", value))
            continue
        if char in ('"', "`"):
            index, value = quoted_value(sql, index)
            if value is None:
                return None
            tokens.append(("quoted_identifier", value))
            continue
        if char == "[":
            index, value = quoted_value(sql, index)
            if value is None:
                return None
            tokens.append(("quoted_identifier", value))
            continue
        if char.isalpha() or char in "_$#":
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$#"):
                end += 1
            tokens.append(("identifier", sql[index:end]))
            index = end
            continue
        if char.isdigit():
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "._"):
                end += 1
            tokens.append(("number", sql[index:end]))
            index = end
            continue
        if sql[index:index + 2] in {"<=", ">=", "<>", "!="}:
            tokens.append(("symbol", sql[index:index + 2]))
            index += 2
            continue
        tokens.append(("symbol", char))
        index += 1
    return tokens


def _is_identifier(token):
    return token[0] in {"identifier", "quoted_identifier"}


def _is_keyword(token, value):
    return token[0] == "identifier" and token[1].upper() == value


def _split_projection(tokens):
    segments = []
    current = []
    depth = 0
    for token in tokens:
        kind, value = token
        if kind == "symbol" and value == "(":
            depth += 1
        elif kind == "symbol" and value == ")":
            depth -= 1
            if depth < 0:
                return None
        if kind == "symbol" and value == "," and depth == 0:
            if not current:
                return None
            segments.append(current)
            current = []
        else:
            current.append(token)
    if depth or not current:
        return None
    segments.append(current)
    return segments


def parse_single_table_select(sql: str, db_type: str = "") -> dict | None:
    """Return a basic table/projection mapping only for a deliberately small SELECT subset."""
    tokens = _tokenize((sql or "").strip(), db_type)
    if (
        not tokens
        or not _is_keyword(tokens[0], "SELECT")
    ):
        return None
    if any(kind == "symbol" and value == ";" for kind, value in tokens[:-1]):
        return None
    if tokens[-1] == ("symbol", ";"):
        tokens.pop()
    if len(tokens) < 4:
        return None

    depth = 0
    from_index = -1
    for index, (kind, value) in enumerate(tokens[1:], 1):
        if kind == "symbol" and value == "(":
            depth += 1
        elif kind == "symbol" and value == ")":
            depth -= 1
        elif depth == 0 and kind == "identifier" and value.upper() == "FROM":
            from_index = index
            break
    if from_index < 2:
        return None

    select_tokens = tokens[1:from_index]
    if select_tokens and _is_keyword(select_tokens[0], "ALL"):
        select_tokens = select_tokens[1:]
    if not select_tokens or (
        _is_keyword(select_tokens[0], "DISTINCT")
        or _is_keyword(select_tokens[0], "TOP")
    ):
        return None

    tail = tokens[from_index + 1:]
    if not tail or not _is_identifier(tail[0]):
        return None
    table_token = tail[0]
    target = {}
    clause_index = 1
    if len(tail) > 1 and tail[1] == ("symbol", "."):
        if db_type not in {"mysql", "postgresql", "sqlserver", "oracle", "dm"}:
            return None
        if len(tail) < 3 or not _is_identifier(tail[2]):
            return None
        target = {
            "schema": tail[0][1],
            "schema_quoted": tail[0][0] == "quoted_identifier",
        }
        table_token = tail[2]
        clause_index = 3
    table = table_token[1]
    clause_names = {"WHERE", "ORDER", "LIMIT", "OFFSET", "FETCH"}
    forbidden = {
        "JOIN", "LEFT", "RIGHT", "FULL", "CROSS", "INNER", "OUTER",
        "UNION", "INTERSECT", "EXCEPT", "GROUP", "HAVING", "INTO",
        "SELECT", "WITH", "FOR",
    }
    if any(
        kind == "identifier" and value.upper() in forbidden
        for kind, value in tail[clause_index:]
    ):
        return None
    qualifier = table
    if len(tail) > clause_index and _is_keyword(tail[clause_index], "AS"):
        clause_index += 1
        if len(tail) <= clause_index or not _is_identifier(tail[clause_index]):
            return None
        qualifier = tail[clause_index][1]
        clause_index += 1
    elif len(tail) > clause_index and _is_identifier(tail[clause_index]) and not any(
        _is_keyword(tail[clause_index], clause) for clause in clause_names
    ):
        qualifier = tail[clause_index][1]
        clause_index += 1
    if len(tail) > clause_index and not any(
        _is_keyword(tail[clause_index], clause) for clause in clause_names
    ):
        return None

    segments = _split_projection(select_tokens)
    if segments is None:
        return None
    wildcard = [("symbol", "*")]
    if len(segments) == 1 and (
        segments[0] == wildcard or (
            len(segments[0]) == 3
            and _is_identifier(segments[0][0])
            and segments[0][0][1] == qualifier
            and segments[0][1:] == [("symbol", "."), ("symbol", "*")]
        )
    ):
        return {
            "table": table,
            "table_quoted": table_token[0] == "quoted_identifier",
            "columns": None,
            **target,
        }

    columns = []
    for segment in segments:
        if len(segment) == 1 and _is_identifier(segment[0]):
            name = segment[0][1]
        elif (
            len(segment) == 3
            and _is_identifier(segment[0])
            and segment[1] == ("symbol", ".")
            and _is_identifier(segment[2])
            and segment[0][1] == qualifier
        ):
            name = segment[2][1]
        else:
            return None
        if any(name.casefold() == existing.casefold() for existing in columns):
            return None
        columns.append(name)
    return {
        "table": table,
        "table_quoted": table_token[0] == "quoted_identifier",
        "columns": columns,
        **target,
    }
