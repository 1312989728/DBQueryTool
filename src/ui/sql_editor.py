"""SQL editor with completion, syntax highlighting, and editing aids."""

import re

from PySide6.QtCore import QRect, QSize, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import QApplication, QCompleter, QMenu, QPlainTextEdit, QTextEdit, QWidget


_SQL_KEYWORDS = [
    "SELECT", "FROM", "WHERE", "AND", "OR", "NOT", "IN", "LIKE", "IS",
    "NULL", "AS", "DISTINCT", "ALL", "JOIN", "INNER JOIN", "LEFT JOIN",
    "RIGHT JOIN", "FULL JOIN", "CROSS JOIN", "ON", "GROUP BY", "ORDER BY",
    "HAVING", "LIMIT", "OFFSET", "FETCH", "UNION", "UNION ALL", "WITH",
    "INSERT", "INTO", "VALUES", "UPDATE", "SET", "DELETE", "CREATE",
    "TABLE", "DROP", "ALTER", "ADD", "COLUMN", "INDEX", "VIEW", "DATABASE",
    "SCHEMA", "CASE", "WHEN", "THEN", "ELSE", "END", "BETWEEN", "EXISTS",
    "BY", "ASC", "DESC", "PRIMARY KEY", "FOREIGN KEY", "REFERENCES",
    "DEFAULT", "UNIQUE", "TRUNCATE", "EXPLAIN", "OVER", "PARTITION BY",
]

_SQL_FUNCTIONS = [
    "COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "NULLIF", "IFNULL",
    "CONCAT", "SUBSTRING", "UPPER", "LOWER", "TRIM", "LENGTH", "ROUND",
    "CAST", "CONVERT", "DATE", "NOW", "CURRENT_DATE", "ROW_NUMBER",
]

_SQL_SNIPPETS = [
    ("SELECT * FROM", "SELECT * FROM "),
    ("SELECT DISTINCT", "SELECT DISTINCT "),
    ("SELECT COUNT(*) FROM", "SELECT COUNT(*) FROM "),
    ("INSERT INTO", "INSERT INTO "),
    ("UPDATE … SET", "UPDATE  SET "),
    ("DELETE FROM", "DELETE FROM "),
    ("CREATE TABLE", "CREATE TABLE "),
    ("ALTER TABLE", "ALTER TABLE "),
    ("DROP TABLE", "DROP TABLE "),
    ("WITH … AS", "WITH  AS ()"),
]

_SNIPPET_CURSOR_BACK = {"UPDATE … SET": len(" SET "), "WITH … AS": len(" AS ()")}
_IDENTIFIER_PART = r'(?:`[^`]+`|"[^"]+"|\[[^\]]+\]|[\w$]+)'
_TABLE_REFERENCE_PATTERN = re.compile(
    rf"\b(?:FROM|JOIN|UPDATE|INTO)\s+"
    rf"({_IDENTIFIER_PART}(?:\s*\.\s*{_IDENTIFIER_PART})*)"
    rf"(?:\s+(?:AS\s+)?({_IDENTIFIER_PART}))?",
    re.IGNORECASE,
)
_TABLE_NAME_PATTERN = re.compile(
    rf"\b(?:FROM|JOIN|UPDATE|INTO)\s+({_IDENTIFIER_PART}(?:\s*\.\s*{_IDENTIFIER_PART})*)",
    re.IGNORECASE,
)
_CLAUSE_WORDS = {
    "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "ON", "GROUP",
    "ORDER", "HAVING", "LIMIT", "OFFSET", "FETCH", "UNION", "SET", "VALUES", "RETURNING",
}


def _unquote_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and (value[0], value[-1]) in {("`", "`"), ('"', '"'), ("[", "]")}:
        return value[1:-1]
    return value


def extract_table_references(sql: str) -> list[str]:
    """Extract actual table names from common FROM/JOIN/UPDATE/INTO clauses."""
    tables, seen = [], set()
    for match in _TABLE_REFERENCE_PATTERN.finditer(sql or ""):
        parts = re.split(r"\s*\.\s*", match.group(1))
        table = _unquote_identifier(parts[-1]) if parts else ""
        if not table or table.upper() in _CLAUSE_WORDS:
            continue
        if table.casefold() not in seen:
            seen.add(table.casefold())
            tables.append(table)
    return tables


