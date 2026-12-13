"""Streaming result layouts and atomic file export without GUI dependencies."""

import csv
import math
import os
import re
import tempfile
import unicodedata
from datetime import datetime, time as datetime_time
from decimal import Decimal
from itertools import chain, islice
from pathlib import Path


_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_EXCEL_MAX_ROWS = 1_048_576
_EXCEL_MAX_COLUMNS = 16_384
_EXCEL_MAX_TEXT_LENGTH = 32_767


def portable_export_value(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    if isinstance(value, (datetime, datetime_time)) and (
        value.tzinfo is not None or value.microsecond % 1000
    ):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _csv_export_value(value):
    value = portable_export_value(value)
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" \t\r\n\v\f\ufeff")
    if value.startswith(("\t", "\r", "\n")) or (
        stripped and stripped[0] in ("=", "+", "-", "@")
    ):
        return "'" + value
    return value


def _excel_export_value(value):
    value = portable_export_value(value)
    if isinstance(value, int) and abs(value) >= 10**15:
        return str(value)
    if isinstance(value, Decimal) and (
        not value.is_finite() or len(value.as_tuple().digits) > 15
        or value.adjusted() >= 15 or value.adjusted() < -307
    ):
        return str(value)
    return value


def safe_filename(value: str) -> str:
    cleaned = _INVALID_FILENAME.sub("_", str(value or ""))
    cleaned = cleaned.strip().rstrip(". ") or "查询"
    return f"_{cleaned}" if cleaned.upper() in _WINDOWS_RESERVED_NAMES else cleaned


def iter_transformed_rows(
    columns, rows, transpose=False, include_column_titles=False, include_row_titles=True,
):
    field_names = [str(column) for column in columns]
    normalized_rows = (
        ["" if index >= len(row) or row[index] is None else row[index]
         for index in range(len(field_names))]
        for row in rows
    )
    if transpose:
        normalized_rows = list(normalized_rows)
        if include_column_titles:
            yield ([""] if include_row_titles else []) + ["字段"] + list(
                range(1, len(normalized_rows) + 1)
            )
        for field_index, field_name in enumerate(field_names):
            yield ([field_index + 1] if include_row_titles else []) + [field_name] + [
                row[field_index] for row in normalized_rows
            ]
        return
    if include_column_titles:
        yield ([""] if include_row_titles else []) + field_names
    for row_index, row in enumerate(normalized_rows, 1):
        yield ([row_index] if include_row_titles else []) + row


def transform_rows(
    columns, rows, transpose=False, include_column_titles=False, include_row_titles=True,
) -> list[list]:
    return list(iter_transformed_rows(
        columns, rows, transpose, include_column_titles, include_row_titles,
    ))


def atomic_write(path: Path, write_file, check_cancelled=None):
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=path.suffix, dir=path.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        write_file(temp_path)
        if check_cancelled is not None:
            check_cancelled()
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def write_csv(path, rows, encoding="utf-8-sig", delimiter=",", check_cancelled=None):
    def write_file(temp_path):
        with temp_path.open("w", newline="", encoding=encoding) as handle:
            csv.writer(handle, delimiter=delimiter).writerows(
                (_csv_export_value(value) for value in row) for row in rows
            )

    atomic_write(path, write_file, check_cancelled)


def write_excel(path, rows, header_rows=0, header_columns=0, check_cancelled=None):
    def write_file(temp_path):
        write_excel_file(temp_path, rows, header_rows, header_columns)

    atomic_write(path, write_file, check_cancelled)


def write_excel_file(path, rows, header_rows=0, header_columns=0):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    def validated_rows():
        for row_number, row in enumerate(rows, 1):
            if row_number > _EXCEL_MAX_ROWS:
                raise ValueError("Excel 超过工作表行数上限，请改用 CSV 导出完整结果。")
            if len(row) > _EXCEL_MAX_COLUMNS:
                raise ValueError("Excel 超过工作表列数上限，请取消转置或改用 CSV。")
            normalized = [_excel_export_value(value) for value in row]
            for column_number, value in enumerate(normalized, 1):
                if isinstance(value, str) and len(value) > _EXCEL_MAX_TEXT_LENGTH:
                    raise ValueError(
                        f"第 {row_number} 行、第 {column_number} 列文本超过 Excel "
                        f"{_EXCEL_MAX_TEXT_LENGTH:,} 字符上限，请改用 CSV 避免截断。"
                    )
            yield normalized

    row_iterator = iter(validated_rows())
    sample_rows = list(islice(row_iterator, 500))
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title="查询结果")
    bold_font = Font(bold=True)
    try:
        if header_rows or header_columns:
            sheet.freeze_panes = f"{get_column_letter(header_columns + 1)}{header_rows + 1}"
        width_count = max((len(row) for row in sample_rows), default=0)
        for column_index in range(width_count):
            max_length = 0
            for row in sample_rows:
                value = row[column_index] if column_index < len(row) else ""
                text = "" if value is None else str(value)
                display_width = sum(
                    2 if unicodedata.east_asian_width(char) in "WFA" else 1 for char in text
                )
                max_length = max(max_length, display_width)
            sheet.column_dimensions[get_column_letter(column_index + 1)].width = min(
                max(max_length + 2, 8), 48
            )
        for row_index, row in enumerate(chain(sample_rows, row_iterator), 1):
            output_row = []
            for column_index, value in enumerate(row, 1):
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
                if row_index <= header_rows or column_index <= header_columns:
                    cell.font = bold_font
                output_row.append(cell)
            sheet.append(output_row)
        workbook.save(path)
    finally:
        try:
            if not sheet.closed:
                sheet.close()
        finally:
            writer = sheet._writer
            if writer is not None and os.path.exists(writer.out):
                writer.cleanup()
            workbook.close()
