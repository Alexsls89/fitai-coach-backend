from typing import Optional
from sqlmodel import Field, SQLModel


class Alimento(SQLModel, table=True):
    __tablename__ = "alimentos"

    id: Optional[int] = Field(default=None, primary_key=True)
    nome: str = Field(index=True)
    marca: Optional[str] = Field(default=None, index=True)
    categoria: str = Field(default="geral", index=True)
    codigo_barras: Optional[str] = Field(default=None, unique=True, index=True)
    fonte: str = Field(default="MANUAL", index=True)
    porcao_gramas: float = Field(default=100.0)
    calorias_kcal: float = Field(default=0.0)
    proteinas_g: float = Field(default=0.0)
    carboidratos_g: float = Field(default=0.0)
    gorduras_g: float = Field(default=0.0)
    fibras_g: float = Field(default=0.0)


class AlimentoCreate(SQLModel):
    nome: str
    marca: Optional[str] = None
    categoria: str = "manual"
    codigo_barras: Optional[str] = None
    fonte: str = "MANUAL"
    porcao_gramas: float = 100.0
    calorias_kcal: float = 0.0
    proteinas_g: float = 0.0
    carboidratos_g: float = 0.0
    gorduras_g: float = 0.0
    fibras_g: float = 0.0
