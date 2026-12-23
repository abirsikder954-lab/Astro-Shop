from __future__ import annotations

import logging.config
from typing import Any


def configure_logging(debug: bool = False) -> None:
    level = "DEBUG" if debug else "WARNING"
    access_level = "DEBUG" if debug else "WARNING"
    config: dict[str, Any] = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s %(levelname)s [%(name)s] %(message)s",
            },
            "access": {
                "format": "%(asctime)s %(levelname)s [%(name)s] %(message)s",
            },
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "default",
                "level": level,
            },
            "access": {
                "class": "logging.StreamHandler",
                "formatter": "access",
                "level": access_level,
            },
        },
        "loggers": {
            "": {"handlers": ["default"], "level": level},
            "uvicorn.access": {"handlers": ["access"], "level": access_level, "propagate": False},
            "aiogram": {"handlers": ["default"], "level": level, "propagate": False},
        },
    }
    logging.config.dictConfig(config)
