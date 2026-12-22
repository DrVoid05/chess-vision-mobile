"""WSGI-точка входа для Docker/gunicorn."""
from __future__ import annotations

from .server import create_app

app = create_app(warmup=True)
