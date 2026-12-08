"""Private HTTP transport for interview lifecycle and report retrieval."""
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from voice_ai_service.domain.errors import InvalidInterviewID, ReportNotFound
from voice_ai_service.services.interview.lifecycle import InterviewLifecycleService

router = APIRouter(prefix="/interview", tags=["Interview"], route_class=DishkaRoute)


@router.post("/by-interview-id/{interview_id}/finish", include_in_schema=False)
async def finish_by_interview_id(interview_id: str, service: FromDishka[InterviewLifecycleService]):
    try:
        return {"stage": await service.finish(interview_id)}
    except InvalidInterviewID as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not finalize interview; retry") from exc


@router.delete("/by-interview-id/{interview_id}", status_code=204, include_in_schema=False)
async def delete_by_interview_id(interview_id: str, service: FromDishka[InterviewLifecycleService]):
    try:
        await service.delete(interview_id)
    except InvalidInterviewID as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(status_code=204)


@router.get("/by-interview-id/{interview_id}/feedback", include_in_schema=False)
async def feedback_by_interview_id(interview_id: str, service: FromDishka[InterviewLifecycleService]):
    try:
        return await service.feedback(interview_id)
    except InvalidInterviewID as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/by-interview-id/{interview_id}/report.pdf", include_in_schema=False)
async def report_pdf_by_interview_id(interview_id: str, service: FromDishka[InterviewLifecycleService]):
    try:
        return Response(content=await service.report_pdf(interview_id), media_type="application/pdf")
    except InvalidInterviewID as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
