#!/usr/bin/env python3
"""
FastAPI application entrypoint for the control plane.

Developed by @edyatl <edyatl@yandex.ru> April 2026
https://github.com/edyatl

"""

import uvicorn

from api.config import config as cfg


def start() -> None:
    """Run the ASGI server."""
    uvicorn.run(
        "api.app:app",
        host=cfg.HOST,
        port=cfg.PORT,
        reload=cfg.DEBUG,
        workers=1,  # if cfg.DEBUG else cfg.WORKERS,
        log_level="debug" if cfg.DEBUG else "info",
    )


if __name__ == "__main__":
    start()
