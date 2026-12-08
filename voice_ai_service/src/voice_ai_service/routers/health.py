"""Liveness endpoint that also reports dead background broker tasks."""
from fastapi import APIRouter, Request, Response

router = APIRouter(tags=["System"])


@router.get("/health")
async def health_check(request: Request, response: Response):
    """Unhealthy when a broker task (outbox relay or finish consumer) died, so Compose can restart it."""
    state = request.app.state
    version = state.settings.app_version
    for name in ("publisher", "finisher"):
        task = getattr(state, name, None)
        if task is not None and task.done():
            response.status_code = 503
            return {"status": f"{name}_stopped", "version": version}
    return {"status": "ok", "version": version}
