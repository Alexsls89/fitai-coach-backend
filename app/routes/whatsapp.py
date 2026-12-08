from fastapi.responses import JSONResponse
from fastapi import APIRouter
from pydantic import BaseModel
from app.services.whatsapp_service import MomentType, WhatsAppDispatcher, build_whatsapp_message

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])
dispatcher = WhatsAppDispatcher()


class CoachWhatsAppRequest(BaseModel):
    student_key: str
    student_name: str
    phone: str
    moment: MomentType = "coach_direto"
    consumed_kcal: int = 0
    target_kcal: int = 2350
    protein_g: int = 0
    carbs_g: int = 0
    fat_g: int = 0
    water_ml: int = 0
    target_water_ml: int = 2500
    workout_done: bool = False
    validated_days: int = 0
    coach_note: str | None = None
    dedupe_daily: bool = False


@router.post("/send-coach-message")
async def send_coach_message(req: CoachWhatsAppRequest):
    msg = build_whatsapp_message(
        req.moment,
        student_name=req.student_name,
        consumed_kcal=req.consumed_kcal,
        target_kcal=req.target_kcal,
        protein_g=req.protein_g,
        carbs_g=req.carbs_g,
        fat_g=req.fat_g,
        water_ml=req.water_ml,
        target_water_ml=req.target_water_ml,
        workout_done=req.workout_done,
        validated_days=req.validated_days,
        coach_note=req.coach_note,
    )
    result = await dispatcher.send_message(
        phone=req.phone,
        message=msg,
        student_key=req.student_key,
        moment=req.moment,
        dedupe_daily=req.dedupe_daily,
    )
    return JSONResponse(content=result, media_type="application/json; charset=utf-8")
