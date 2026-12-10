from datetime import datetime, timezone
import json
import re
import traceback
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import Session, select

router = APIRouter()


def _parse_int(raw: Any, default: int = 0) -> int:
    if raw is None:
        return default
    if isinstance(raw, (int, float)):
        return int(round(float(raw)))
    m = re.search(r"-?\d+", str(raw))
    return int(m.group(0)) if m else default


def _parse_float(raw: Any, default: float = 0.0) -> float:
    if raw is None:
        return default
    if isinstance(raw, (int, float)):
        return float(raw)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(raw))
    if not m:
        return default
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return default


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _extract_protocol_parts(proto: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(proto, dict):
        return {
            "workouts": [],
            "meals": [],
            "training_strategy": "",
            "nutrition_strategy": "",
            "comparative_summary": "",
            "coach_observation": "",
        }

    workout_node = proto.get("workout") if isinstance(proto.get("workout"), dict) else {}
    nutrition_node = proto.get("nutrition") if isinstance(proto.get("nutrition"), dict) else {}

    raw_days = (
        workout_node.get("days")
        or workout_node.get("workouts")
        or proto.get("workouts")
        or proto.get("workout_days")
        or []
    )
    workouts_out: List[Dict[str, Any]] = []
    if isinstance(raw_days, list):
        for idx, d in enumerate(raw_days):
            if not isinstance(d, dict):
                continue
            code = str(d.get("code") or d.get("day_code") or chr(65 + (idx % 26)))
            title = str(d.get("title") or d.get("focus") or f"Treino {code}")
            raw_exs = d.get("exercises") or d.get("items") or []
            exs_out = []
            if isinstance(raw_exs, list):
                for ex in raw_exs:
                    if not isinstance(ex, dict):
                        continue
                    exs_out.append({
                        "name": str(ex.get("name") or ex.get("exercise") or "Exercicio"),
                        "muscle_group": str(ex.get("muscle_group") or ex.get("muscleGroup") or "Geral"),
                        "sets": str(ex.get("sets") or "3"),
                        "reps": str(ex.get("reps") or "10-12"),
                        "load_kg": str(ex.get("load_kg") or ex.get("loadKg") or ex.get("load") or "Moderada"),
                        "rir": str(ex.get("rir") or "2"),
                        "cadence": str(ex.get("cadence") or "2020"),
                        "rest_sec": _parse_int(ex.get("rest_sec") or ex.get("restSec") or 60, 60),
                        "notes": str(ex.get("notes") or ex.get("focus") or ""),
                        "completed": bool(ex.get("completed", False)),
                    })
            workouts_out.append({"code": code, "title": title, "exercises": exs_out})

    raw_meals = nutrition_node.get("meals") or proto.get("meals") or []
    meals_out: List[Dict[str, Any]] = []
    if isinstance(raw_meals, list):
        for idx, m in enumerate(raw_meals):
            if not isinstance(m, dict):
                continue
            foods_raw = m.get("foods") or m.get("items") or []
            foods = [str(f).strip() for f in foods_raw if str(f).strip()] if isinstance(foods_raw, list) else []
            meals_out.append({
                "time": str(m.get("time") or f"{8 + idx * 3:02d}:00"),
                "title": str(m.get("title") or m.get("name") or f"Refeicao {idx + 1}"),
                "kcal": _parse_int(m.get("kcal") or m.get("calories") or 0),
                "protein_g": _parse_int(m.get("protein_g") or m.get("protein") or 0),
                "carbs_g": _parse_int(m.get("carbs_g") or m.get("carbs") or 0),
                "fat_g": _parse_int(m.get("fat_g") or m.get("fat") or 0),
                "foods": foods,
            })

    return {
        "workouts": workouts_out,
        "meals": meals_out,
        "training_strategy": str(workout_node.get("strategy") or proto.get("training_strategy") or ""),
        "nutrition_strategy": str(nutrition_node.get("strategy") or proto.get("nutrition_strategy") or ""),
        "comparative_summary": str(proto.get("comparative_analysis") or proto.get("comparative_summary") or ""),
        "coach_observation": str(proto.get("coach_observation") or ""),
    }



def _fetch_presence_map(emails: set[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    if not emails:
        return result
    try:
        from sqlmodel import Session, select
        from app.gps_checkin_router import StudentPresence, _gps_engine, _parse_dt_safe

        with Session(_gps_engine) as g_session:
            rows = list(g_session.exec(select(StudentPresence)).all())
            for r in rows:
                em = (getattr(r, "student_email", "") or "").strip().lower()
                if em not in emails:
                    continue
                lw_raw = getattr(r, "last_workout_at", None)
                ls_raw = getattr(r, "last_seen_at", None)
                lw_dt = _parse_dt_safe(lw_raw) if lw_raw else None
                ls_dt = _parse_dt_safe(ls_raw) if ls_raw else None
                result[em] = {
                    "last_workout_at": lw_raw,
                    "last_seen_at": ls_raw,
                    "last_workout_dt": lw_dt,
                    "last_seen_dt": ls_dt,
                }
    except Exception:
        pass
    return result


def build_enriched_coach_students(
    session: Session,
    UserAccount: Any,
    BodyEvaluation: Any,
    DailyLog: Any,
    clean_code: str,
) -> List[Dict[str, Any]]:
    try:
        target_code = (clean_code or "").strip().upper()
        if not target_code:
            alex_coach = session.exec(
                select(UserAccount).where(func.lower(UserAccount.email) == "alexsandro843@gmail.com")
            ).first()
            if alex_coach and getattr(alex_coach, "coach_code", None):
                target_code = str(alex_coach.coach_code).strip().upper()

        if target_code:
            coach_acc = session.exec(
                select(UserAccount).where(func.upper(UserAccount.coach_code) == target_code)
            ).first()
            if coach_acc and (coach_acc.email or "").strip().lower() == "alexsandro843@gmail.com":
                all_students = list(session.exec(select(UserAccount).where(UserAccount.role == "student")).all())
                known_emails = {(u.email or "").strip().lower() for u in all_students}
                changed_links = False
                for u in all_students:
                    if (u.linked_coach_code or "").strip().upper() != target_code:
                        u.linked_coach_code = target_code
                        session.add(u)
                        changed_links = True
                for ev in session.exec(select(BodyEvaluation)).all():
                    ek = (ev.user_key or "").strip().lower()
                    if ek and ek != "alexsandro843@gmail.com" and ek not in known_emails:
                        session.add(UserAccount(
                            email=ek,
                            password_hash="auto_linked",
                            full_name=(ev.user_name or "Aluno FitAI").strip(),
                            role="student",
                            linked_coach_code=target_code,
                        ))
                        known_emails.add(ek)
                        changed_links = True
                if changed_links:
                    session.commit()

        stmt = select(UserAccount).where(UserAccount.role == "student")
        if target_code:
            stmt = stmt.where(func.upper(UserAccount.linked_coach_code) == target_code)

        linked_users = list(session.exec(stmt).all())
        presence_map = _fetch_presence_map({(u.email or '').strip().lower() for u in linked_users if getattr(u, 'email', None)})
        students_out: List[Dict[str, Any]] = []
        now_utc = datetime.now(timezone.utc)

        for st_user in linked_users:
            email_norm = (st_user.email or "").strip().lower()
            if not email_norm:
                continue

            evals = list(
                session.exec(
                    select(BodyEvaluation)
                    .where(func.lower(BodyEvaluation.user_key) == email_norm)
                    .order_by(BodyEvaluation.created_at.desc())
                ).all()
            )

            logs = []
            try:
                log_email_col = getattr(DailyLog, "user_email", None)
                if log_email_col is not None:
                    logs = list(
                        session.exec(
                            select(DailyLog).where(func.lower(log_email_col) == email_norm)
                        ).all()
                    )
            except Exception:
                logs = []

            latest = evals[0] if evals else None
            oldest = evals[-1] if evals else None

            proto_dict: Dict[str, Any] = {}
            if latest and getattr(latest, "protocol_json", None):
                try:
                    parsed = json.loads(latest.protocol_json)
                    if isinstance(parsed, dict):
                        proto_dict = parsed
                except Exception:
                    proto_dict = {}

            extracted = _extract_protocol_parts(proto_dict)
            for ev in evals:
                try:
                    ep = json.loads(getattr(ev, "protocol_json", None) or "{}")
                except Exception:
                    ep = {}
                if isinstance(ep, dict):
                    ex = _extract_protocol_parts(ep)
                    extracted["workouts"] = extracted["workouts"] or ex["workouts"]
                    extracted["meals"] = extracted["meals"] or ex["meals"]
                    extracted["comparative_summary"] = extracted["comparative_summary"] or ex["comparative_summary"]
                    extracted["training_strategy"] = extracted["training_strategy"] or ex["training_strategy"]
                    extracted["nutrition_strategy"] = extracted["nutrition_strategy"] or ex["nutrition_strategy"]
                    extracted["coach_observation"] = extracted["coach_observation"] or ex["coach_observation"]

            score_val = next((int(ev.shape_score) for ev in evals if getattr(ev, "shape_score", None)), 0)
            current_w = _parse_float(getattr(latest, "weight_kg", 0.0), 0.0)
            initial_w = _parse_float(getattr(oldest, "weight_kg", current_w), current_w)
            bf_val = _parse_float(getattr(latest, "bf_percent", 0.0), 0.0)

            evolution_pts: List[Dict[str, Any]] = []
            history_lines: List[str] = []
            for ev in reversed(evals):
                ev_dt = _to_utc(getattr(ev, "created_at", None))
                lbl = ev_dt.strftime("%d/%m") if ev_dt else "Atual"
                w_pt = _parse_float(getattr(ev, "weight_kg", 0.0), 0.0)
                bf_pt = _parse_float(getattr(ev, "bf_percent", 0.0), 0.0)
                if w_pt > 0:
                    evolution_pts.append({"label": lbl, "weight_kg": round(w_pt, 1), "bf_percent": round(bf_pt, 1)})
                history_lines.append(f"{lbl} - Peso {w_pt:.1f}kg | BF {bf_pt:.1f}% | Score {getattr(ev, 'shape_score', 0) or 0}")

            presence_info = presence_map.get(email_norm, {})
            completed_log_items = []
            latest_log_dt = None
            for lg in logs:
                lg_upd = _to_utc(getattr(lg, "updated_at", None))
                if lg_upd and (latest_log_dt is None or lg_upd > latest_log_dt):
                    latest_log_dt = lg_upd
                if bool(getattr(lg, "workout_completed", False)):
                    completed_log_items.append({
                        "date": getattr(lg, "log_date", "") or "",
                        "workout_code": getattr(lg, "workout_code", "") or "Treino concluido",
                        "completed": True,
                    })

            candidate_dts = [
                _to_utc(getattr(latest, "created_at", None)),
                latest_log_dt,
                _to_utc(presence_info.get("last_workout_dt")),
                _to_utc(presence_info.get("last_seen_dt")),
                _to_utc(getattr(st_user, "created_at", None)),
            ]
            valid_dts = [dt for dt in candidate_dts if dt is not None]
            ref_dt = max(valid_dts) if valid_dts else now_utc
            days_inactive = max(0, (now_utc - ref_dt).days)
            completed_workouts = len(completed_log_items) + (1 if presence_info.get("last_workout_dt") and not completed_log_items else 0)
            consistency = min(100, int((completed_workouts / max(1, len(logs))) * 100)) if logs else (100 if (evals or completed_workouts > 0) else 0)
            merged_workouts = list(extracted["workouts"] or [])
            if completed_log_items:
                merged_workouts.append({"completed_logs": completed_log_items})

            students_out.append({
                "id": email_norm,
                "email": email_norm,
                "name": st_user.full_name or (latest.user_name if latest else "Aluno"),
                "coach_code": st_user.linked_coach_code or target_code,
                "goal": getattr(latest, "goal", None) or "Hipertrofia & Definicao",
                "level": getattr(latest, "level", None) or "Intermediario",
                "days_per_week": _parse_int(getattr(latest, "days_per_week", 4), 4),
                "initial_weight_kg": round(initial_w, 1),
                "weight_kg": round(current_w, 1),
                "bf_percent": round(bf_val, 1),
                "shape_score": score_val,
                "consistency_percent": consistency,
                "days_inactive": days_inactive,
                "comparative_summary": extracted["comparative_summary"],
                "training_strategy": extracted["training_strategy"],
                "nutrition_strategy": extracted["nutrition_strategy"],
                "coach_observation": extracted["coach_observation"],
                "workouts": merged_workouts,
                "meals": extracted["meals"],
                "evolution": evolution_pts,
                "history_log": history_lines,
                "user_key": email_norm,
                "user_name": st_user.full_name or "Aluno",
                "latest_weight_kg": round(current_w, 1),
                "latest_bf_percent": f"{bf_val:.1f}%" if latest else "",
                "latest_shape_score": score_val,
                "last_evaluation_at": ref_dt.isoformat(),
                "evaluations_count": len(evals),
            })

        return students_out
    except Exception as exc:
        print("COACH_SYNC_ERROR:", traceback.format_exc())
        return _apply_realtime_presence([{"user_key": "debug_error", "name": str(exc), "workouts": [], "meals": []}])
class CoachStudentUpdatePayload(BaseModel):
    student_email: str
    student_name: Optional[str] = None
    weight_kg: Optional[float] = None
    bf_percent: Optional[float] = None
    coach_observation: Optional[str] = None
    workouts: Optional[List[Dict[str, Any]]] = None
    meals: Optional[List[Dict[str, Any]]] = None
    coach_code: Optional[str] = None


@router.post("/coach/students/update")
def update_coach_student_protocol(payload: CoachStudentUpdatePayload):
    from app.main import BodyEvaluation, UserAccount, engine

    email_norm = payload.student_email.strip().lower()
    if not email_norm:
        raise HTTPException(status_code=400, detail="E-mail do aluno obrigatorio.")

    with Session(engine) as session:
        latest = session.exec(
            select(BodyEvaluation)
            .where(func.lower(BodyEvaluation.user_key) == email_norm)
            .order_by(BodyEvaluation.created_at.desc())
        ).first()

        if latest is None:
            latest = BodyEvaluation(
                user_key=email_norm,
                user_name=payload.student_name or "Aluno",
                weight_kg=payload.weight_kg or 0.0,
                bf_percent=f"{payload.bf_percent:.1f}%" if payload.bf_percent else "",
                shape_score=0,
                goal="Hipertrofia & Definicao",
                level="Intermediario",
                days_per_week=4,
                protocol_json="{}",
            )

        if payload.weight_kg is not None and payload.weight_kg > 0:
            latest.weight_kg = float(payload.weight_kg)
        if payload.bf_percent is not None and payload.bf_percent > 0:
            latest.bf_percent = f"{payload.bf_percent:.1f}%"

        proto: Dict[str, Any] = {}
        try:
            parsed = json.loads(latest.protocol_json or "{}")
            if isinstance(parsed, dict):
                proto = parsed
        except Exception:
            proto = {}

        if payload.coach_observation is not None:
            proto["coach_observation"] = payload.coach_observation.strip()

        if payload.workouts is not None:
            proto["workouts"] = payload.workouts
            if not isinstance(proto.get("workout"), dict):
                proto["workout"] = {}
            proto["workout"]["days"] = payload.workouts

        if payload.meals is not None:
            proto["meals"] = payload.meals
            if not isinstance(proto.get("nutrition"), dict):
                proto["nutrition"] = {}
            proto["nutrition"]["meals"] = payload.meals

        if "coach_code" in payload.model_fields_set:
            raw_cc = (payload.coach_code or "").strip().upper()
            st_acc = session.exec(
                select(UserAccount).where(func.lower(UserAccount.email) == email_norm)
            ).first()
            if not raw_cc:
                if st_acc is not None:
                    st_acc.linked_coach_code = None
                    session.add(st_acc)
            else:
                if st_acc is None:
                    st_acc = UserAccount(
                        email=email_norm,
                        password_hash="auto_linked",
                        full_name=payload.student_name or latest.user_name or "Aluno",
                        role="student",
                        linked_coach_code=raw_cc,
                    )
                else:
                    st_acc.linked_coach_code = raw_cc
                session.add(st_acc)

        latest.protocol_json = json.dumps(proto, ensure_ascii=False)
        session.add(latest)
        session.commit()
        session.refresh(latest)
        return {"status": "ok", "student_email": email_norm}
