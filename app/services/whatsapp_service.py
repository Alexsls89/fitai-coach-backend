import os
from datetime import datetime, timezone
from typing import Literal, Optional
import httpx

MomentType = Literal[
    "refeicoes",
    "treino",
    "meta_calorica",
    "resumo_diario",
    "resumo_semanal",
    "coach_direto",
]


def fix_mojibake_pt(val: str) -> str:
    if not val:
        return val
    out = val
    for enc in ("latin-1", "cp1252"):
        try:
            candidate = out.encode(enc).decode("utf-8")
            if candidate.count("?") + candidate.count("?") < out.count("?") + out.count("?"):
                out = candidate
        except Exception:
            pass
    return out


def normalize_phone_br(phone: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if not digits:
        return ""
    if not digits.startswith("55") and len(digits) in (10, 11):
        digits = f"55{digits}"
    return digits


def build_whatsapp_message(
    moment: MomentType,
    *,
    student_name: str,
    consumed_kcal: int,
    target_kcal: int,
    protein_g: int,
    carbs_g: int,
    fat_g: int,
    water_ml: int,
    target_water_ml: int,
    workout_done: bool,
    validated_days: int,
    coach_note: Optional[str] = None,
) -> str:
    name = (student_name or "Aluno").strip()
    meta = target_kcal if target_kcal >= 500 else 2350
    diff = meta - consumed_kcal

    if diff < 0:
        status_kcal = f"Meta ultrapassada em {abs(diff)} kcal (superávit)."
    elif diff <= 250:
        status_kcal = f"Perto de atingir a meta diária (faltam {diff} kcal)."
    else:
        status_kcal = f"Em déficit calórico (faltam {diff} kcal para a meta)."

    water_l = f"{water_ml / 1000:.2f}L"
    target_water_l = f"{(target_water_ml if target_water_ml > 0 else 2500) / 1000:.1f}L"
    treino_txt = "Concluído hoje" if workout_done else "Pendente hoje — bora treinar"

    if moment == "refeicoes":
        return (
            f"FitAI & Coach • Hora de refeição\n"
            f"Oi, {name}! Lembrete para manter seu plano e bater sua meta.\n"
            f"• Calorias: {consumed_kcal}/{meta} kcal ({status_kcal})\n"
            f"• Macros: P {protein_g}g | C {carbs_g}g | G {fat_g}g\n"
            f"• Água: {water_l} / {target_water_l}"
        )

    if moment == "treino":
        return (
            f"FitAI & Coach • Foco no Treino\n"
            f"Oi, {name}! Constância constrói resultado.\n"
            f"• Status do treino: {treino_txt}\n"
            f"• Treinos validados: {validated_days} dias\n"
            f"• Hidratação: {water_l} / {target_water_l}"
        )

    if moment == "meta_calorica":
        return (
            f"FitAI & Coach • Balanço do Dia\n"
            f"Oi, {name}! {status_kcal}\n"
            f"• Total hoje: {consumed_kcal}/{meta} kcal\n"
            f"• Macros: P {protein_g}g | C {carbs_g}g | G {fat_g}g"
        )

    if moment == "resumo_semanal":
        return (
            f"FitAI & Coach • Fechamento da Semana\n"
            f"Parabéns, {name}! Você concluiu mais um ciclo de acompanhamento.\n"
            f"• Treinos validados: {validated_days} dias\n"
            f"• Último balanço: {consumed_kcal}/{meta} kcal | Água {water_l}/{target_water_l}\n"
            f"Estamos analisando seu desempenho no coach para os próximos ajustes."
        )

    if moment == "coach_direto":
        orientacao = (coach_note or "").strip() or "Mantenha a consistência nas refeições, na água e no treino de hoje."
        return (
            f"FitAI & Coach • Recado do Seu Coach\n"
            f"Oi, {name}! Seu coach revisou seu andamento no app:\n"
            f"\"{orientacao}\"\n"
            f"• Resumo atual: {consumed_kcal}/{meta} kcal | Treino: {treino_txt} | Água: {water_l}"
        )

    return (
        f"FitAI & Coach • Resumo do Dia\n"
        f"Oi, {name}! Veja seu fechamento no app:\n"
        f"• Alimentação: {consumed_kcal}/{meta} kcal ({status_kcal})\n"
        f"• Macros: P {protein_g}g | C {carbs_g}g | G {fat_g}g\n"
        f"• Treino: {treino_txt} ({validated_days} dias validados)\n"
        f"• Água: {water_l} / {target_water_l}"
    )


class WhatsAppDispatcher:
    def __init__(self) -> None:
        self.api_url = (os.getenv("WHATSAPP_API_URL") or "").strip().rstrip("/")
        self.api_token = (os.getenv("WHATSAPP_API_TOKEN") or "").strip()
        self.instance = (os.getenv("WHATSAPP_INSTANCE") or "").strip()
        self._sent_keys: set[str] = set()

    def already_sent_today(self, student_key: str, moment: str) -> bool:
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return f"{student_key}:{day_key}:{moment}" in self._sent_keys

    def mark_sent_today(self, student_key: str, moment: str) -> None:
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._sent_keys.add(f"{student_key}:{day_key}:{moment}")

    async def send_message(
        self,
        *,
        phone: str,
        message: str,
        student_key: Optional[str] = None,
        moment: str = "resumo_diario",
        dedupe_daily: bool = False,
    ) -> dict:
        clean_phone = normalize_phone_br(phone)
        if len(clean_phone) < 12:
            return {"ok": False, "status": "invalid_phone", "detail": "Telefone inv?lido. Use DDD + n?mero."}

        if dedupe_daily and student_key and self.already_sent_today(student_key, moment):
            return {"ok": True, "status": "skipped_duplicate", "phone": clean_phone, "message": message}

        if not self.api_url:
            if student_key:
                self.mark_sent_today(student_key, moment)
            return {
                "ok": True,
                "status": "simulated",
                "phone": clean_phone,
                "message": message,
                "detail": "WHATSAPP_API_URL n?o configurado; mensagem pronta/simulada.",
            }

        provider = (os.getenv("WHATSAPP_PROVIDER") or "evolution").strip().lower()
        headers = {"Content-Type": "application/json"}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
            headers["apikey"] = self.api_token
            headers["Client-Token"] = self.api_token

        if provider == "zapi":
            endpoint = self.api_url
            payload = {"phone": clean_phone, "message": message}
        else:
            endpoint = f"{self.api_url}/message/sendText/{self.instance}" if self.instance else f"{self.api_url}/send"
            payload = {"number": clean_phone, "text": message}

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(endpoint, json=payload, headers=headers)
            resp.raise_for_status()

        if student_key:
            self.mark_sent_today(student_key, moment)

        return {"ok": True, "status": "sent", "phone": clean_phone, "message": fix_mojibake_pt(message)}
