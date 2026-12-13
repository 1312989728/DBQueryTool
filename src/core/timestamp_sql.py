"""Conservative SQL literal conversion for timestamp searches."""

from __future__ import annotations

import re

from PySide6.QtCore import QSettings

from core.sql_scanner import (
    is_sql_line_comment as _is_sql_line_comment,
    oracle_quoted_string_end as _oracle_quoted_end,
    dollar_quote_end as _dollar_quote_end,
    quoted_value as _quoted_end,
    block_comment_end, uses_backslash_escapes,
)
from core.time_conversion import local_time_to_timestamp, timestamp_to_local_time


_DATETIME_LITERAL = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?\Z",
    re.IGNORECASE,
)
_UNIX_TIMESTAMP = re.compile(r"(?:\d{13}|\d{10})\Z")


def get_timestamp_query_options(settings=None) -> dict:
    settings = settings or QSettings("DBQueryTool", "DB Query Tool")
    enabled = settings.value("timestamp_conversion/enabled", False)
    if isinstance(enabled, str):
        enabled = enabled.strip().casefold() in {"1", "true", "yes", "on"}
    direction = str(
        settings.value("timestamp_conversion/direction", "datetime_to_timestamp")
    )
    if direction not in {"datetime_to_timestamp", "timestamp_to_datetime"}:
        direction = "datetime_to_timestamp"
    precision = str(settings.value("timestamp_conversion/precision", "seconds"))
    if precision not in {"seconds", "milliseconds"}:
        precision = "seconds"
    timezone_name = str(settings.value("timestamp_conversion/timezone", "local"))
    return {
        "enabled": bool(enabled),
        "direction": direction,
        "precision": precision,
        "timezone": timezone_name,
    }


def _adjacent_string_prefix(sql: str, quote_start: int) -> str:
    match = re.search(r"([A-Za-z_][A-Za-z_0-9]*)$", sql[:quote_start])
    if not match:
        return ""
    if match.start() and (
        sql[match.start() - 1].isalnum()
        or sql[match.start() - 1] in "_.$"
    ):
        return ""
    return match.group(1)


def _is_typed_datetime_literal(sql: str, quote_start: int) -> bool:
    prefix = sql[:quote_start].rstrip()
    match = re.search(r"([A-Za-z_]+)$", prefix)
    return bool(match and match.group(1).upper() in {"DATE", "TIME", "TIMESTAMP"})


def _has_postgresql_datetime_cast(sql: str, literal_end: int) -> bool:
    return bool(
        re.match(
            r"\s*::\s*(?:DATE|TIME|TIMESTAMP(?:TZ)?)\b",
            sql[literal_end:],
            re.IGNORECASE,
        )
    )


def transform_sql_timestamps(
    sql: str,
    direction: str,
    timezone_name: str = "local",
    precision: str = "seconds",
    db_type: str = "",
) -> str:
    """Convert only exact ISO datetime strings or 10/13-digit integer literals.

    Comments, quoted identifiers, and PostgreSQL dollar-quoted strings are left
    untouched. This is opt-in because a 10/13-digit number can also be an ID.
    """
    if direction not in {"datetime_to_timestamp", "timestamp_to_datetime"}:
        raise ValueError("无效的时间转换方向")
    if precision not in {"seconds", "milliseconds"}:
        raise ValueError("无效的时间戳精度")

    output = []
    index = 0
    while index < len(sql):
        if _is_sql_line_comment(sql, index, db_type):
            end = index + (2 if sql.startswith("--", index) else 1)
            while end < len(sql) and sql[end] not in "\r\n":
                end += 1
            output.append(sql[index:end])
            index = end
            continue
        if sql.startswith("/*", index):
            end = block_comment_end(sql, index, db_type) or len(sql)
            output.append(sql[index:end])
            index = end
            continue
        if db_type in {"oracle", "dm"} and sql[index].casefold() == "q":
            end = _oracle_quoted_end(sql, index)
            if end is not None:
                output.append(sql[index:end])
                index = end
                continue
        if sql[index] == "$":
            end = _dollar_quote_end(sql, index)
            if end is not None:
                output.append(sql[index:end])
                index = end
                continue
        if sql[index] in ('"', "`", "["):
            close_char = "]" if sql[index] == "[" else sql[index]
            end, _ = _quoted_end(
                sql, index, close_char,
                backslash_escapes=uses_backslash_escapes(sql, index, db_type),
            )
            output.append(sql[index:end])
            index = end
            continue
        if sql[index] == "'":
            prefix = _adjacent_string_prefix(sql, index)
            end, value = _quoted_end(
                sql,
                index,
                "'",
                backslash_escapes=uses_backslash_escapes(sql, index, db_type),
            )
            literal_start = index
            if (
                db_type == "sqlserver"
                and prefix.upper() == "N"
            ):
                literal_start = index - 1
                output.pop()
            replacement = None
            if value is not None and direction == "datetime_to_timestamp":
                supported_prefix = not prefix or (
                    db_type == "sqlserver" and prefix.upper() == "N"
                )
                if (
                    _DATETIME_LITERAL.fullmatch(value)
                    and supported_prefix
                    and not _is_typed_datetime_literal(sql, index)
                    and not (
                        db_type == "postgresql"
                        and _has_postgresql_datetime_cast(sql, end)
                    )
                ):
                    try:
                        seconds, milliseconds = local_time_to_timestamp(value, timezone_name)
                        replacement = str(milliseconds if precision == "milliseconds" else seconds)
                    except ValueError as exc:
                        raise ValueError(f"无法转换 SQL 中的日期时间 {value}：{exc}") from exc
            if replacement is None:
                output.append(sql[literal_start:end])
            else:
                output.append(replacement)
            index = end
            continue
        if direction == "timestamp_to_datetime" and sql[index].isdigit():
            previous = sql[index - 1] if index else ""
            match = re.match(r"\d+", sql[index:])
            value = match.group(0)
            end = index + len(value)
            following = sql[end] if end < len(sql) else ""
            if (
                _UNIX_TIMESTAMP.fullmatch(value)
                and not (previous and (previous.isalnum() or previous in "_.$+-"))
                and not (following and (following.isalnum() or following in "_."))
            ):
                converted = timestamp_to_local_time(
                    value, timezone_name,
                    "milliseconds" if len(value) == 13 else "seconds",
                )
                output.append("'" + converted.replace("'", "''") + "'")
                index = end
                continue
        output.append(sql[index])
        index += 1
    return "".join(output)
