"""Production logging, redaction, audit events, and exception hooks."""

from __future__ import annotations

import faulthandler
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import threading
from datetime import datetime, timezone
from typing import Any

from config.app_settings import APP_LOG_FILE, AUDIT_LOG_FILE, CRASH_LOG_FILE


_configured = False
_crash_stream = None
_SECRET_PATTERNS = (
    re.compile(
        r"(?i)(\b(?:password|passwd|pwd)\b\s*[:=]\s*)(\{[^}]*\}|[^;,\s]+)"
    ),
    re.compile(r"(?i)(://[^:/\s]+:)([^@/\s]+)(@)"),
    re.compile(r"(?i)(\btoken\b\s*[:=]\s*)([^;,\s]+)"),
)


def redact_text(value: Any, limit: int = 4000) -> str:
    """Remove common credentials before text reaches a log file."""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        if pattern.groups == 3:
            text = pattern.sub(r"\1<redacted>\3", text)
        else:
            text = pattern.sub(r"\1<redacted>", text)
    if len(text) > limit:
        return text[:limit] + "…<truncated>"
    return text


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = redact_text(rendered)
            record.args = ()
        except Exception:
            record.msg = "日志消息格式化失败"
            record.args = ()
        return True


def _rotating_handler(path: str, formatter: logging.Formatter):
    handler = RotatingFileHandler(
        path,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(formatter)
    handler.addFilter(_RedactingFilter())
    return handler


def configure_logging() -> None:
    """Configure application and audit logs once per process."""
    global _configured, _crash_stream
    if _configured:
        return
    os.makedirs(os.path.dirname(APP_LOG_FILE), exist_ok=True)

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(threadName)s %(name)s - %(message)s"
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(_rotating_handler(APP_LOG_FILE, formatter))

    audit_logger = logging.getLogger("db_query_tool.audit")
    audit_logger.setLevel(logging.INFO)
    audit_logger.propagate = False
    audit_logger.addHandler(
        _rotating_handler(AUDIT_LOG_FILE, logging.Formatter("%(message)s"))
    )

    logging.captureWarnings(True)
    try:
        _crash_stream = open(CRASH_LOG_FILE, "a", encoding="utf-8")
        faulthandler.enable(_crash_stream, all_threads=True)
    except (OSError, RuntimeError):
        logging.getLogger(__name__).exception("无法启用原生崩溃日志")
    _configured = True


def sql_fingerprint(sql: str) -> str:
    """Identify a statement without persisting its potentially sensitive text."""
    normalized = " ".join((sql or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _audit_value(value: Any):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_audit_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _audit_value(item) for key, item in value.items()}
    return redact_text(value, limit=1000)


def audit_event(event: str, **fields) -> None:
    """Append one redacted JSON event. Audit failures never crash the UI."""
    try:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": str(event),
            **{key: _audit_value(value) for key, value in fields.items()},
        }
        logging.getLogger("db_query_tool.audit").info(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
    except Exception:
        logging.getLogger(__name__).exception("写入审计日志失败")


def install_exception_hooks() -> None:
    """Capture uncaught Python, worker-thread, and Qt diagnostic failures."""
    logger = logging.getLogger("db_query_tool.crash")
    previous_hook = sys.excepthook

    def _show_error(message: str):
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            app = QApplication.instance()
            if app is not None:
                QMessageBox.critical(
                    QApplication.activeWindow(),
                    "程序发生异常",
                    message,
                )
        except Exception:
            pass

    def _sys_hook(exc_type, exc_value, traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc_value, traceback)
            return
        logger.critical(
            "未捕获的主线程异常",
            exc_info=(exc_type, exc_value, traceback),
        )
        _show_error("程序发生未处理异常，详细信息已写入日志。")

    def _thread_hook(args):
        logger.critical(
            "未捕获的后台线程异常: %s",
            args.thread.name if args.thread else "unknown",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook

    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def _qt_message_handler(message_type, context, message):
            levels = {
                QtMsgType.QtDebugMsg: logging.DEBUG,
                QtMsgType.QtInfoMsg: logging.INFO,
                QtMsgType.QtWarningMsg: logging.WARNING,
                QtMsgType.QtCriticalMsg: logging.ERROR,
                QtMsgType.QtFatalMsg: logging.CRITICAL,
            }
            logger.log(levels.get(message_type, logging.INFO), "Qt: %s", message)

        qInstallMessageHandler(_qt_message_handler)
    except Exception:
        logger.exception("安装 Qt 消息处理器失败")
