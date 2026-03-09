"""
GreenScope Calculation Engine — Server Entry Point

Run locally:
  uvicorn main:app --reload --port 8001

With env file:
  uvicorn main:app --reload --port 8001 --env-file .env
"""

import os
from dotenv import load_dotenv
load_dotenv()

import structlog
structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer() if os.getenv("ENVIRONMENT") == "development"
        else structlog.processors.JSONRenderer(),
    ]
)

from calculation_engine.api.routes import app  # noqa: F401

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8001,
        reload=os.getenv("ENVIRONMENT") == "development",
        log_level=os.getenv("LOG_LEVEL", "info").lower(),
    )
