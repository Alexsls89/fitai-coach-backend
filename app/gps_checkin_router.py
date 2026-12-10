from sqlalchemy import text
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import Field, Session, SQLModel, create_engine, select


def _resolve_database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        for env_file in (Path(".env"), Path("backend/.env"), Path("../.env")):
            if env_file.exists():
                for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip()
                    if s.startswith("DATABASE_URL=") and not s.startswith("#"):
                        url = s.split("=", 1)[1].strip().strip('"').strip("'")
                        break
            if url:
                break
    if not url:
        url = "sqlite:///./fitai_gps_fallback.db"
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if "+asyncpg" in url:
        url = url.replace("+asyncpg", "")
    return url


_GPS_DB_URL = _resolve_database_url()
_connect_args = {"check_same_thread": False} if _GPS_DB_URL.startswith("sqlite") else {}
_gps_engine = create_engine(_GPS_DB_URL, pool_pre_ping=True, connect_args=_connect_args)


class StudentGymLock(SQLModel, table=True):
    __tablename__ = "student_gym_locks"

    id: Optional[int] = Field(default=None, primary_key=True)
    student_email: str = Field(index=True, unique=True)
    gym_id: str = Field(default="")
    gym_name: str = Field(default="")
    lat: float = Field(default=0.0)
    lng: float = Field(default=0.0)
    radius_meters: float = Field(default=120.0)
    unlocked_by_coach: bool = Field(default=False)
    pending_change_reason: Optional[str] = Field(default=None)
    pending_requested_at: Optional[str] = Field(default=None)
    updated_at: str = Field(default="")


class GpsVerifiedCheckin(SQLModel, table=True):
    __tablename__ = "gps_verified_checkins"

    id: Optional[int] = Field(default=None, primary_key=True)
    student_email: str = Field(index=True)
    gym_name: str = Field(default="")
    distance_m: int = Field(default=0)
    lat: float = Field(default=0.0)
    lng: float = Field(default=0.0)
    verified: bool = Field(default=True)
    timestamp: str = Field(default="")


def init_gps_tables() -> None:
    SQLModel.metadata.create_all(_gps_engine)


init_gps_tables()

router = APIRouter(prefix="/api/gps-checkin", tags=["GPS Check-in"])


class RegisterGymPayload(BaseModel):
    user_email: str
    name: str
    lat: float
    lng: float
    radius_meters: float = 120.0


class UnlockGymPayload(BaseModel):
    user_email: str
    unlocked: bool


class RequestChangePayload(BaseModel):
    user_email: str
    reason: str = ""


class CreateCheckinPayload(BaseModel):
    user_email: str
    gym_name: str
    distance_m: int
    lat: float
    lng: float
    timestamp: Optional[str] = None


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_state(row: Optional[StudentGymLock]) -> dict:
    if row is None or not row.gym_name.strip():
        pending = None
        if row and row.pending_requested_at:
            pending = {
                "requested_at": row.pending_requested_at,
                "reason": row.pending_change_reason or "",
            }
        return {
            "gyms": [],
            "unlocked_by_coach": bool(row.unlocked_by_coach) if row else False,
            "pending_request": pending,
        }

    pending = None
    if row.pending_requested_at:
        pending = {
            "requested_at": row.pending_requested_at,
            "reason": row.pending_change_reason or "",
        }

    return {
        "gyms": [
            {
                "id": row.gym_id or str(row.id or 1),
                "name": row.gym_name,
                "lat": row.lat,
                "lng": row.lng,
                "radiusMeters": row.radius_meters,
            }
        ],
        "unlocked_by_coach": bool(row.unlocked_by_coach),
        "pending_request": pending,
    }


@router.get("/state")
def get_gym_state(student_email: str = Query(default="")):
    email = _norm_email(student_email)
    if not email:
        return {"gyms": [], "unlocked_by_coach": False, "pending_request": None}
    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentGymLock).where(StudentGymLock.student_email == email)
        ).first()
        return _serialize_state(row)


