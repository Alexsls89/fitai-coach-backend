from sqlalchemy import func
from app.routers import alimentos as alimentos_router_mod
from app.gps_checkin_router import router as gps_checkin_router
from app.api.routes import timeline
from app.routers import coach_sync, treinos_videos
import asyncio
import hashlib
import json
import os
import random
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from app.models.macro_adjustment import MacroRouteAdjustment  # noqa: F401
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlmodel import Field, Session, SQLModel, create_engine, select
from app.models.macro_adjustment import MacroRouteAdjustment  # noqa: F401
from app.routers import macro_recalculation

# Carrega .env
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

# IMPORT DIRETO - CORRIGIDO: arquivo está em app/schemas/services/

# IMPORT DIRETO - sem varredura maluca de arquivo
import importlib.util
from app.routes.whatsapp import router as whatsapp_router

# vision_service - está em app/schemas/services/
_vision_path = Path(__file__).resolve().parent / "schemas" / "services" / "vision_service.py"
_vision_spec = importlib.util.spec_from_file_location("vision_service", _vision_path)
vision_service = importlib.util.module_from_spec(_vision_spec)
_vision_spec.loader.exec_module(vision_service)

# fitai_ai_service - TAMBÉM está em app/schemas/services/
_fitai_path = Path(__file__).resolve().parent / "schemas" / "services" / "fitai_ai_service.py"
_fitai_spec = importlib.util.spec_from_file_location("fitai_ai_service", _fitai_path)
_fitai_mod = importlib.util.module_from_spec(_fitai_spec)
_fitai_spec.loader.exec_module(_fitai_mod)
FitAiService = _fitai_mod.FitAiService
ai_service = FitAiService()

if not os.getenv("GEMINI_API_KEY"):
    _k = getattr(getattr(vision_service, "settings", None), "GEMINI_API_KEY", None)
    if _k:
        os.environ["GEMINI_API_KEY"] = str(_k)


# Banco de Dados (SQLite local -> PostgreSQL na nuvem via DATABASE_URL)
_raw_db_url = (
    getattr(getattr(vision_service, "settings", None), "DATABASE_URL", None)
    or os.getenv("DATABASE_URL", "")
    or "sqlite:///./fitai_coach.db"
).strip()

if _raw_db_url.startswith("postgres://"):
    _raw_db_url = _raw_db_url.replace("postgres://", "postgresql://", 1)

_connect_args = {"check_same_thread": False} if _raw_db_url.startswith("sqlite") else {}
engine = create_engine(_raw_db_url, echo=False, connect_args=_connect_args)


# ==============================================================================
# MODELOS DO BANCO DE DADOS (USUÁRIOS + AVALIAÇÕES + LINHA DO TEMPO DIÁRIA)
# ==============================================================================


class UserAccount(SQLModel, table=True):
    __tablename__ = "user_accounts"

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True)
    password_hash: str
    full_name: str
    role: str = Field(default="student")
    coach_code: Optional[str] = Field(default=None, index=True)
    linked_coach_code: Optional[str] = Field(default=None, index=True)
    specialty: Optional[str] = Field(default=None)
    professional_registry: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class BodyEvaluation(SQLModel, table=True):
    __tablename__ = "body_evaluations"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_key: str = Field(index=True)
    user_name: str = Field(default="")
    weight_kg: float = Field(default=0.0)
    height_cm: Optional[float] = Field(default=None)
    bf_percent: str = Field(default="")
    imc: str = Field(default="")
    lean_mass_kg: str = Field(default="")
    fat_mass_kg: str = Field(default="")
    shape_score: int = Field(default=0)
    goal: str = Field(default="")
    level: str = Field(default="")
    days_per_week: int = Field(default=0)
    comparative_summary: str = Field(default="")
    muscle_scores_json: str = Field(default="{}")
    protocol_json: str = Field(default="{}")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DailyLog(SQLModel, table=True):
    __tablename__ = "daily_logs"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_email: str = Field(index=True)
    log_date: str = Field(index=True)  # YYYY-MM-DD
    completed_meal_indices_json: str = Field(default="[]")
    photo_analyzed_meals_json: str = Field(default="{}")
    extra_photo_meals_json: str = Field(default="[]")
    total_kcal: int = Field(default=0)
    total_protein_g: int = Field(default=0)
    total_carbs_g: int = Field(default=0)
    total_fat_g: int = Field(default=0)
    workout_completed: bool = Field(default=False)
    workout_code: str = Field(default="")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def _create_db_tables() -> None:
    from app.models.alimento import Alimento  # noqa: F401
