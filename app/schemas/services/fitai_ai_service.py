import json
import os
from typing import Any
from google import genai
from google.genai import types
from pydantic import BaseModel, Field


class UrgencyAlert(BaseModel):
    has_alert: bool = False
    level: str = "none"  # none | attention | urgent
    message: str = ""


class BodyEvaluation(BaseModel):
    visual_findings: str = ""
    strengths: list[str] = Field(default_factory=list)
    focus_areas: list[str] = Field(default_factory=list)
    applied_restrictions_and_substances: list[str] = Field(default_factory=list)


class ExercisePrescription(BaseModel):
    name: str
    muscle_group: str
    sets: str
    reps: str
    load_guidance: str
    rest_sec: int = 60
    coach_note: str
    student_explanation: str


class WorkoutSession(BaseModel):
    code: str
    title: str
    why_this_session: str
    exercises: list[ExercisePrescription] = Field(default_factory=list)


class TrainingPlan(BaseModel):
    cycle_rule: str = (
        "Treinos A, B e C são sessões em dias diferentes da semana, nunca no mesmo dia."
    )
    sessions: list[WorkoutSession] = Field(default_factory=list)


class MealPrescription(BaseModel):
    time: str
    title: str
    kcal: int = 0
    protein_g: int = 0
    carbs_g: int = 0
    fat_g: int = 0
    foods: list[str] = Field(default_factory=list)
    why_this_meal: str = ""


class NutritionEvaluation(BaseModel):
    corrective_diagnosis: str = ""
    key_adjustments: list[str] = Field(default_factory=list)
    meals: list[MealPrescription] = Field(default_factory=list)


class FitAiEvaluationResult(BaseModel):
    urgency_alert: UrgencyAlert = Field(default_factory=UrgencyAlert)
    body_evaluation: BodyEvaluation = Field(default_factory=BodyEvaluation)
    training_plan: TrainingPlan = Field(default_factory=TrainingPlan)
    nutrition_evaluation: NutritionEvaluation = Field(default_factory=NutritionEvaluation)


SYSTEM_INSTRUCTION = """
Você é o motor de avaliação, treino e nutrição do FitAI & Coach.
Cumpra estritamente estas regras em TODA resposta:

1. DADOS REAIS DO USUÁRIO: Baseie-se EXCLUSIVAMENTE nos dados, fotos, dores/restrições e substâncias/medicamentos enviados na requisição atual. Nunca assuma condições de outros usuários nem invente dados ausentes.
2. DORES, LESÕES OU CONDIÇÕES OPCIONAIS: Leia tudo o que o usuário escreveu em dores/restrições/limitações. Adapte exercícios, amplitudes, volumes e orientações diretamente ao que ele relatou e registre em "applied_restrictions_and_substances".
3. SUBSTÂNCIAS / MEDICAMENTOS / RECURSOS: Se o usuário citar qualquer substância, medicamento, hormônio ou suplemento, analise de forma objetiva e prática como isso afeta apetite, energia, recuperação, treino e nutrição, aplicando princípios baseados em evidência científica e nutrição esportiva.
4. FOTOS: Analise apenas o que está efetivamente visível nas imagens enviadas, cruzando com os dados e o objetivo do usuário. Nunca trate estimativa visual como diagnóstico médico.
5. TREINOS A, B E C: Deixe explícito que são sessões em dias separados, nunca no mesmo dia.
6. EXPLICAÇÃO DUPLA EM TODOS OS EXERCÍCIOS:
   - "coach_note": justificativa técnica objetiva para o profissional.
   - "student_explanation": explicação clara, simples e humana para o aluno, dizendo o que vai atingir/trabalhar naquele momento e por que esse exercício está no plano dele, sem jargões sem tradução.
7. NUTRIÇÃO CORRETIVA: Faça uma avaliação nutricional corretiva com base em princípios de nutrição baseada em evidências, apontando o que corrigir e por que cada refeição/ajuste existe.
8. URGÊNCIA: Se houver sinal de dor aguda, dormência/sintoma neurológico preocupante ou risco físico, preencha "urgency_alert" com clareza orientando avaliação médica/profissional adequada.
"""


class FitAiService:
    def __init__(self, model_name: str = "gemini-2.5-flash") -> None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY não configurada no ambiente.")
        self.client = genai.Client(api_key=api_key)
        self.model_name = model_name

    def generate_protocol(
        self,
        profile_data: dict[str, Any],
        pains_or_restrictions: str = "",
        substances_or_meds: str = "",
        images: list[tuple[bytes, str]] | None = None,
    ) -> dict[str, Any]:
        contents: list[Any] = []

        if images:
            for idx, (img_bytes, mime_type) in enumerate(images, start=1):
                if img_bytes:
                    contents.append(f"Imagem {idx}:")
                    contents.append(
                        types.Part.from_bytes(
                            data=img_bytes,
                            mime_type=mime_type or "image/jpeg",
                        )
                    )

        prompt_payload = {
            "profile_data": profile_data,
            "pains_or_restrictions": pains_or_restrictions.strip() or "Nenhuma informada",
            "substances_or_meds": substances_or_meds.strip() or "Nenhuma informada",
        }
        contents.append(
            "Dados da avaliação do usuário:\n"
            + json.dumps(prompt_payload, ensure_ascii=False, indent=2)
        )

        response = self.client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                response_schema=FitAiEvaluationResult,
                temperature=0.35,
            ),
        )

        raw_text = (response.text or "").strip()
        if not raw_text:
            raise RuntimeError("A IA retornou uma resposta vazia.")

        parsed = FitAiEvaluationResult.model_validate_json(raw_text)
        return parsed.model_dump()