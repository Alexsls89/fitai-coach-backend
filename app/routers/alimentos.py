
def _get_db_engine():
    for mod_name in ("app.db", "app.database", "app.core.db", "app.core.database"):
        try:
            mod = __import__(mod_name, fromlist=["engine"])
            eng = getattr(mod, "engine", None)
            if eng is not None:
                return eng
        except Exception:
            pass
    import sys
    main_mod = sys.modules.get("app.main")
    if main_mod is not None and getattr(main_mod, "engine", None) is not None:
        return getattr(main_mod, "engine")
    raise RuntimeError("Engine do banco de dados nao inicializado.")

import unicodedata
from typing import List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query
from sqlmodel import Session, select

from app.models.alimento import Alimento, AlimentoCreate

router = APIRouter(prefix="/alimentos", tags=["Alimentos"])


def _normalizar_texto(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    sem_acento = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join(sem_acento.lower().strip().split())


def _to_float(val, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        num = float(str(val).replace(",", ".").strip())
        return round(num, 2) if num >= 0 else default
    except Exception:
        return default


def _upsert_alimento(session: Session, dados: AlimentoCreate) -> Alimento:
    nome_limpo = (dados.nome or "").strip()
    if not nome_limpo:
        raise HTTPException(status_code=400, detail="Nome do alimento e obrigatorio.")

    ean_limpo = (dados.codigo_barras or "").strip() or None
    marca_limpa = (dados.marca or "").strip() or None
    categoria_limpa = (dados.categoria or "geral").strip().lower()
    fonte_limpa = (dados.fonte or "MANUAL").strip().upper()
    porcao = _to_float(dados.porcao_gramas, 100.0)
    if porcao <= 0:
        porcao = 100.0

    existente: Optional[Alimento] = None
    if ean_limpo:
        existente = session.exec(
            select(Alimento).where(Alimento.codigo_barras == ean_limpo)
        ).first()

    if existente is None:
        norm_nome = _normalizar_texto(nome_limpo)
        norm_marca = _normalizar_texto(marca_limpa or "")
        candidatos = session.exec(
            select(Alimento).where(Alimento.nome.ilike(f"%{nome_limpo[:20]}%"))
        ).all()
        for c in candidatos:
            if _normalizar_texto(c.nome) == norm_nome and _normalizar_texto(c.marca or "") == norm_marca:
                existente = c
                break

    if existente is not None:
        existente.nome = nome_limpo
        if marca_limpa:
            existente.marca = marca_limpa
        if categoria_limpa:
            existente.categoria = categoria_limpa
        if ean_limpo and not existente.codigo_barras:
            existente.codigo_barras = ean_limpo
        existente.porcao_gramas = porcao
        existente.calorias_kcal = _to_float(dados.calorias_kcal, existente.calorias_kcal)
        existente.proteinas_g = _to_float(dados.proteinas_g, existente.proteinas_g)
        existente.carboidratos_g = _to_float(dados.carboidratos_g, existente.carboidratos_g)
        existente.gorduras_g = _to_float(dados.gorduras_g, existente.gorduras_g)
        existente.fibras_g = _to_float(dados.fibras_g, existente.fibras_g)
        session.add(existente)
        session.commit()
        session.refresh(existente)
        return existente

    novo = Alimento(
        nome=nome_limpo,
        marca=marca_limpa,
        categoria=categoria_limpa,
        codigo_barras=ean_limpo,
        fonte=fonte_limpa,
        porcao_gramas=porcao,
        calorias_kcal=_to_float(dados.calorias_kcal, 0.0),
        proteinas_g=_to_float(dados.proteinas_g, 0.0),
        carboidratos_g=_to_float(dados.carboidratos_g, 0.0),
        gorduras_g=_to_float(dados.gorduras_g, 0.0),
        fibras_g=_to_float(dados.fibras_g, 0.0),
    )
    session.add(novo)
    session.commit()
    session.refresh(novo)
    return novo


def _relevancia(alimento: Alimento, termo_norm: str) -> tuple:
    nome_norm = _normalizar_texto(alimento.nome)
    marca_norm = _normalizar_texto(alimento.marca or "")
    exato = 0 if nome_norm == termo_norm else 1
    comeca = 0 if nome_norm.startswith(termo_norm) else 1
    tem_marca = 0 if marca_norm else 1
    return (exato, comeca, tem_marca, len(nome_norm), alimento.nome.lower())


def _buscar_locais_tolerante_acentos(session: Session, q: str) -> List[Alimento]:
    termo_norm = _normalizar_texto(q)
    if not termo_norm:
        return []
    tokens = [t for t in termo_norm.split(" ") if t]
    todos = session.exec(select(Alimento)).all()
    filtrados: List[Alimento] = []
    for item in todos:
        alvo = f"{_normalizar_texto(item.nome)} {_normalizar_texto(item.marca or '')} {_normalizar_texto(item.categoria)}"
        if all(tok in alvo for tok in tokens):
            filtrados.append(item)
    filtrados.sort(key=lambda a: _relevancia(a, termo_norm))
    return filtrados


def _parse_off_produto(prod: dict, ean_fallback: Optional[str] = None) -> Optional[AlimentoCreate]:
    if not isinstance(prod, dict):
        return None
    nome = (prod.get("product_name_pt") or prod.get("product_name") or "").strip()
    if not nome:
        return None
    nutr = prod.get("nutriments") if isinstance(prod.get("nutriments"), dict) else {}

    kcal = _to_float(
        nutr.get("energy-kcal_100g")
        if nutr.get("energy-kcal_100g") is not None
        else nutr.get("energy-kcal"),
        -1.0,
    )
    if kcal < 0 and nutr.get("energy-kj_100g") is not None:
        kj = _to_float(nutr.get("energy-kj_100g"), -1.0)
        if kj >= 0:
            kcal = round(kj / 4.184, 1)

    prot = _to_float(nutr.get("proteins_100g") if nutr.get("proteins_100g") is not None else nutr.get("proteins"), -1.0)
    carb = _to_float(nutr.get("carbohydrates_100g") if nutr.get("carbohydrates_100g") is not None else nutr.get("carbohydrates"), -1.0)
    fat = _to_float(nutr.get("fat_100g") if nutr.get("fat_100g") is not None else nutr.get("fat"), -1.0)
    fiber = _to_float(nutr.get("fiber_100g") if nutr.get("fiber_100g") is not None else nutr.get("fiber"), 0.0)

    if kcal < 0 and prot < 0 and carb < 0 and fat < 0:
        return None

    marca_raw = (prod.get("brands") or "").split(",")[0].strip() or None
    cat_raw = (prod.get("categories") or "").split(",")[0].strip().lower() or "industrializado"
    ean = (str(prod.get("code") or ean_fallback or "")).strip() or None

    return AlimentoCreate(
        nome=nome[:180],
        marca=marca_raw[:120] if marca_raw else None,
        categoria=cat_raw[:80],
        codigo_barras=ean[:40] if ean else None,
        fonte="OPEN_FOOD_FACTS",
        porcao_gramas=100.0,
        calorias_kcal=max(0.0, kcal),
        proteinas_g=max(0.0, prot),
        carboidratos_g=max(0.0, carb),
        gorduras_g=max(0.0, fat),
        fibras_g=max(0.0, fiber),
    )


@router.get("/buscar", response_model=List[Alimento])
def buscar_alimentos(
    q: str = Query(..., min_length=1, description="Termo de busca"),
    limit: int = Query(30, ge=1, le=100),
):
    termo = q.strip()
    if not termo:
        return []

    with Session(_get_db_engine()) as session:
        locais = _buscar_locais_tolerante_acentos(session, termo)

        if len(locais) < 10:
            url = "https://br.openfoodfacts.org/cgi/search.pl"
            params = {
                "search_terms": termo,
                "search_simple": 1,
                "action": "process",
                "json": 1,
                "page_size": 20,
            }
            try:
                with httpx.Client(timeout=8.0, headers={"User-Agent": "FitAICoach/1.0"}) as client:
                    resp = client.get(url, params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        produtos = data.get("products") if isinstance(data, dict) else []
                        if isinstance(produtos, list):
                            for prod in produtos:
                                parsed = _parse_off_produto(prod)
                                if parsed is not None:
                                    _upsert_alimento(session, parsed)
                            locais = _buscar_locais_tolerante_acentos(session, termo)
            except Exception:
                pass

        return locais[:limit]


@router.get("/ean/{codigo_barras}", response_model=Alimento)
def buscar_por_ean(codigo_barras: str):
    ean = codigo_barras.strip()
    if not ean:
        raise HTTPException(status_code=400, detail="Codigo de barras invalido.")

    with Session(_get_db_engine()) as session:
        existente = session.exec(
            select(Alimento).where(Alimento.codigo_barras == ean)
        ).first()
        if existente is not None:
            return existente

        url = f"https://world.openfoodfacts.org/api/v2/product/{ean}.json"
        try:
            with httpx.Client(timeout=8.0, headers={"User-Agent": "FitAICoach/1.0"}) as client:
                resp = client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("status") == 1 and isinstance(data.get("product"), dict):
                        parsed = _parse_off_produto(data["product"], ean_fallback=ean)
                        if parsed is not None:
                            return _upsert_alimento(session, parsed)
        except Exception:
            pass

        raise HTTPException(status_code=404, detail="Alimento nao encontrado para o codigo de barras informado.")


@router.post("", response_model=Alimento, status_code=201)
def criar_alimento_manual(payload: AlimentoCreate):
    with Session(_get_db_engine()) as session:
        dados = AlimentoCreate(
            nome=payload.nome,
            marca=payload.marca,
            categoria=payload.categoria or "manual",
            codigo_barras=payload.codigo_barras,
            fonte="MANUAL",
            porcao_gramas=payload.porcao_gramas or 100.0,
            calorias_kcal=payload.calorias_kcal,
            proteinas_g=payload.proteinas_g,
            carboidratos_g=payload.carboidratos_g,
            gorduras_g=payload.gorduras_g,
            fibras_g=payload.fibras_g,
        )
        return _upsert_alimento(session, dados)
