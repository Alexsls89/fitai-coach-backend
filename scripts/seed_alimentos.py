import pathlib
import sys
from sqlmodel import Session, SQLModel, select

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

def _resolve_engine():
    for mod_name in ("app.db", "app.database", "app.core.db", "app.core.database"):
        try:
            mod = __import__(mod_name, fromlist=["engine"])
            eng = getattr(mod, "engine", None)
            if eng is not None:
                return eng
        except Exception:
            pass
    import app.main as main_mod
    return getattr(main_mod, "engine")

def _resolve_alimento_model():
    for mod_name in ("app.models.alimento", "app.models", "app.routers.alimentos", "app.main"):
        try:
            mod = __import__(mod_name, fromlist=["Alimento"])
            cls = getattr(mod, "Alimento", None)
            if cls is not None:
                return cls
        except Exception:
            pass
    raise RuntimeError("Modelo Alimento nao encontrado.")

ITENS_BASE = [
    ("Arroz branco cozido", "TACO/BR", "cereais", "TACO", 100.0, 128.0, 2.5, 28.1, 0.2, 1.6, None),
    ("Arroz integral cozido", "TACO/BR", "cereais", "TACO", 100.0, 124.0, 2.6, 25.8, 1.0, 2.7, None),
    ("Feijao carioca cozido", "TACO/BR", "leguminosas", "TACO", 100.0, 76.0, 4.8, 13.6, 0.5, 8.5, None),
    ("Feijao preto cozido", "TACO/BR", "leguminosas", "TACO", 100.0, 77.0, 4.5, 14.0, 0.5, 8.4, None),
    ("Peito de frango grelhado", "TACO/BR", "aves", "TACO", 100.0, 159.0, 32.0, 0.0, 2.5, 0.0, None),
    ("Peito de frango cozido desfiado", "TACO/BR", "aves", "TACO", 100.0, 163.0, 31.5, 0.0, 3.2, 0.0, None),
    ("Patinho bovino grelhado", "TACO/BR", "carnes", "TACO", 100.0, 219.0, 35.9, 0.0, 7.3, 0.0, None),
    ("Carne moida patinho refogada", "TACO/BR", "carnes", "TACO", 100.0, 185.0, 29.5, 0.5, 6.8, 0.0, None),
    ("File de tilapia grelhado", "TBCA/BR", "peixes", "TBCA", 100.0, 128.0, 26.2, 0.0, 2.6, 0.0, None),
    ("Ovo de galinha inteiro cozido", "TACO/BR", "ovos", "TACO", 100.0, 146.0, 13.3, 0.6, 9.5, 0.0, None),
    ("Clara de ovo cozida", "TBCA/BR", "ovos", "TBCA", 100.0, 52.0, 10.9, 0.7, 0.2, 0.0, None),
    ("Cuscuz de milho cozido", "TACO/BR", "cereais", "TACO", 100.0, 113.0, 2.2, 25.3, 0.7, 2.1, None),
    ("Flocao de milho pre-cozido", "BR", "cereais", "BR", 100.0, 353.0, 7.8, 79.0, 1.4, 5.2, None),
    ("Pao frances", "TACO/BR", "panificacao", "TACO", 100.0, 300.0, 8.0, 58.6, 3.1, 2.3, None),
    ("Pao de forma integral", "TBCA/BR", "panificacao", "TBCA", 100.0, 253.0, 9.4, 43.3, 3.7, 6.9, None),
    ("Tapioca goma hidratada", "BR", "panificacao", "BR", 100.0, 240.0, 0.2, 59.8, 0.0, 0.4, None),
    ("Batata doce cozida", "TACO/BR", "tuberculos", "TACO", 100.0, 77.0, 0.6, 18.4, 0.1, 2.2, None),
    ("Batata inglesa cozida", "TACO/BR", "tuberculos", "TACO", 100.0, 52.0, 1.2, 11.9, 0.1, 1.3, None),
    ("Mandioca macaxeira cozida", "TACO/BR", "tuberculos", "TACO", 100.0, 125.0, 0.6, 30.1, 0.3, 1.6, None),
    ("Aveia em flocos", "TACO/BR", "cereais", "TACO", 100.0, 394.0, 13.9, 66.6, 8.5, 9.1, None),
    ("Banana prata", "TACO/BR", "frutas", "TACO", 100.0, 98.0, 1.3, 26.0, 0.1, 2.0, None),
    ("Maca fuji", "TACO/BR", "frutas", "TACO", 100.0, 56.0, 0.3, 15.2, 0.0, 1.3, None),
    ("Mamao papaia", "TACO/BR", "frutas", "TACO", 100.0, 40.0, 0.5, 10.4, 0.1, 1.8, None),
    ("Abacate", "TACO/BR", "frutas", "TACO", 100.0, 96.0, 1.2, 6.0, 8.4, 6.3, None),
    ("Leite integral fluido", "TACO/BR", "laticinios", "TACO", 100.0, 61.0, 3.2, 4.7, 3.2, 0.0, None),
    ("Leite desnatado fluido", "TACO/BR", "laticinios", "TACO", 100.0, 35.0, 3.3, 4.9, 0.2, 0.0, None),
    ("Iogurte natural integral", "TBCA/BR", "laticinios", "TBCA", 100.0, 61.0, 3.5, 4.7, 3.3, 0.0, None),
    ("Queijo minas frescal", "TACO/BR", "laticinios", "TACO", 100.0, 264.0, 17.4, 3.6, 20.2, 0.0, None),
    ("Requeijao cremoso tradicional", "TBCA/BR", "laticinios", "TBCA", 100.0, 257.0, 9.6, 2.4, 23.4, 0.0, None),
    ("Azeite de oliva extra virgem", "TACO/BR", "oleos", "TACO", 100.0, 884.0, 0.0, 0.0, 100.0, 0.0, None),
    ("Castanha do para", "TACO/BR", "oleaginosas", "TACO", 100.0, 643.0, 14.5, 15.1, 63.5, 7.9, None),
    ("Amendoim torrado sem sal", "TACO/BR", "oleaginosas", "TACO", 100.0, 544.0, 27.2, 20.3, 43.9, 8.0, None),
    ("Whey protein concentrado", "Suplemento", "suplementos", "BR", 100.0, 400.0, 76.0, 12.0, 5.5, 0.0, None),
    ("Macarrao cozido", "TACO/BR", "cereais", "TACO", 100.0, 130.0, 4.3, 27.9, 0.4, 1.4, None),
    ("Brocolis cozido", "TACO/BR", "hortalicas", "TACO", 100.0, 25.0, 2.1, 4.4, 0.5, 3.4, None),
]

def main():
    engine = _resolve_engine()
    Alimento = _resolve_alimento_model()
    SQLModel.metadata.create_all(engine)

    inserted = 0
    with Session(engine) as session:
        existing_names = {
            row.strip().lower()
            for row in session.exec(select(Alimento.nome)).all()
            if row
        }
        for nome, marca, categoria, fonte, porcao, kcal, prot, carb, fat, fib, ean in ITENS_BASE:
            if nome.strip().lower() in existing_names:
                continue
            obj = Alimento(
                nome=nome,
                marca=marca,
                categoria=categoria,
                fonte=fonte,
                porcao_gramas=porcao,
                calorias_kcal=kcal,
                proteinas_g=prot,
                carboidratos_g=carb,
                gorduras_g=fat,
                fibras_g=fib,
                codigo_barras=ean,
            )
            session.add(obj)
            inserted += 1
        session.commit()
    print(f"SEED_CONCLUIDO_INSERIDOS={inserted}_TOTAL_BASE={len(ITENS_BASE)}")

if __name__ == "__main__":
    main()
