"""Dedicated HTTP entrypoint. The primary owns every periodic task."""
from app.main import app

app.state.http_only = True