SQLModel.metadata.create_all(engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _create_db_tables()
    print(f"[FitAI DB] Banco conectado e tabelas prontas ({_raw_db_url.split('://')[0]}).")
    yield


app = FastAPI(title="FIT AI & COACH PERFORMANCE LAB API", lifespan=lifespan)
app.include_router(gps_checkin_router)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==============================================================================
# UTILITÁRIOS DE SEGURANÇA, JSON E CÓDIGO DO COACH
# ==============================================================================


def _extract_json_dict(raw_text: str) -> dict:
    if not raw_text:
        return {}
    start_idx = raw_text.find("{")
    end_idx = raw_text.rfind("}")
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        return {}
    try:
        parsed = json.loads(raw_text[start_idx : end_idx + 1])
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _safe_int(raw_val, default: int = 0) -> int:
    if raw_val is None:
        return default
    if isinstance(raw_val, (int, float)):
        return int(round(raw_val))
    cleaned = str(raw_val).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not match:
        return default
    try:
        return int(round(float(match.group(0))))
    except Exception:
        return default


def _hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
    )
    return f"{salt}${dk.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, hex_hash = stored_hash.split("$", 1)
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
        )
        return secrets.compare_digest(dk.hex(), hex_hash)
    except Exception:
        return False


def _generate_unique_coach_code(session: Session) -> str:
    for _ in range(40):
        candidate = f"COACH-{random.randint(100, 999)}"
        exists = session.exec(
            select(UserAccount).where(UserAccount.coach_code == candidate)
        ).first()
        if not exists:
            return candidate
    return f"COACH-{random.randint(1000, 9999)}"


def _serialize_user(user: UserAccount, coach_name: str | None = None) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "coach_code": user.coach_code,
        "linked_coach_code": user.linked_coach_code,
        "linked_coach_name": coach_name,
        "specialty": user.specialty,
        "professional_registry": user.professional_registry,
    }


# ==============================================================================
# ROTAS DE AUTENTICAÇÃO & VÍNCULO COACH ↔ ALUNO
# ==============================================================================


class RegisterPayload(BaseModel):
    full_name: str
    email: str
    password: str
    role: str = "student"
    coach_code: Optional[str] = None
    specialty: Optional[str] = None
    professional_registry: Optional[str] = None


class LoginPayload(BaseModel):
    email: str
    password: str


class LinkCoachPayload(BaseModel):
    student_email: str
    coach_code: str


def _validate_professional_registry(specialty: str, registry: str) -> str:
    clean_reg = registry.strip().upper()
    if not clean_reg:
        raise HTTPException(
            status_code=400,
            detail="Informe seu registro profissional (CREF ou CRN) para criar uma conta de Coach.",
        )

    cref_pattern = re.compile(r"^(CREF[\s\-]?)?\d{4,7}[\s\-]?[GP]/[A-Z]{2}$")
    crn_pattern = re.compile(r"^CRN[\s\-]?\d{1,2}[\s\-/]\d{3,7}(/[A-Z]{1,2})?$")

    spec_lower = specialty.strip().lower()
    parts = [p.strip() for p in re.split(r"[,;+]", clean_reg) if p.strip()]

    if "personal" in spec_lower and "nutri" not in spec_lower:
        if not cref_pattern.match(clean_reg):
            raise HTTPException(
                status_code=400,
                detail="CREF inválido. Use o formato oficial (ex.: CREF 012345-G/PE).",
            )
    elif "nutri" in spec_lower and "personal" not in spec_lower:
        if not crn_pattern.match(clean_reg):
            raise HTTPException(
                status_code=400,
                detail="CRN inválido. Use o formato oficial (ex.: CRN-6 12345).",
            )
    else:
        all_valid = len(parts) > 0 and all(
            cref_pattern.match(p) or crn_pattern.match(p) for p in parts
        )
        if not all_valid:
            raise HTTPException(
                status_code=400,
                detail="Registro inválido. Informe CREF (ex.: CREF 012345-G/PE) ou CRN (ex.: CRN-6 12345).",
            )

    return clean_reg


@app.post("/auth/register")
def register_user(payload: RegisterPayload):
    clean_email = payload.email.strip().lower()
    clean_name = payload.full_name.strip()
    clean_role = payload.role.strip().lower()

    if not clean_name or len(clean_name) < 2:
        raise HTTPException(status_code=400, detail="Informe seu nome completo.")
    if "@" not in clean_email or "." not in clean_email:
        raise HTTPException(status_code=400, detail="Informe um e-mail válido.")
    if len(payload.password.strip()) < 4:
        raise HTTPException(
            status_code=400, detail="A senha deve ter pelo menos 4 caracteres."
        )
    if clean_role not in ("student", "coach"):
        clean_role = "student"

    with Session(engine) as session:
        existing = session.exec(
            select(UserAccount).where(UserAccount.email == clean_email)
        ).first()
        if existing:
            raise HTTPException(
                status_code=409,
                detail="Este e-mail já possui cadastro. Use a opção Entrar.",
            )

        generated_coach_code: str | None = None
        linked_coach: str | None = None
        linked_coach_name: str | None = None
        clean_specialty: str | None = None
        validated_registry: str | None = None

        if clean_role == "coach":
            clean_specialty = (payload.specialty or "").strip() or "Consultoria Completa"
            validated_registry = _validate_professional_registry(
                clean_specialty, payload.professional_registry or ""
            )

            duplicate_registry = session.exec(
                select(UserAccount).where(
                    UserAccount.role == "coach",
                    UserAccount.professional_registry == validated_registry,
                )
            ).first()
            if duplicate_registry:
                raise HTTPException(
                    status_code=409,
                    detail="Este registro profissional (CREF/CRN) já está vinculado a outra conta.",
                )

            generated_coach_code = _generate_unique_coach_code(session)
        else:
            raw_code = (payload.coach_code or "").strip().upper()
            if raw_code:
                coach_user = session.exec(
                    select(UserAccount).where(
                        UserAccount.role == "coach",
                        UserAccount.coach_code == raw_code,
                    )
                ).first()
                if not coach_user:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Código '{raw_code}' não encontrado. Verifique com seu Coach ou deixe em branco.",
                    )
                linked_coach = coach_user.coach_code
                linked_coach_name = coach_user.full_name

        new_user = UserAccount(
            email=clean_email,
            password_hash=_hash_password(payload.password.strip()),
            full_name=clean_name,
            role=clean_role,
            coach_code=generated_coach_code,
            linked_coach_code=linked_coach,
            specialty=clean_specialty,
            professional_registry=validated_registry,
        )
        session.add(new_user)
        session.commit()
        session.refresh(new_user)

        return {
            "message": "Conta criada com sucesso!",
            "user": _serialize_user(new_user, coach_name=linked_coach_name),
        }


