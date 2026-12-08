from datetime import date, timedelta
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class MealExcessSimulationRequest(BaseModel):
    student_id: str
    student_name: str = "Aluno"
    coach_id: Optional[str] = None
    meal_id: Optional[str] = None
    meal_name: str = "Refeição analisada"
    reference_date: date = Field(default_factory=date.today)

    # Valores previstos vs. realizados da refeição (vindos da Gemini API ou log manual)
    planned_meal_kcal: float
    actual_meal_kcal: float
    planned_meal_carbs_g: float = 0.0
    actual_meal_carbs_g: float = 0.0
    planned_meal_fat_g: float = 0.0
    actual_meal_fat_g: float = 0.0
    planned_meal_protein_g: float = 0.0
    actual_meal_protein_g: float = 0.0

    # Metas diárias totais e estrutura do dia
    daily_target_kcal: float
    daily_target_carbs_g: float
    daily_target_fat_g: float
    daily_target_protein_g: float
    consumed_today_kcal_before_meal: float = 0.0
    remaining_meals_today: int = Field(default=2, ge=0)


class CompensationOptionPlan(BaseModel):
    strategy: str  # "same_day" | "three_days"
    label: str
    horizon_days: int
    daily_kcal_delta: float
    daily_carbs_delta_g: float
    daily_fat_delta_g: float
    daily_protein_delta_g: float
    per_remaining_meal_kcal_delta: float
    adjusted_daily_kcal: float
    adjusted_daily_carbs_g: float
    adjusted_daily_fat_g: float
    adjusted_daily_protein_g: float
    safety_floor_applied: bool
    safety_note: Optional[str] = None


class MealExcessSimulationResponse(BaseModel):
    should_trigger: bool
    trigger_reason: Optional[str] = None
    excess_percent: float
    excess_kcal: float
    excess_carbs_g: float
    excess_fat_g: float
    excess_protein_g: float
    option_a_same_day: Optional[CompensationOptionPlan] = None
    option_b_three_days: Optional[CompensationOptionPlan] = None


def _build_safe_plan(
    req: MealExcessSimulationRequest,
    excess_kcal: float,
    strategy: str,
    horizon_days: int,
    label: str,
) -> CompensationOptionPlan:
    raw_daily_cut = excess_kcal / float(horizon_days)

    # Pisos de segurança nutricional
    kcal_floor = max(1200.0, req.daily_target_kcal * 0.75)
    max_safe_daily_cut = max(0.0, req.daily_target_kcal - kcal_floor)

    safety_floor_applied = False
    notes: List[str] = []

    effective_daily_cut = min(raw_daily_cut, max_safe_daily_cut)
    if effective_daily_cut < raw_daily_cut - 1.0:
        safety_floor_applied = True
        notes.append(
            "Corte limitado automaticamente para preservar seu piso calórico seguro."
        )

    # Distribui 65% em carboidratos (4 kcal/g) e 35% em gorduras (9 kcal/g), preservando proteína
    target_carb_kcal_cut = effective_daily_cut * 0.65
    target_fat_kcal_cut = effective_daily_cut * 0.35

    carb_floor = max(80.0, req.daily_target_carbs_g * 0.55)
    fat_floor = max(35.0, req.daily_target_fat_g * 0.65)

    max_carb_cut_g = max(0.0, req.daily_target_carbs_g - carb_floor)
    max_fat_cut_g = max(0.0, req.daily_target_fat_g - fat_floor)

    carb_cut_g = min(target_carb_kcal_cut / 4.0, max_carb_cut_g)
    fat_cut_g = min(target_fat_kcal_cut / 9.0, max_fat_cut_g)

    # Se um macro atingiu o piso, transfere o restante ao outro macro dentro do limite seguro
    achieved_kcal = (carb_cut_g * 4.0) + (fat_cut_g * 9.0)
    unallocated_kcal = max(0.0, effective_daily_cut - achieved_kcal)

    if unallocated_kcal > 4.0 and carb_cut_g < max_carb_cut_g:
        extra_carb = min(unallocated_kcal / 4.0, max_carb_cut_g - carb_cut_g)
        carb_cut_g += extra_carb
        unallocated_kcal -= extra_carb * 4.0

    if unallocated_kcal > 9.0 and fat_cut_g < max_fat_cut_g:
        extra_fat = min(unallocated_kcal / 9.0, max_fat_cut_g - fat_cut_g)
        fat_cut_g += extra_fat
        unallocated_kcal -= extra_fat * 9.0

    if unallocated_kcal > 15.0 and not safety_floor_applied:
        safety_floor_applied = True
        notes.append(
            "Proteínas preservadas e pisos de carboidratos/gorduras mantidos."
        )

    final_daily_cut = round((carb_cut_g * 4.0) + (fat_cut_g * 9.0), 1)
    meals_divisor = max(1, req.remaining_meals_today) if strategy == "same_day" else 1

    return CompensationOptionPlan(
        strategy=strategy,
        label=label,
        horizon_days=horizon_days,
        daily_kcal_delta=-final_daily_cut,
        daily_carbs_delta_g=-round(carb_cut_g, 1),
        daily_fat_delta_g=-round(fat_cut_g, 1),
        daily_protein_delta_g=0.0,
        per_remaining_meal_kcal_delta=-round(final_daily_cut / meals_divisor, 1),
        adjusted_daily_kcal=round(req.daily_target_kcal - final_daily_cut, 1),
        adjusted_daily_carbs_g=round(req.daily_target_carbs_g - carb_cut_g, 1),
        adjusted_daily_fat_g=round(req.daily_target_fat_g - fat_cut_g, 1),
        adjusted_daily_protein_g=round(req.daily_target_protein_g, 1),
        safety_floor_applied=safety_floor_applied,
        safety_note=" ".join(notes) if notes else None,
    )