class SqlSyntaxHighlighter(QSyntaxHighlighter):
    """Small dependency-free SQL lexer/highlighter for the editor document."""

    IN_BLOCK_COMMENT = 1

    def __init__(self, document):
        super().__init__(document)
        self.keyword_format = self._format("#005cc5", bold=True)
        self.function_format = self._format("#005cc5")
        self.table_format = self._format("#005cc5", bold=True)
        self.string_format = self._format("#c41a16")
        self.comment_format = self._format("#6a737d", italic=True)
        self.identifier_format = self._format("#795e26")
        self.number_format = self._format("#6f42c1")
        self.parameter_format = self._format("#a15c00")
        keyword_words = [word for keyword in _SQL_KEYWORDS for word in keyword.split()]
        self._keyword_pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(set(keyword_words), key=len, reverse=True))) + r")\b", re.I)
        self._function_pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, _SQL_FUNCTIONS)) + r")\b", re.I)
        self._number_pattern = re.compile(r"(?<![\w$])(?:\d+(?:\.\d+)?|\.\d+)(?![\w$])")
        self._parameter_pattern = re.compile(r"(?<![\w$])(?:[:@][A-Za-z_][\w$]*|\?(?!\?))")

    @staticmethod
    def _format(color, bold=False, italic=False):
        result = QTextCharFormat()
        result.setForeground(QColor(color))
        if bold:
            result.setFontWeight(QFont.Weight.Bold)
        result.setFontItalic(italic)
        return result

    @staticmethod
    def _overlaps(start, end, spans):
        return any(start < protected_end and end > protected_start for protected_start, protected_end in spans)

    def protected_spans_for_block(self, text, previous_state=0):
        """Return comment/string/quoted-identifier spans and closing block state."""
        spans, index, length = [], 0, len(text)
        in_comment = previous_state == self.IN_BLOCK_COMMENT
        while index < length:
            start = index
            if in_comment:
                close = text.find("*/", index)
                if close < 0:
                    spans.append((start, length, self.comment_format))
                    return spans, self.IN_BLOCK_COMMENT
                index = close + 2
                spans.append((start, index, self.comment_format))
                in_comment = False
                continue
            if text.startswith("--", index):
                spans.append((index, length, self.comment_format))
                break
            if text.startswith("/*", index):
                close = text.find("*/", index + 2)
                if close < 0:
                    spans.append((index, length, self.comment_format))
                    return spans, self.IN_BLOCK_COMMENT
                index = close + 2
                spans.append((start, index, self.comment_format))
                continue
            char = text[index]
            if char in "'\"`":
                quote = char
                index += 1
                while index < length:
                    if text[index] == quote:
                        if index + 1 < length and text[index + 1] == quote:
                            index += 2
                            continue
                        index += 1
                        break
                    if text[index] == "\\" and quote == "'" and index + 1 < length:
                        index += 2
                    else:
                        index += 1
                spans.append((start, index, self.string_format if quote == "'" else self.identifier_format))
                continue
            if char == "[":
                close = text.find("]", index + 1)
                index = length if close < 0 else close + 1
                spans.append((start, index, self.identifier_format))
                continue
            index += 1
        return spans, 0

    def highlightBlock(self, text):
        spans, state = self.protected_spans_for_block(text, self.previousBlockState())
        self.setCurrentBlockState(state)
        for start, end, style in spans:
            self.setFormat(start, end - start, style)
        protected = [(start, end) for start, end, _ in spans]
        for pattern, style in ((self._keyword_pattern, self.keyword_format), (self._function_pattern, self.function_format), (self._number_pattern, self.number_format), (self._parameter_pattern, self.parameter_format)):
            for match in pattern.finditer(text):
                if not self._overlaps(match.start(), match.end(), protected):
                    self.setFormat(match.start(), match.end() - match.start(), style)
        for match in _TABLE_NAME_PATTERN.finditer(text):
            start, end = match.span(1)
            if not self._overlaps(start, end, protected):
                self.setFormat(start, end - start, self.table_format)


class _LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor._paint_line_number_area(event)


