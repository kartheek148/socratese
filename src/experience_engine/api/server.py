"""Runs the application with uvicorn. Kept inside `api/` so the web framework and its server stay
confined to this package (architecture test)."""

import uvicorn
from fastapi import FastAPI


def serve(app: FastAPI, host: str, port: int) -> None:
    uvicorn.run(app, host=host, port=port, log_level="info")