@app.post("/auth/login")
def login_user(payload: LoginPayload):
    clean_email = payload.email.strip().lower()
    with Session(engine) as session:
        user = session.exec(
            select(UserAccount).where(UserAccount.email == clean_email)
        ).first()
        if not user or not _verify_password(payload.password.strip(), user.password_hash):
            raise HTTPException(
                status_code=401,
                detail="E-mail ou senha incorretos. Verifique seus dados ou crie uma conta.",
            )

        linked_coach_name: str | None = None
        if user.linked_coach_code:
            coach_user = session.exec(
                select(UserAccount).where(
                    UserAccount.coach_code == user.linked_coach_code
                )
            ).first()
            if coach_user:
                linked_coach_name = coach_user.full_name

        return {
            "message": "Login realizado com sucesso!",
            "user": _serialize_user(user, coach_name=linked_coach_name),
        }


@app.post("/student/link-coach")
def link_student_to_coach(payload: LinkCoachPayload):
    clean_email = payload.student_email.strip().lower()
    raw_code = payload.coach_code.strip().upper()

    with Session(engine) as session:
        student = session.exec(
            select(UserAccount).where(UserAccount.email == clean_email)
        ).first()
        if not student:
            raise HTTPException(status_code=404, detail="Aluno não encontrado.")

        coach = session.exec(
            select(UserAccount).where(
                UserAccount.role == "coach",
                UserAccount.coach_code == raw_code,
            )
        ).first()
        if not coach:
            raise HTTPException(
                status_code=404,
                detail=f"Nenhum Coach encontrado com o código '{raw_code}'.",
            )

        student.linked_coach_code = coach.coach_code
        session.add(student)
        session.commit()
        session.refresh(student)

        return {
            "message": f"Vinculado com sucesso ao profissional {coach.full_name}!",
            "user": _serialize_user(student, coach_name=coach.full_name),
        }


# ==============================================================================
# HISTÓRICO DE AVALIAÇÕES E VISÃO DO COACH
# ==============================================================================


def _format_history_lines(records: list[BodyEvaluation]) -> str:
    if not records:
        return ""
    lines: list[str] = []
    for rec in records:
        date_str = rec.created_at.strftime("%d/%m/%Y")
        try:
            scores = json.loads(rec.muscle_scores_json or "{}")
            scores_txt = ", ".join(f"{k}: {v}/10" for k, v in scores.items())
        except Exception:
            scores_txt = ""
        lines.append(
            f"- Data {date_str} | Peso: {rec.weight_kg:.1f}kg | BF: {rec.bf_percent} | "
            f"Massa Magra: {rec.lean_mass_kg} | Massa Gorda: {rec.fat_mass_kg} | "
            f"Score: {rec.shape_score}/100 | Notas: [{scores_txt}] | Parecer: {(rec.comparative_summary or '')[:180]}"
        )
    return "\n".join(lines)


def _extract_and_save_evaluation(
    user_key: str,
    user_name: str,
    weight_kg: float,
    height_cm: float | None,
    goal: str,
    level: str,
    days_per_week: int,
    raw_json_text: str,
) -> BodyEvaluation:
    decoded = _extract_json_dict(raw_json_text)

    kpis = decoded.get("kpis") if isinstance(decoded.get("kpis"), dict) else {}
    shape_score = _safe_int(decoded.get("shape_score"), 0)
    bf_percent = str(kpis.get("bf_percent") or "")
    imc_val = str(kpis.get("imc") or "")
    lean_mass = str(kpis.get("massa_magra_kg") or "")
    fat_mass = str(kpis.get("massa_gorda_kg") or "")
    comp_summary = str(decoded.get("comparative_analysis") or "")

    muscle_scores: dict[str, int] = {}
    if isinstance(decoded.get("muscles"), list):
        for m in decoded["muscles"]:
            if isinstance(m, dict) and m.get("name"):
                score_val = _safe_int(m.get("score"), 0)
                if score_val > 0:
                    muscle_scores[str(m["name"])] = score_val

    record = BodyEvaluation(
        user_key=user_key,
        user_name=user_name,
        weight_kg=weight_kg,
        height_cm=height_cm,
        bf_percent=bf_percent,
        imc=imc_val,
        lean_mass_kg=lean_mass,
        fat_mass_kg=fat_mass,
        shape_score=shape_score,
        goal=goal,
        level=level,
        days_per_week=days_per_week,
        comparative_summary=comp_summary,
        muscle_scores_json=json.dumps(muscle_scores, ensure_ascii=False),
        protocol_json=json.dumps(decoded, ensure_ascii=False) if decoded else raw_json_text,
    )

    with Session(engine) as session:
        session.add(record)
        session.commit()
        session.refresh(record)

    return record


