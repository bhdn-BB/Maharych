"""Private HTTP transport for authenticated resume extraction via the Go API."""
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, HTTPException, Request

from voice_ai_service.domain.errors import ResumeTooLarge
from voice_ai_service.services.resume import ResumeService

router = APIRouter(prefix="/resume", tags=["Resume"], route_class=DishkaRoute)


@router.post("/parse", include_in_schema=False)
async def parse_resume(request: Request, kind: str, service: FromDishka[ResumeService]):
    try:
        return {"text": await service.read_stream(request.stream(), kind)}
    except ResumeTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not read resume file") from exc
