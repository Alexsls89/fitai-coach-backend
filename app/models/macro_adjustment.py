from datetime import date, datetime, timezone
from typing import Optional
from sqlmodel import Field, SQLModel


class MacroRouteAdjustment(SQLModel, table=True):
    __tablename__ = "macro_route_adjustments"

    id: Optional[int] = Field(default=None, primary_key=True)
    student_id: str = Field(index=True, max_length=120)
    student_name: str = Field(default="Aluno", max_length=160)
    coach_id: Optional[str] = Field(default=None, index=True, max_length=120)

    meal_id: Optional[str] = Field(default=None, max_length=120)
    meal_name: str = Field(default="Refeição registrada", max_length=160)
    reference_date: date = Field(default_factory=date.today, index=True)

    # Excedente detectado acima do previsto
    excess_kcal: float = Field(default=0.0)
    excess_carbs_g: float = Field(default=0.0)
    excess_fat_g: float = Field(default=0.0)
    excess_protein_g: float = Field(default=0.0)

    # Estratégia: "same_day" (Opção A) ou "three_days" (Opção B)
    strategy: str = Field(max_length=32)
    horizon_days: int = Field(default=1)  # 1 para Opção A, 3 para Opção B

    # Deltas diários aplicados (valores negativos indicam redução suave)
    daily_kcal_delta: float = Field(default=0.0)
    daily_carbs_delta_g: float = Field(default=0.0)
    daily_fat_delta_g: float = Field(default=0.0)
    daily_protein_delta_g: float = Field(default=0.0)

    # Proteção nutricional aplicada
    safety_floor_applied: bool = Field(default=False)
    safety_note: Optional[str] = Field(default=None, max_length=300)

    # Ciclo de vida: "applied" ou "reverted"
    status: str = Field(default="applied", index=True, max_length=24)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reverted_at: Optional[datetime] = Field(default=None)