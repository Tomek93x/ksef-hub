"""ASGI entry point: ``uvicorn ksef_hub.main:app``."""

from ksef_hub.web.app import create_app

app = create_app()
