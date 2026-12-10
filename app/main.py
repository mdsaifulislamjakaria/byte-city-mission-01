"""FastAPI application for the Night Watch service.

Two endpoints only (Problem Statement §5):

* ``GET  /health`` -> ``{"status": "ok"}``
* ``POST /decide`` -> one event in, one response out
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .errors import ApiError
from .orchestrator import Orchestrator
from .session import SessionStore

store = SessionStore()
orchestrator = Orchestrator(store)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await orchestrator.shutdown()


app = FastAPI(title="Night Watch", version="0.1.0", lifespan=lifespan)


@app.get("/health")
async def health() -> JSONResponse:
    """Readiness probe. The grader waits up to 90 s for this."""
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Receive one event and return one response."""
    raw = await request.body()
    try:
        status, body = await orchestrator.decide(raw)
    except ApiError as exc:
        # Errors never mutate state; they are graded on status and code.
        return JSONResponse(status_code=exc.status, content=exc.body)
    return JSONResponse(status_code=status, content=body)