def evaluate_meal_excess(req: MealExcessSimulationRequest) -> MealExcessSimulationResponse:
    excess_kcal = max(0.0, req.actual_meal_kcal - req.planned_meal_kcal)
    excess_carbs = max(0.0, req.actual_meal_carbs_g - req.planned_meal_carbs_g)
    excess_fat = max(0.0, req.actual_meal_fat_g - req.planned_meal_fat_g)
    excess_protein = max(0.0, req.actual_meal_protein_g - req.planned_meal_protein_g)

    meal_ratio = (
        (excess_kcal / req.planned_meal_kcal) * 100.0
        if req.planned_meal_kcal > 0
        else 0.0
    )
    macro_ratios = [
        (excess_carbs / req.planned_meal_carbs_g) * 100.0 if req.planned_meal_carbs_g > 0 else 0.0,
        (excess_fat / req.planned_meal_fat_g) * 100.0 if req.planned_meal_fat_g > 0 else 0.0,
    ]
    projected_day_kcal = req.consumed_today_kcal_before_meal + req.actual_meal_kcal
    daily_over_ratio = (
        ((projected_day_kcal - req.daily_target_kcal) / req.daily_target_kcal) * 100.0
        if req.daily_target_kcal > 0 and projected_day_kcal > req.daily_target_kcal
        else 0.0
    )

    peak_excess_percent = round(max(meal_ratio, max(macro_ratios), daily_over_ratio), 1)
    should_trigger = peak_excess_percent > 25.0 and excess_kcal >= 80.0

    if not should_trigger:
        return MealExcessSimulationResponse(
            should_trigger=False,
            excess_percent=peak_excess_percent,
            excess_kcal=round(excess_kcal, 1),
            excess_carbs_g=round(excess_carbs, 1),
            excess_fat_g=round(excess_fat, 1),
            excess_protein_g=round(excess_protein, 1),
        )

    option_a = None
    if req.remaining_meals_today >= 1:
        option_a = _build_safe_plan(
            req=req,
            excess_kcal=excess_kcal,
            strategy="same_day",
            horizon_days=1,
            label="Diluir Hoje",
        )

    option_b = _build_safe_plan(
        req=req,
        excess_kcal=excess_kcal,
        strategy="three_days",
        horizon_days=3,
        label="Diluir em 3 Dias",
    )

    reason = (
        f"Refeição {peak_excess_percent:.0f}% acima do planejado "
        f"(+{excess_kcal:.0f} kcal)."
    )

    return MealExcessSimulationResponse(
        should_trigger=True,
        trigger_reason=reason,
        excess_percent=peak_excess_percent,
        excess_kcal=round(excess_kcal, 1),
        excess_carbs_g=round(excess_carbs, 1),
        excess_fat_g=round(excess_fat, 1),
        excess_protein_g=round(excess_protein, 1),
        option_a_same_day=option_a,
        option_b_three_days=option_b,
    )