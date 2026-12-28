"""Logging setup: console + rotating file."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from remote_ai_cli.config import PROJECT_ROOT, LoggingConfig


def setup_logging(cfg: LoggingConfig) -> None:
    """Configure root logger: stdout + rotating file handler."""
    root = logging.getLogger()
    root.setLevel(cfg.level.upper())
    # Avoid duplicate handlers on re-init (tests, restarts in-process)
    root.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    log_dir = (PROJECT_ROOT / cfg.dir).resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / cfg.file,
        maxBytes=cfg.max_bytes,
        backupCount=cfg.backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    # Quiet noisy third-party loggers
    logging.getLogger("googleapiclient.discovery").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("google.auth").setLevel(logging.WARNING)