class SqlEditor(QPlainTextEdit):
    """SQL editor with completion, syntax highlighting, gutter, and matching aids."""

    execute_requested = Signal()
    AUTO_TRIGGER_LENGTH = 2
    _BRACKETS = {"(": ")", "[": "]", "{": "}"}
    _CLOSING_BRACKETS = set(_BRACKETS.values())

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sqlEdit")
        self.setPlaceholderText("在这里输入 SQL，按 F5 执行；输入两个字符或按 Ctrl+Space 显示联想")
        font = QFont("Consolas")
        font.setPointSize(10)
        self.setFont(font)
        self._highlighter = SqlSyntaxHighlighter(self.document())
        self._line_number_area = _LineNumberArea(self)
        self._protected_spans_cache = None
        self._document_revision = -1
        self.document().contentsChanged.connect(self._invalidate_protected_cache)
        self._extra_selections_timer = QTimer(self)
        self._extra_selections_timer.setSingleShot(True)
        self._extra_selections_timer.setInterval(50)
        self._extra_selections_timer.timeout.connect(self._do_update_extra_selections)
        self.blockCountChanged.connect(lambda _: self._update_gutter_width())
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._schedule_extra_selections)
        self._update_gutter_width()
        self._do_update_extra_selections()

        self._all_words, self._completion_insertions, self._current_prefix = [], {}, ""
        self._completer = QCompleter(self)
        self._model = QStringListModel(self)
        self._completer.setModel(self._model)
        self._completer.setWidget(self)
        self._completer.setCompletionMode(QCompleter.PopupCompletion)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchStartsWith)
        self._completer.setMaxVisibleItems(12)
        self._completer.popup().setObjectName("sqlCompletionPopup")
        self._completer.popup().setUniformItemSizes(True)
        self._completer.activated.connect(self._insert_completion)
        self.set_completion_lists([], "", [], [])
        self._shortcuts = [
            self._add_shortcut("Ctrl+Space", self._force_complete),
            self._add_shortcut("Ctrl+/", self.toggle_comment),
            self._add_shortcut("Ctrl++", self.zoom_in),
            self._add_shortcut("Ctrl+=", self.zoom_in),
            self._add_shortcut("Ctrl+-", self.zoom_out),
            self._add_shortcut("Ctrl+0", self.reset_zoom),
        ]

    def _add_shortcut(self, sequence, callback):
        shortcut = QShortcut(QKeySequence(sequence), self)
        shortcut.activated.connect(callback)
        return shortcut

    def line_number_area_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 8 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_gutter_width(self):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect, delta):
        if delta:
            self._line_number_area.scroll(0, delta)
        else:
            self._line_number_area.update(0, rect.y(), self._line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_gutter_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        contents = self.contentsRect()
        self._line_number_area.setGeometry(QRect(contents.left(), contents.top(), self.line_number_area_width(), contents.height()))

    def _paint_line_number_area(self, event):
        painter = QPainter(self._line_number_area)
        painter.fillRect(event.rect(), QColor("#f6f8fa"))
        block = self.firstVisibleBlock()
        number = block.blockNumber() + 1
        top = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + int(self.blockBoundingRect(block).height())
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.setPen(QColor("#6a737d"))
                painter.drawText(0, top, self._line_number_area.width() - 4, self.fontMetrics().height(), Qt.AlignRight, str(number))
            block = block.next()
            top = bottom
            bottom = top + int(self.blockBoundingRect(block).height())
            number += 1

    def _invalidate_protected_cache(self):
        self._protected_spans_cache = None

    def _protected_document_positions(self):
        rev = self.document().revision()
        if self._protected_spans_cache is not None and self._document_revision == rev:
            return self._protected_spans_cache
        protected = set()
        block = self.document().firstBlock()
        previous_state = 0
        while block.isValid():
            spans, previous_state = self._highlighter.protected_spans_for_block(block.text(), previous_state)
            base = block.position()
            for start, end, _ in spans:
                protected.update(range(base + start, base + end))
            block = block.next()
        self._protected_spans_cache = protected
        self._document_revision = rev
        return protected

    def _matching_bracket_positions(self):
        position = self.textCursor().position()
        text = self.toPlainText()
        # 文档过大时跳过括号匹配（粘贴大 SQL 时避免全文扫描卡顿）
        if len(text) > 10000:
            return None
        protected = self._protected_document_positions()
        candidates = [pos for pos in (position - 1, position) if 0 <= pos < len(text) and pos not in protected]
        for start in candidates:
            bracket = text[start]
            if bracket in self._BRACKETS:
                depth, target = 0, self._BRACKETS[bracket]
                for index in range(start, len(text)):
                    if index in protected:
                        continue
                    if text[index] == bracket:
                        depth += 1
                    elif text[index] == target:
                        depth -= 1
                        if depth == 0:
                            return start, index
            elif bracket in self._CLOSING_BRACKETS:
                opening = next(key for key, value in self._BRACKETS.items() if value == bracket)
                depth = 0
                for index in range(start, -1, -1):
                    if index in protected:
                        continue
                    if text[index] == bracket:
                        depth += 1
                    elif text[index] == opening:
                        depth -= 1
                        if depth == 0:
                            return index, start
        return None

    def _schedule_extra_selections(self):
        if not self._extra_selections_timer.isActive():
            self._extra_selections_timer.start()

    def _do_update_extra_selections(self):
        selections = []
        if not self.isReadOnly():
            current = QTextEdit.ExtraSelection()
            current.format.setBackground(QColor("#fff8d8"))
            current.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            current.cursor = self.textCursor()
            current.cursor.clearSelection()
            selections.append(current)
        match = self._matching_bracket_positions()
        if match:
            for position in match:
                selection = QTextEdit.ExtraSelection()
                selection.format.setBackground(QColor("#c8e6c9"))
                selection.format.setForeground(QColor("#1b5e20"))
                selection.cursor = self.textCursor()
                selection.cursor.setPosition(position)
                selection.cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor)
                selections.append(selection)
        self.setExtraSelections(selections)

    def zoom_in(self):
        self.zoomIn(1)
        self._update_gutter_width()

    def zoom_out(self):
        self.zoomOut(1)
        self._update_gutter_width()

    def reset_zoom(self):
        font = self.font()
        font.setPointSize(10)
        self.setFont(font)
        self._update_gutter_width()

    def contextMenuEvent(self, event):
        self._completer.popup().hide()
        cursor, has_selection = self.textCursor(), self.textCursor().hasSelection()
        menu = QMenu(self)
        query_action = menu.addAction("查询选中内容" if has_selection else "查询")
        query_action.setEnabled(bool(cursor.selectedText().strip() if has_selection else self.toPlainText().strip()))
        query_action.triggered.connect(self.execute_requested.emit)
        menu.addSeparator()
        for label, method, enabled in (("撤销", self.undo, self.document().isUndoAvailable()), ("重做", self.redo, self.document().isRedoAvailable()), ("剪切", self.cut, has_selection), ("复制", self.copy, has_selection), ("粘贴", self.paste, QApplication.clipboard().mimeData().hasText()), ("删除", self._delete_selection, has_selection)):
            action = menu.addAction(label)
            action.setEnabled(enabled)
            action.triggered.connect(method)
        menu.addSeparator()
        comment_action = menu.addAction("注释/取消注释 (Ctrl+/)")
        comment_action.triggered.connect(self.toggle_comment)
        menu.addSeparator()
        for label, method in (("放大字体", self.zoom_in), ("缩小字体", self.zoom_out), ("重置字体大小", self.reset_zoom)):
            menu.addAction(label).triggered.connect(method)
        menu.addSeparator()
        select_all_action = menu.addAction("全选")
        select_all_action.setEnabled(bool(self.toPlainText()))
        select_all_action.triggered.connect(self.selectAll)
        menu.exec(event.globalPos())
        menu.deleteLater()
        event.accept()

    def _delete_selection(self):
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.removeSelectedText()

    def toggle_comment(self):
        """注释/取消注释当前行或选中的整行块（Ctrl+/）。

        无选区时作用于光标所在行；有选区时扩展为覆盖选区所有完整行后批量处理。
        所有非空行均已注释则统一取消注释，否则统一添加 "-- " 前缀。
        处理完成后恢复对整块行的选中，便于连续操作。
        """
        cursor = self.textCursor()
        document = self.document()
        if cursor.hasSelection():
            start, end = sorted((cursor.selectionStart(), cursor.selectionEnd()))
        else:
            start = end = cursor.position()

        start_block = document.findBlock(start)
        end_block = document.findBlock(end)
        # 选区结束恰好落在行首时，末尾行为空选区，不纳入本次处理。
        if (
            end_block.blockNumber() > start_block.blockNumber()
            and end == end_block.position()
        ):
            end_block = end_block.previous()

        lines = []
        block = start_block
        while block.isValid() and block.blockNumber() <= end_block.blockNumber():
            lines.append(block.text())
            block = block.next()
        if not lines:
            return
        start_offset = start_block.position()  # 编辑前捕获，编辑后块位置会动态变化

        non_blank = [line for line in lines if line.strip()]
        all_commented = all(
            re.match(r"^\s*--", line) is not None for line in non_blank
        )
        new_lines = []
        if all_commented:
            for line in lines:
                new_lines.append(re.sub(r"^(\s*)--\s?", r"\1", line, count=1))
        else:
            for line in lines:
                new_lines.append("-- " + line if line.strip() else line)

        edit_cursor = QTextCursor(document)
        edit_cursor.beginEditBlock()
        edit_cursor.setPosition(start_offset)
        edit_cursor.setPosition(
            start_offset + len("\n".join(lines)),
            QTextCursor.MoveMode.KeepAnchor,
        )
        new_text = "\n".join(new_lines)
        edit_cursor.insertText(new_text)
        edit_cursor.endEditBlock()

        # 编辑后按新文档偏移恢复整块行的选中，便于连续批量操作。
        restore = QTextCursor(document)
        restore.setPosition(start_offset)
        restore.setPosition(
            start_offset + len(new_text),
            QTextCursor.MoveMode.KeepAnchor,
        )
        self.setTextCursor(restore)

    def set_completion_lists(self, db_names: list | None, table: str, columns: list | None, table_names: list | None = None):
        candidates = [(word, word) for word in _SQL_KEYWORDS + _SQL_FUNCTIONS] + _SQL_SNIPPETS
        context_words = list(db_names or []) + list(table_names or [])
        if table:
            context_words.extend([table, f"{table}.*"])
        context_words.extend(column.get("name", "") if isinstance(column, dict) else str(column) for column in (columns or []))
        candidates.extend((str(word), str(word)) for word in sorted(context_words, key=lambda value: str(value).casefold()) if word)
        seen, words, insertions = set(), [], {}
        for display, insertion in candidates:
            if display and display.casefold() not in seen:
                seen.add(display.casefold())
                words.append(display)
                insertions[display] = insertion
        self._all_words, self._completion_insertions = words, insertions
        self._model.setStringList(words)

    def keyPressEvent(self, event):
        popup = self._completer.popup()
        if popup.isVisible():
            if event.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Tab, Qt.Key_Backtab):
                index = popup.currentIndex()
                completion = index.data() if index.isValid() else ""
                if completion:
                    self._insert_completion(str(completion))
                event.accept()
                return
            if event.key() == Qt.Key_Escape:
                popup.hide()
                event.accept()
                return
        super().keyPressEvent(event)
        self._maybe_complete()

    def _word_prefix(self):
        cursor = self.textCursor()
        if cursor.hasSelection():
            return ""
        left = cursor.block().text()[:cursor.positionInBlock()]
        index = len(left)
        while index > 0 and (left[index - 1].isalnum() or left[index - 1] in "_$"):
            index -= 1
        return left[index:]

    def _maybe_complete(self):
        prefix = self._word_prefix()
        self._current_prefix = prefix
        if len(prefix) < self.AUTO_TRIGGER_LENGTH:
            self._completer.popup().hide()
            return
        self._show_completions(prefix)

    def _show_completions(self, prefix):
        self._current_prefix = prefix
        self._completer.setCompletionPrefix(prefix)
        if self._completer.completionCount() == 0 or (self._completer.completionCount() == 1 and self._completer.currentCompletion().casefold() == prefix.casefold()):
            self._completer.popup().hide()
            return
        popup, rectangle = self._completer.popup(), self.cursorRect()
        rectangle.translate(-self.fontMetrics().horizontalAdvance(prefix), 0)
        rectangle.setWidth(min(max(popup.sizeHintForColumn(0) + popup.verticalScrollBar().sizeHint().width() + 24, 220), 520))
        self._completer.complete(rectangle)
        first = self._completer.completionModel().index(0, 0)
        if first.isValid():
            popup.setCurrentIndex(first)

    def _force_complete(self):
        self._show_completions(self._word_prefix())

    def refresh_completion_popup(self):
        if self.hasFocus():
            self._maybe_complete()

    def _insert_completion(self, completion):
        cursor = self.textCursor()
        prefix = self._current_prefix or self._completer.completionPrefix()
        if prefix:
            cursor.setPosition(cursor.position() - len(prefix), QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(self._completion_insertions.get(completion, completion))
        cursor_back = _SNIPPET_CURSOR_BACK.get(completion, 0)
        if cursor_back:
            cursor.movePosition(QTextCursor.MoveOperation.Left, n=cursor_back)
        self.setTextCursor(cursor)
        self._completer.popup().hide()
