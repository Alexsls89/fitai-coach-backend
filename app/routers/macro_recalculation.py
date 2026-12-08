from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from app.core.database import get_session  # ajuste para o import da sua Session
from app.models.macro_adjustment import MacroRouteAdjustment
from app.services.macro_recalculation_service import (
    MealExcessSimulationRequest,
    MealExcessSimulationResponse,
    evaluate_meal_excess,
)

router = APIRouter(
    prefix="/api/v1/nutrition/route-recalculation",
    tags=["Recálculo de Rota Nutricional"],
)


class ApplyAdjustmentRequest(MealExcessSimulationRequest):
    chosen_strategy: str  # "same_day" ou "three_days"


@router.post("/simulate", response_model=MealExcessSimulationResponse)
def simulate_route_recalculation(payload: MealExcessSimulationRequest):
    return evaluate_meal_excess(payload)


@router.post("/apply", response_model=MacroRouteAdjustment)
def apply_route_recalculation(
    payload: ApplyAdjustmentRequest,
    session: Session = Depends(get_session),
):
    sim = evaluate_meal_excess(payload)
    if not sim.should_trigger:
        raise HTTPException(
            status_code=400,
            detail="Excedente abaixo de 25%; nenhum recálculo necessário.",
        )

    plan = (
        sim.option_a_same_day
        if payload.chosen_strategy == "same_day"
        else sim.option_b_three_days
    )
    if plan is None:
        raise HTTPException(
            status_code=400,
            detail="Estratégia indisponível para o estado atual do dia.",
        )

    # Evita duplicidade caso o usuário troque de estratégia na mesma refeição
    if payload.meal_id:
        existing_stmt = select(MacroRouteAdjustment).where(
            MacroRouteAdjustment.student_id == payload.student_id,
            MacroRouteAdjustment.meal_id == payload.meal_id,
            MacroRouteAdjustment.status == "applied",
        )
        for old in session.exec(existing_stmt).all():
            old.status = "reverted"
            old.reverted_at = datetime.now(timezone.utc)
            session.add(old)

    record = MacroRouteAdjustment(
        student_id=payload.student_id,
        student_name=payload.student_name,
        coach_id=payload.coach_id,
        meal_id=payload.meal_id,
        meal_name=payload.meal_name,
        reference_date=payload.reference_date,
        excess_kcal=sim.excess_kcal,
        excess_carbs_g=sim.excess_carbs_g,
        excess_fat_g=sim.excess_fat_g,
        excess_protein_g=sim.excess_protein_g,
        strategy=plan.strategy,
        horizon_days=plan.horizon_days,
        daily_kcal_delta=plan.daily_kcal_delta,
        daily_carbs_delta_g=plan.daily_carbs_delta_g,
        daily_fat_delta_g=plan.daily_fat_delta_g,
        daily_protein_delta_g=plan.daily_protein_delta_g,
        safety_floor_applied=plan.safety_floor_applied,
        safety_note=plan.safety_note,
        status="applied",
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


@router.post("/{adjustment_id}/revert", response_model=MacroRouteAdjustment)
def revert_route_recalculation(
    adjustment_id: int,
    session: Session = Depends(get_session),
):
    record = session.get(MacroRouteAdjustment, adjustment_id)
    if not record:
        raise HTTPException(status_code=404, detail="Ajuste não encontrado.")

    record.status = "reverted"
    record.reverted_at = datetime.now(timezone.utc)
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


@router.get("/active/{student_id}")
def get_active_adjustments(
    student_id: str,
    target_date: Optional[date] = None,
    session: Session = Depends(get_session),
):
    ref = target_date or date.today()
    window_start = ref - timedelta(days=2)

    stmt = select(MacroRouteAdjustment).where(
        MacroRouteAdjustment.student_id == student_id,
        MacroRouteAdjustment.status == "applied",
        MacroRouteAdjustment.reference_date >= window_start,
        MacroRouteAdjustment.reference_date <= ref,
    )
    rows = session.exec(stmt).all()

    active_items: List[MacroRouteAdjustment] = []
    total_kcal_delta = 0.0
    total_carbs_delta = 0.0
    total_fat_delta = 0.0
    total_protein_delta = 0.0

    for item in rows:
        end_date = item.reference_date + timedelta(days=item.horizon_days - 1)
        if item.reference_date <= ref <= end_date:
            active_items.append(item)
            total_kcal_delta += item.daily_kcal_delta
            total_carbs_delta += item.daily_carbs_delta_g
            total_fat_delta += item.daily_fat_delta_g
            total_protein_delta += item.daily_protein_delta_g

    return {
        "target_date": ref.isoformat(),
        "total_daily_kcal_delta": round(total_kcal_delta, 1),
        "total_daily_carbs_delta_g": round(total_carbs_delta, 1),
        "total_daily_fat_delta_g": round(total_fat_delta, 1),
        "total_daily_protein_delta_g": round(total_protein_delta, 1),
        "active_adjustments": active_items,
    }


@router.get("/coach-events/{coach_id}")
def get_coach_route_events(
    coach_id: str,
    limit: int = 15,
    session: Session = Depends(get_session),
):
    stmt = (
        select(MacroRouteAdjustment)
        .where(
            MacroRouteAdjustment.coach_id == coach_id,
            MacroRouteAdjustment.status == "applied",
        )
        .order_by(MacroRouteAdjustment.created_at.desc())
        .limit(limit)
    )
    items = session.exec(stmt).all()
    return [
        {
            "id": r.id,
            "student_id": r.student_id,
            "student_name": r.student_name,
            "date": r.reference_date.strftime("%d/%m/%Y"),
            "meal_name": r.meal_name,
            "excess_kcal": r.excess_kcal,
            "strategy": r.strategy,
            "strategy_label": (
                "Diluição no dia" if r.strategy == "same_day" else "Diluição em 3 dias"
            ),
            "daily_kcal_delta": r.daily_kcal_delta,
        }
        for r in items
    ]