"""ASGI entry point for uvicorn: ``uvicorn app.main:app``.

Importing this module reads the environment and fails fast on invalid
settings. Tests import ``app.factory.create_app`` instead.
"""

from app.config import get_settings
from app.factory import create_app

app = create_app(get_settings())