@app.get("/")
def health_check():
    return {
        "status": "online",
        "service": "FIT AI & COACH PERFORMANCE LAB",
        "database": _raw_db_url.split("://")[0],
    }


@app.get("/body-vision/history")
@app.get("/api/v1/body-vision/history")
def get_body_history(
    user_email: str = Query(default=""),
):
    user_key = user_email.strip().lower()
    if not user_key:
        return {"user_key": "", "count": 0, "evaluations": [], "latest_protocol": None}

    with Session(engine) as session:
        stmt = (
            select(BodyEvaluation)
            .where(BodyEvaluation.user_key == user_key)
            .order_by(BodyEvaluation.created_at.asc())
        )
        records = list(session.exec(stmt).all())

    history_items = []
    for rec in records:
        try:
            scores = json.loads(rec.muscle_scores_json or "{}")
        except Exception:
            scores = {}
        history_items.append(
            {
                "id": rec.id,
                "date": rec.created_at.isoformat(),
                "weight_kg": rec.weight_kg,
                "height_cm": rec.height_cm,
                "bf_percent": rec.bf_percent,
                "imc": rec.imc,
                "lean_mass_kg": rec.lean_mass_kg,
                "fat_mass_kg": rec.fat_mass_kg,
                "shape_score": rec.shape_score,
                "comparative_summary": rec.comparative_summary,
                "muscle_scores": scores,
            }
        )

    latest_protocol = None
    if records and records[-1].protocol_json:
        try:
            latest_protocol = json.loads(records[-1].protocol_json)
        except Exception:
            latest_protocol = None

    return {
        "user_key": user_key,
        "count": len(history_items),
        "evaluations": history_items,
        "latest_protocol": latest_protocol,
    }


@app.get("/coach/students")
def list_coach_students(coach_code: Optional[str] = Query(default=None)):
    clean_code = (coach_code or "").strip().upper()
    with Session(engine) as session:
        students_out = coach_sync.build_enriched_coach_students(
            session=session,
            UserAccount=UserAccount,
            BodyEvaluation=BodyEvaluation,
            DailyLog=DailyLog,
            clean_code=clean_code,
        )
        return {"coach_code": clean_code, "students": students_out}

        stmt = select(BodyEvaluation).order_by(BodyEvaluation.created_at.desc())
        all_evals = list(session.exec(stmt).all())

    by_user: dict[str, dict] = {}
    for ev in all_evals:
        if ev.user_key not in by_user:
            by_user[ev.user_key] = {
                "user_key": ev.user_key,
                "user_name": ev.user_name,
                "latest_weight_kg": ev.weight_kg,
                "latest_bf_percent": ev.bf_percent,
                "latest_shape_score": ev.shape_score,
                "goal": ev.goal,
                "level": ev.level,
                "days_per_week": ev.days_per_week,
                "last_evaluation_at": ev.created_at.isoformat(),
                "evaluations_count": 1,
            }
        else:
            by_user[ev.user_key]["evaluations_count"] += 1

    return {"students": list(by_user.values())}


# ==============================================================================
# LINHA DO TEMPO DIÁRIA (DIETA, MACROS E TREINO SALVOS POR DATA)
# ==============================================================================


class DailyLogPayload(BaseModel):
    user_email: str
    date: str
    completed_meal_indices: list[int] = []
    photo_analyzed_meals: dict = {}
    extra_photo_meals: list[dict] = []
    total_kcal: int = 0
    total_protein_g: int = 0
    total_carbs_g: int = 0
    total_fat_g: int = 0
    workout_completed: bool = False
    workout_code: str = ""


def _serialize_daily_log(row: DailyLog) -> dict:
    try:
        completed = json.loads(row.completed_meal_indices_json or "[]")
    except Exception:
        completed = []
    try:
        photo_meals = json.loads(row.photo_analyzed_meals_json or "{}")
    except Exception:
        photo_meals = {}
    try:
        extra_meals = json.loads(row.extra_photo_meals_json or "[]")
    except Exception:
        extra_meals = []

    return {
        "date": row.log_date,
        "completed_meal_indices": completed,
        "photo_analyzed_meals": photo_meals,
        "extra_photo_meals": extra_meals,
        "total_kcal": row.total_kcal,
        "total_protein_g": row.total_protein_g,
        "total_carbs_g": row.total_carbs_g,
        "total_fat_g": row.total_fat_g,
        "workout_completed": row.workout_completed,
        "workout_code": row.workout_code,
    }