@router.post("/gym")
def upsert_student_gym(payload: RegisterGymPayload):
    email = _norm_email(payload.user_email)
    if not email:
        raise HTTPException(status_code=400, detail="user_email obrigatorio")
    clean_name = payload.name.strip() or "Minha Academia"
    now = _now_iso()

    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentGymLock).where(StudentGymLock.student_email == email)
        ).first()
        if row is None:
            row = StudentGymLock(
                student_email=email,
                gym_id=str(int(datetime.now(timezone.utc).timestamp() * 1000)),
                gym_name=clean_name,
                lat=payload.lat,
                lng=payload.lng,
                radius_meters=payload.radius_meters,
                unlocked_by_coach=False,
                pending_change_reason=None,
                pending_requested_at=None,
                updated_at=now,
            )
            session.add(row)
        else:
            row.gym_name = clean_name
            row.lat = payload.lat
            row.lng = payload.lng
            row.radius_meters = payload.radius_meters
            row.unlocked_by_coach = False
            row.pending_change_reason = None
            row.pending_requested_at = None
            row.updated_at = now
            session.add(row)
        session.commit()
        session.refresh(row)
        return _serialize_state(row)


@router.post("/unlock")
def set_coach_unlock(payload: UnlockGymPayload):
    email = _norm_email(payload.user_email)
    if not email:
        raise HTTPException(status_code=400, detail="user_email obrigatorio")
    now = _now_iso()

    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentGymLock).where(StudentGymLock.student_email == email)
        ).first()
        if row is None:
            row = StudentGymLock(
                student_email=email,
                unlocked_by_coach=payload.unlocked,
                updated_at=now,
            )
        else:
            row.unlocked_by_coach = payload.unlocked
            if payload.unlocked:
                row.pending_change_reason = None
                row.pending_requested_at = None
            row.updated_at = now
        session.add(row)
        session.commit()
        session.refresh(row)
        return _serialize_state(row)


@router.post("/request-change")
def request_gym_change(payload: RequestChangePayload):
    email = _norm_email(payload.user_email)
    if not email:
        raise HTTPException(status_code=400, detail="user_email obrigatorio")
    now = _now_iso()

    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentGymLock).where(StudentGymLock.student_email == email)
        ).first()
        if row is None:
            row = StudentGymLock(
                student_email=email,
                pending_change_reason=payload.reason.strip(),
                pending_requested_at=now,
                updated_at=now,
            )
        else:
            row.pending_change_reason = payload.reason.strip()
            row.pending_requested_at = now
            row.updated_at = now
        session.add(row)
        session.commit()
        session.refresh(row)
        return _serialize_state(row)


@router.post("/checkins")
def record_verified_checkin(payload: CreateCheckinPayload):
    email = _norm_email(payload.user_email)
    if not email:
        raise HTTPException(status_code=400, detail="user_email obrigatorio")
    ts = (payload.timestamp or "").strip() or _now_iso()

    with Session(_gps_engine) as session:
        item = GpsVerifiedCheckin(
            student_email=email,
            gym_name=payload.gym_name.strip() or "Academia",
            distance_m=int(payload.distance_m),
            lat=payload.lat,
            lng=payload.lng,
            verified=True,
            timestamp=ts,
        )
        session.add(item)
        session.commit()
        session.refresh(item)
        return {
            "ok": True,
            "id": item.id,
            "timestamp": item.timestamp,
        }


@router.get("/checkins")
def list_verified_checkins(student_email: str = Query(default="")):
    email = _norm_email(student_email)
    if not email:
        return {"checkins": []}
    with Session(_gps_engine) as session:
        rows = list(
            session.exec(
                select(GpsVerifiedCheckin)
                .where(GpsVerifiedCheckin.student_email == email)
                .order_by(GpsVerifiedCheckin.id.desc())
                .limit(50)
            ).all()
        )
        items = [
            {
                "id": r.id,
                "timestamp": r.timestamp,
                "student_email": r.student_email,
                "gym_name": r.gym_name,
                "distance_m": r.distance_m,
                "lat": r.lat,
                "lng": r.lng,
                "verified": r.verified,
            }
            for r in rows
        ]

        presence = session.exec(
            select(StudentPresence).where(StudentPresence.student_email == email)
        ).first()
        if presence and presence.last_workout_at:
            lw_day = str(presence.last_workout_at)[:10]
            already_listed = any(str(it.get("timestamp", ""))[:10] == lw_day for it in items)
            if not already_listed:
                items.insert(0, {
                    "id": 0,
                    "timestamp": presence.last_workout_at,
                    "student_email": email,
                    "gym_name": "Treino Concluído no App",
                    "distance_m": 0,
                    "lat": 0.0,
                    "lng": 0.0,
                    "verified": True,
                })

        items.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)
        return {"checkins": items}

