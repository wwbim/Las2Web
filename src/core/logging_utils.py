"""
Lightweight rotating file logging and global exception hook for Las2Web.
"""

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_MAX_BYTES = 1_000_000  # 1 MB
LOG_BACKUP_COUNT = 3
LOGGER_NAME = "las2web"

_configured = False


def get_log_file_path() -> Path:
    """Return platform-appropriate log file path under user local app data."""
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    else:
        xdg_state = os.environ.get("XDG_STATE_HOME")
        base = Path(xdg_state) if xdg_state else (Path.home() / ".local" / "state")
    return base / "Las2Web" / "logs" / "las2web.log"


def get_logger(name: str | None = None) -> logging.Logger:
    """Get Las2Web logger or a child logger."""
    if not name:
        return logging.getLogger(LOGGER_NAME)
    if name == LOGGER_NAME or name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def setup_logging(level: int = logging.INFO, log_file: Path | None = None) -> logging.Logger:
    """Configure idempotent rotating file logging for Las2Web."""
    global _configured
    logger = logging.getLogger(LOGGER_NAME)
    if _configured:
        return logger

    logger.setLevel(level)
    logger.propagate = False

    target = log_file or get_log_file_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(target),
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except OSError:
        # Never block app startup if log directory is not writable
        logger.addHandler(logging.NullHandler())

    _configured = True
    return logger


def install_excepthook() -> None:
    """Install global and threading exception hooks that record unhandled tracebacks."""
    logger = get_logger()
    prev_excepthook = sys.excepthook
    prev_thread_hook = threading.excepthook

    def _handle_exception(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            prev_excepthook(exc_type, exc_value, exc_traceback)
            return
        logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback))
        prev_excepthook(exc_type, exc_value, exc_traceback)

    def _handle_thread_exception(args):
        logger.critical(
            "Unhandled exception in thread %s",
            getattr(args.thread, "name", "unknown"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )
        prev_thread_hook(args)

    sys.excepthook = _handle_exception
    threading.excepthook = _handle_thread_exception