@app.get("/daily-log")
@app.get("/api/daily-log")
@app.get("/api/v1/daily-log")
def get_daily_log(
    user_email: str = Query(default=""),
    date: str = Query(default=""),
):
    clean_email = user_email.strip().lower()
    clean_date = date.strip()
    if not clean_email or not clean_date:
        return {
            "user_email": clean_email,
            "date": clean_date,
            "active_dates": [],
            "log": None,
        }

    with Session(engine) as session:
        all_rows = list(
            session.exec(
                select(DailyLog).where(DailyLog.user_email == clean_email)
            ).all()
        )

    active_dates: list[str] = []
    selected_row: DailyLog | None = None

    for row in all_rows:
        if row.log_date == clean_date:
            selected_row = row
        try:
            has_meals = len(json.loads(row.completed_meal_indices_json or "[]")) > 0
        except Exception:
            has_meals = False
        if has_meals or row.total_kcal > 0 or row.workout_completed:
            active_dates.append(row.log_date)

    return {
        "user_email": clean_email,
        "date": clean_date,
        "active_dates": sorted(set(active_dates)),
        "log": _serialize_daily_log(selected_row) if selected_row else None,
    }


@app.post("/daily-log")
@app.post("/api/daily-log")
@app.post("/api/v1/daily-log")
def save_daily_log(payload: DailyLogPayload):
    clean_email = payload.user_email.strip().lower()
    clean_date = payload.date.strip()
    if not clean_email or not clean_date:
        raise HTTPException(status_code=400, detail="Informe user_email e date.")

    with Session(engine) as session:
        existing = session.exec(
            select(DailyLog).where(
                DailyLog.user_email == clean_email,
                DailyLog.log_date == clean_date,
            )
        ).first()

        if existing is None:
            existing = DailyLog(
                user_email=clean_email,
                log_date=clean_date,
            )

        existing.completed_meal_indices_json = json.dumps(
            payload.completed_meal_indices, ensure_ascii=False
        )
        existing.photo_analyzed_meals_json = json.dumps(
            payload.photo_analyzed_meals, ensure_ascii=False
        )
        existing.extra_photo_meals_json = json.dumps(
            payload.extra_photo_meals, ensure_ascii=False
        )
        existing.total_kcal = payload.total_kcal
        existing.total_protein_g = payload.total_protein_g
        existing.total_carbs_g = payload.total_carbs_g
        existing.total_fat_g = payload.total_fat_g
        existing.workout_completed = payload.workout_completed
        existing.workout_code = payload.workout_code
        existing.updated_at = datetime.now(timezone.utc)

        session.add(existing)
        session.commit()
        session.refresh(existing)

        return {
            "message": "Registro diário salvo com sucesso.",
            "log": _serialize_daily_log(existing),
        }




class DailyNutritionAiPayload(BaseModel):
    user_email: str = ""
    date: str = ""
    target_kcal: int = 0
    target_protein_g: int = 0
    target_carbs_g: int = 0
    target_fat_g: int = 0
    target_water_ml: int = 2500
    consumed_kcal: int = 0
    consumed_protein_g: int = 0
    consumed_carbs_g: int = 0
    consumed_fat_g: int = 0
    water_ml: int = 0
    entries: list[dict] = []