class StudentPresence(SQLModel, table=True):
    __tablename__ = "student_presence"

    id: Optional[int] = Field(default=None, primary_key=True)
    student_email: str = Field(index=True, unique=True)
    last_seen_at: str = Field(default="")
    last_workout_at: Optional[str] = Field(default=None)


def _ensure_presence_columns() -> None:
    SQLModel.metadata.create_all(_gps_engine)
    try:
        with _gps_engine.begin() as conn:
            conn.execute(text("ALTER TABLE student_presence ADD COLUMN IF NOT EXISTS last_workout_at VARCHAR"))
    except Exception:
        try:
            with _gps_engine.begin() as conn:
                conn.execute(text("ALTER TABLE student_presence ADD COLUMN last_workout_at VARCHAR"))
        except Exception:
            pass


_ensure_presence_columns()


class PingPresencePayload(BaseModel):
    user_email: str


class WorkoutCompletedPayload(BaseModel):
    user_email: str
    completed_at: Optional[str] = None


def _parse_dt_safe(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


@router.post("/ping")
def ping_app_access(payload: PingPresencePayload):
    """Registra apenas abertura do app (para dieta/avaliacao), sem zerar inatividade de treino."""
    clean = _norm_email(payload.user_email)
    if not clean:
        return {"ok": False}
    now = _now_iso()
    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentPresence).where(StudentPresence.student_email == clean)
        ).first()
        if row is None:
            row = StudentPresence(student_email=clean, last_seen_at=now)
        else:
            row.last_seen_at = now
        session.add(row)
        session.commit()
    return {"ok": True, "student_email": clean, "last_seen_at": now}


@router.post("/workout-completed")
def record_workout_completed(payload: WorkoutCompletedPayload):
    """Registra treino realmente concluido pelo aluno, grava no historico e zera inatividade."""
    clean = _norm_email(payload.user_email)
    if not clean:
        return {"ok": False}
    incoming_dt = _parse_dt_safe(payload.completed_at) or datetime.now(timezone.utc)
    ts_iso = incoming_dt.isoformat()
    day_prefix = ts_iso[:10]

    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentPresence).where(StudentPresence.student_email == clean)
        ).first()
        if row is None:
            row = StudentPresence(
                student_email=clean,
                last_seen_at=_now_iso(),
                last_workout_at=ts_iso,
            )
        else:
            prev_dt = _parse_dt_safe(row.last_workout_at)
            if prev_dt is None or incoming_dt > prev_dt:
                row.last_workout_at = ts_iso
            if not row.last_seen_at:
                row.last_seen_at = _now_iso()
        session.add(row)

        existing_day_checkin = session.exec(
            select(GpsVerifiedCheckin)
            .where(GpsVerifiedCheckin.student_email == clean)
            .where(GpsVerifiedCheckin.timestamp.startswith(day_prefix))
        ).first()
        if existing_day_checkin is None:
            session.add(
                GpsVerifiedCheckin(
                    student_email=clean,
                    gym_name="Treino Concluído no App",
                    distance_m=0,
                    lat=0.0,
                    lng=0.0,
                    verified=True,
                    timestamp=ts_iso,
                )
            )

        session.commit()
        session.refresh(row)
        return {
            "ok": True,
            "student_email": clean,
            "last_workout_at": row.last_workout_at,
            "last_seen_at": row.last_seen_at,
        }

@router.get("/presence")
def get_student_presence(student_email: str = Query(default="")):
    clean = _norm_email(student_email)
    if not clean:
        return {"last_seen_at": None, "last_workout_at": None}
    with Session(_gps_engine) as session:
        row = session.exec(
            select(StudentPresence).where(StudentPresence.student_email == clean)
        ).first()
        return {
            "last_seen_at": row.last_seen_at if row else None,
            "last_workout_at": row.last_workout_at if row else None,
        }