@app.post("/api/nutrition/analyze-day")
async def analyze_nutrition_day_ai(payload: DailyNutritionAiPayload):
    from app.schemas.services.vision_service import _execute_multimodal_with_fresh_clients

    diff_kcal = payload.consumed_kcal - payload.target_kcal if payload.target_kcal > 0 else 0
    status_hint = (
        "superavit" if (payload.target_kcal > 0 and diff_kcal > 50)
        else ("no_alvo" if (payload.target_kcal > 0 and abs(diff_kcal) <= 50) else "deficit")
    )

    prompt = (
        "Voc? ? um nutricionista e coach esportivo de alta performance. "
        "Analise os dados reais do dia do aluno e responda EXCLUSIVAMENTE em JSON v?lido "
        'com as chaves: "status_label", "advice", "next_step". '
        "N?o use mensagens prontas gen?ricas; baseie-se nos n?meros e itens reais abaixo.\n"
        f"Meta di?ria: {payload.target_kcal} kcal | P {payload.target_protein_g}g | "
        f"C {payload.target_carbs_g}g | G {payload.target_fat_g}g | ?gua meta: {payload.target_water_ml} ml.\n"
        f"Consumido at? agora: {payload.consumed_kcal} kcal | P {payload.consumed_protein_g}g | "
        f"C {payload.consumed_carbs_g}g | G {payload.consumed_fat_g}g | ?gua hoje: {payload.water_ml} ml.\n"
        f"Diferen?a vs meta: {diff_kcal:+d} kcal (indicador: {status_hint}).\n"
        f"Itens lan?ados hoje: {json.dumps(payload.entries, ensure_ascii=False)}"
    )

    try:
        raw_ai = _execute_multimodal_with_fresh_clients(images=[], prompt=prompt)
        parsed = _extract_json_dict(raw_ai)
        status_label = str(parsed.get("status_label") or "").strip()
        advice = str(parsed.get("advice") or "").strip()
        next_step = str(parsed.get("next_step") or "").strip()
        if not advice and raw_ai:
            advice = raw_ai.strip()[:320]
        if not status_label:
            status_label = "Super?vit" if diff_kcal > 50 else "D?ficit"
        combined_advice = f"{advice} {next_step}".strip()
        return {
            "source": "gemini_ai",
            "status_label": status_label,
            "advice": combined_advice,
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Falha na IA nutricional: {exc}")


# ==============================================================================
# ROTAS DE IA MULTIMODAL (SHAPE 360°, TREINO E LEITURA REAL DE PRATO)
# ==============================================================================


@app.post("/api/evaluation/generate")
async def generate_structured_evaluation(
    name: str = Form(""),
    email: str = Form(""),
    goal: str = Form("Hipertrofia & Definição"),
    level: str = Form("Intermediário"),
    days_per_week: int = Form(3),
    weight_kg: float = Form(0.0),
    height_cm: float = Form(0.0),
    age: int = Form(0),
    pains_or_restrictions: str = Form(""),
    substances_or_meds: str = Form(""),
    front_photo: Optional[UploadFile] = File(None),
    back_photo: Optional[UploadFile] = File(None),
    left_photo: Optional[UploadFile] = File(None),
    right_photo: Optional[UploadFile] = File(None),
):
    images: list[tuple[bytes, str]] = []
    for photo in (front_photo, back_photo, left_photo, right_photo):
        if photo is not None:
            raw_bytes = await photo.read()
            if raw_bytes:
                images.append((raw_bytes, photo.content_type or "image/jpeg"))

    profile_data = {
        "name": name,
        "email": email,
        "goal": goal,
        "level": level,
        "days_per_week": days_per_week,
        "weight_kg": weight_kg,
        "height_cm": height_cm,
        "age": age,
    }

    try:
        result = await asyncio.to_thread(
            ai_service.generate_protocol,
            profile_data=profile_data,
            pains_or_restrictions=pains_or_restrictions,
            substances_or_meds=substances_or_meds,
            images=images,
        )
        return {"ok": True, "evaluation": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/body-vision/analyze")
@app.post("/api/v1/body-vision/analyze")
@app.post("/analyze-body-360")
async def analyze_body_360(request: Request):
    import traceback
    try:
        form = await request.form()

        pil_images = []
        for key, value in form.multi_items():
            if hasattr(value, "read"):
                try:
                    data = await value.read()
                    if data:
                        pil_images.append(vision_service._prepare_image(data))
                except Exception as img_exc:
                    print(f"[WARN] Falha ao preparar imagem do campo '{key}': {img_exc}")

        if not pil_images:
            raise HTTPException(
                status_code=400,
                detail="Nenhuma imagem válida foi recebida pelo servidor. Verifique o envio da foto.",
            )

        user_key = str(form.get("user_email") or form.get("user_id") or "").strip().lower()
        if not user_key:
            raise HTTPException(
                status_code=400,
                detail="E-mail do usuário obrigatório para salvar a avaliação.",
            )
        user_name = str(form.get("user_name") or "").strip()

        raw_weight = form.get("weight_kg")
        weight_kg = 0.0
        if raw_weight not in (None, ""):
            try:
                weight_kg = float(str(raw_weight).replace(",", "."))
            except (ValueError, TypeError):
                weight_kg = 0.0

        raw_height = form.get("height_cm")
        height_cm = None
        if raw_height not in (None, ""):
            try:
                height_cm = float(str(raw_height).replace(",", "."))
            except (ValueError, TypeError):
                height_cm = None

        raw_days = form.get("days_per_week")
        try:
            days_per_week = int(raw_days) if raw_days not in (None, "") else 4
        except (ValueError, TypeError):
            days_per_week = 4

        goal = str(form.get("goal") or "Hipertrofia e Definição")
        level = str(form.get("level") or "Intermediário")
        restrictions = str(form.get("restrictions") or "Nenhuma restrição informada")
        substances = str(
            form.get("substances_or_meds") or form.get("medications") or ""
        ).strip()
        uses_mounjaro = str(form.get("uses_mounjaro") or "").lower() in ("true", "1", "sim")
        mounjaro_dose = str(form.get("mounjaro_dose") or "").strip() or None
        coach_code = str(form.get("coach_code") or form.get("linked_coach_code") or "").strip().upper() or None

        with Session(engine) as session:
            if coach_code:
                st_acc = session.exec(
                    select(UserAccount).where(func.lower(UserAccount.email) == user_key)
                ).first()
                if st_acc is None:
                    st_acc = UserAccount(
                        email=user_key,
                        password_hash="auto_linked",
                        full_name=user_name or "Aluno FitAI",
                        role="student",
                        linked_coach_code=coach_code,
                    )
                else:
                    st_acc.linked_coach_code = coach_code
                session.add(st_acc)
                session.commit()

            stmt = (
                select(BodyEvaluation)
                .where(BodyEvaluation.user_key == user_key)
                .order_by(BodyEvaluation.created_at.desc())
                .limit(2)
            )
            past_records = list(reversed(session.exec(stmt).all()))

        db_history_text = _format_history_lines(past_records)
        client_history_text = str(form.get("previous_evaluations") or "").strip()
        combined_history = db_history_text or client_history_text

        def _run_analysis_with_memory() -> dict:
            prompt = vision_service._build_body_prompt(
                angles_count=len(pil_images),
                weight_kg=weight_kg,
                height_cm=height_cm,
                goal=goal,
                level=level,
                days_per_week=days_per_week,
                restrictions=restrictions,
                uses_mounjaro=uses_mounjaro,
                mounjaro_dose=mounjaro_dose,
            )
            prompt += (
                "\n\nREGRAS OBRIGATÓRIAS DE COERÊNCIA E CLAREZA:\n"
                f"- Dores/restrições informadas pelo usuário: {restrictions}\n"
                f"- Substâncias/medicamentos/suplementos informados: {substances or 'Nenhum adicional'}\n"
                "- Treinos A, B e C são sempre sessões em dias diferentes, nunca no mesmo dia.\n"
                "- Todo exercício deve incluir 'coach_note' (técnico) e 'student_explanation' (simples e claro sobre o que vai trabalhar e por que está ali).\n"
                '- "urgency_alert": {"has_alert": false, "level": "none", "message": ""}\n'
                '- "v_taper_analysis": "An?lise objetiva em 1 frase curta (m?x 15 palavras) da propor??o ombro x cintura."\n'
                '- "training_strategy": "Resumo objetivo em 1 frase curta (m?x 15 palavras) da periodiza??o gerada."\n'
                '- "nutrition_strategy": "Resumo objetivo em 1 frase curta (m?x 15 palavras) da estrat?gia alimentar e macros."\n'
            )
            if combined_history:
                prompt += (
                    "\nHISTÓRICO REAL DE AVALIAÇÕES ANTERIORES DESTE ALUNO:\n"
                    f"{combined_history}\n"
                    '- "comparative_analysis": "Comparação detalhada entre as avaliações passadas e a atual: o que melhorou (peso, BF%, pontos fracos) e o que ainda precisa evoluir."\n'
                )
            else:
                prompt += (
                    '- "comparative_analysis": "Primeira avaliação oficial salva no histórico do aluno. Servirá de linha de base para medir evolução de peso, BF% e simetria nos próximos 30 dias."\n'
                )

            raw_json = vision_service._execute_multimodal_with_fresh_clients(
                images=pil_images,
                prompt=prompt,
            )
            saved_rec = _extract_and_save_evaluation(
                user_key=user_key,
                user_name=user_name,
                weight_kg=weight_kg,
                height_cm=height_cm,
                goal=goal,
                level=level,
                days_per_week=days_per_week,
                raw_json_text=raw_json,
            )
            return {
                "analysis_text": raw_json,
                "analysis_markdown": raw_json,
                "evaluation_id": saved_rec.id,
                "history_count": len(past_records) + 1,
            }

        try:
            return await asyncio.to_thread(_run_analysis_with_memory)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[ERROR analyze_body_360]\n{tb}")
        raise HTTPException(status_code=502, detail=f"{type(exc).__name__}: {exc} | {tb[-600:]}") from exc


@app.post("/generate-workout")
async def generate_workout(request: Request):
    form = await request.form()
    goal = str(form.get("goal") or "Hipertrofia & Definição")
    level = str(form.get("level") or "Intermediário")
    restrictions = str(form.get("restrictions") or "Nenhuma restrição")
    substances = str(
        form.get("substances_or_meds") or form.get("medications") or ""
    ).strip()

    raw_days = form.get("days_per_week")
    try:
        days_per_week = int(raw_days) if raw_days not in (None, "") else 4
    except (ValueError, TypeError):
        days_per_week = 4

    prompt = f"""
Você é um Head Coach de Treinamento de Força e Biomecânica.
Gere uma PLANILHA DE TREINO PERSONALIZADA ({days_per_week} divisões: A, B, C...) para:
- Objetivo: {goal}
- Nível: {level}
- Frequência: {days_per_week}x/semana (sessões em dias separados, nunca no mesmo dia)
- Restrições / Lesões / Dores informadas: {restrictions}
- Substâncias / medicamentos / recursos informados: {substances or "Nenhum informado"}

REGRAS OBRIGATÓRIAS:
1. Adapte TODOS os exercícios para respeitar 100% as restrições ({restrictions}) e recursos informados ({substances or "nenhum"}).
2. Cada exercício deve conter: name, muscle_group, sets, reps, load_kg, rir (ex: "RIR 1-2"), cadence (ex: "3010"), rest_sec (inteiro), focus, coach_note (explicação técnica para o coach) e student_explanation (explicação simples e humana para o aluno dizendo o que vai trabalhar naquele momento e por que esse exercício está ali).
3. Responda EXCLUSIVAMENTE em JSON válido (sem blocos ```json):

{{
  "cycle_rule": "Treinos A, B e C são sessões em dias diferentes da semana, nunca no mesmo dia.",
  "strategy_summary": "Explicação técnica de como esta planilha foi montada respeitando nível ({level}), objetivo ({goal}) e restrições ({restrictions}).",
  "workouts": [
    {{
      "day_code": "A",
      "title": "Nome da Divisão A",
      "why_this_session": "Por que este dia existe na divisão.",
      "exercises": [
        {{
          "name": "Nome do Exercício",
          "muscle_group": "GRUPAMENTO ALVO",
          "sets": "4 Séries",
          "reps": "8-10 Reps",
          "load_kg": "Carga progressiva",
          "rir": "RIR 1-2",
          "cadence": "3010",
          "rest_sec": 90,
          "focus": "Instrução técnica detalhada de ângulo, postura e controle.",
          "coach_note": "Justificativa técnica objetiva para o treinador.",
          "student_explanation": "Explicação simples do que vai pegar no corpo agora e por que este exercício está no plano."
        }}
      ]
    }}
  ]
}}
"""

    try:
        workout_text = await asyncio.to_thread(
            vision_service._execute_multimodal_with_fresh_clients,
            images=[],
            prompt=prompt,
        )
        return {"workout_json": workout_text}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/analyze-meal")
@app.post("/nutrition/analyze-meal")
@app.post("/api/v1/nutrition/analyze-meal")
async def analyze_meal(request: Request):
    form = await request.form()
    image_bytes = None

    for key, value in form.multi_items():
        if hasattr(value, "read"):
            data = await value.read()
            if data:
                image_bytes = data
                break

    if not image_bytes:
        raise HTTPException(status_code=400, detail="Nenhuma imagem de refeição enviada.")

    goal = str(form.get("goal") or "").strip()
    description = str(form.get("description") or "").strip()

    def _run_meal_vision() -> dict:
        pil_img = vision_service._prepare_image(image_bytes)
        extra_context = ""
        if goal:
            extra_context += f"\n- Objetivo do paciente: {goal}"
        if description:
            extra_context += f"\n- Observação do paciente: {description}"

        prompt = f"""
Você é um Nutricionista Esportivo e Nutrólogo clínico especialista em composição corporal e tabela TACO/USDA.
Analise a foto deste prato com rigor técnico:{extra_context}

REGRAS OBRIGATÓRIAS:
1. Identifique visualmente TODOS os alimentos reais presentes na foto e estime o peso em gramas de cada item com base no volume aparente do prato/recipiente.
2. Calcule com precisão as calorias totais (kcal), proteínas (protein_g), carboidratos (carbs_g) e gorduras (fat_g) reais somadas de todos os itens.
3. Nunca invente alimentos que não estejam visíveis na foto. Se a imagem não mostrar comida identificável, retorne todos os números como 0 e foods vazio [].
4. Responda EXCLUSIVAMENTE em JSON válido (sem blocos ```json):

{{
  "foods": [
    "150g Peito de Frango Grelhado",
    "130g Arroz Branco Cozido"
  ],
  "kcal": 430,
  "protein_g": 49,
  "carbs_g": 37,
  "fat_g": 8,
  "meal_summary": "Resumo nutricional objetivo da refeição analisada."
}}
"""
        raw_text = vision_service._execute_multimodal_with_fresh_clients(
            images=[pil_img],
            prompt=prompt,
        )
        parsed = _extract_json_dict(raw_text)

        raw_foods = parsed.get("foods")
        foods = (
            [str(item).strip() for item in raw_foods if str(item).strip()]
            if isinstance(raw_foods, list)
            else []
        )
        kcal = _safe_int(parsed.get("kcal") or parsed.get("calories"), 0)
        protein_g = _safe_int(parsed.get("protein_g") or parsed.get("protein"), 0)
        carbs_g = _safe_int(parsed.get("carbs_g") or parsed.get("carbs"), 0)
        fat_g = _safe_int(parsed.get("fat_g") or parsed.get("fat"), 0)
        meal_summary = str(parsed.get("meal_summary") or "").strip()

        return {
            "foods": foods,
            "kcal": kcal,
            "protein_g": protein_g,
            "carbs_g": carbs_g,
            "fat_g": fat_g,
            "meal_summary": meal_summary,
            "raw_analysis": raw_text,
        }

    try:
        return await asyncio.to_thread(_run_meal_vision)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
app.include_router(macro_recalculation.router)
app.include_router(coach_sync.router)
app.include_router(treinos_videos.router)

@app.post("/coach/students/update")
def direct_update_coach_student_protocol(payload: coach_sync.CoachStudentUpdatePayload):
    return coach_sync.update_coach_student_protocol(payload)


app.include_router(timeline.router)

app.include_router(whatsapp_router)
app.include_router(alimentos_router_mod.router)
