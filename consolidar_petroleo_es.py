"""
Consolida as tabelas dos robôs de Petróleo e Gás ES (ANP + Findes) num único JSON para uso em app:
  dados/petroleo_es_consolidado.json

Procura dentro de dados/ os CSV/JSON gerados por cada robô, pelo nome do arquivo (veja DATASETS).
Arquivos de controle, brutos, checkpoints e os de outros robôs (CAGED, RAIS, IJSN, Findes, frota) ficam de fora.
Tabelas muito grandes entram só com a descrição e o caminho do CSV, para o JSON não ficar pesado demais.

Para incluir/ajustar um conjunto, edite DATASETS abaixo: cada item tem os trechos de nome que identificam
os arquivos daquele robô (sem acento, minúsculos).
"""

import os
import re
import sys
import json
import glob
import unicodedata

import pandas as pd

PASTA_DADOS = "dados"
ARQUIVO_SAIDA = os.path.join(PASTA_DADOS, "petroleo_es_consolidado.json")

DATASETS = [
    {"chave": "producao", "titulo": "Produção mensal de petróleo e gás no ES", "fonte": "ANP",
     "nomes": ["producao"]},
    {"chave": "royalties", "titulo": "Royalties e participação especial (ES e municípios)", "fonte": "ANP",
     "nomes": ["royalt", "participacao_especial"]},
    {"chave": "exploracao_contratos", "titulo": "Exploração, reservas, contratos de E&P e oferta permanente",
     "fonte": "ANP", "nomes": ["exploracao", "contrato", "reserva", "oferta_permanente", "blocos"]},
    {"chave": "precos_combustiveis", "titulo": "Preços de combustíveis e GLP no ES", "fonte": "ANP",
     "nomes": ["preco", "combustive"]},
    {"chave": "findes_anuario_petroleo", "titulo": "Anuário do Petróleo Findes (investimentos confirmados)",
     "fonte": "Findes", "nomes": ["anuario", "findes_petroleo", "investimento"]},
    {"chave": "revenda_postos_glp", "titulo": "Postos de combustíveis e revendedores de GLP no ES", "fonte": "ANP",
     "nomes": ["revenda", "postos", "revendedor"]},
]

# Ignorados: arquivos internos dos robôs e pastas/prefixos de outros robôs do repositório
IGNORAR_NOMES = ("controle", "bruto", "checkpoint", "cache", "consolidado", "catalogo")
IGNORAR_EXATOS = ("municipios_es_json",)  # cache de nomes de municípios dos outros robôs
IGNORAR_PASTAS = ("caged", "rais", "ijsn", "microdados", "originais", "versoes")
IGNORAR_PREFIXOS = ("frota_", "icei_", "sondagem_", "semana_economica_")

LIMITE_MB_TABELA = 15          # tabelas maiores entram só com descrição e caminho do CSV
LIMITE_REGISTROS_TABELA = 100_000


def normalizar(txt):
    sem_acento = "".join(c for c in unicodedata.normalize("NFD", str(txt)) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", "_", sem_acento.lower()).strip("_")


def ignorado(caminho):
    rel = os.path.relpath(caminho, PASTA_DADOS)
    partes = [normalizar(p) for p in rel.split(os.sep)]
    nome = partes[-1]
    return (
        any(p in IGNORAR_PASTAS for p in partes[:-1])
        or any(k in nome for k in IGNORAR_NOMES)
        or nome in IGNORAR_EXATOS
        or re.search(r"(^|_)log(_|$)", nome) is not None
        or nome.startswith(IGNORAR_PREFIXOS)
    )


def dataset_do_arquivo(caminho):
    nome = normalizar(os.path.relpath(caminho, PASTA_DADOS))
    for ds in DATASETS:
        if any(n in nome for n in ds["nomes"]):
            return ds["chave"]
    return None


def ler_csv(caminho):
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            with open(caminho, encoding=encoding) as f:
                amostra = f.read(8192)
            sep = max([";", ",", "\t", "|"], key=amostra.split("\n")[0].count)
            return pd.read_csv(caminho, sep=sep, encoding=encoding, low_memory=False)
        except UnicodeDecodeError:
            continue
    raise ValueError("codificação não reconhecida")


def descrever_tabela(caminho):
    rel = os.path.relpath(caminho, ".").replace(os.sep, "/")
    tamanho_mb = os.path.getsize(caminho) / (1024 * 1024)
    item = {"arquivo": rel, "formato": os.path.splitext(caminho)[1].lstrip(".").lower()}

    if caminho.lower().endswith(".json"):
        with open(caminho, encoding="utf-8") as f:
            conteudo = json.load(f)
        if isinstance(conteudo, list):
            item["total_registros"] = len(conteudo)
            if conteudo and isinstance(conteudo[0], dict):
                item["colunas"] = list(conteudo[0].keys())
        grande = tamanho_mb > LIMITE_MB_TABELA or (isinstance(conteudo, list) and len(conteudo) > LIMITE_REGISTROS_TABELA)
        if grande:
            item["registros"] = None
            item["observacao"] = "Tabela grande: use o arquivo indicado em 'arquivo'."
        else:
            item["registros" if isinstance(conteudo, list) else "conteudo"] = conteudo
        return item

    df = ler_csv(caminho)
    item["colunas"] = list(map(str, df.columns))
    item["total_registros"] = int(len(df))
    if tamanho_mb > LIMITE_MB_TABELA or len(df) > LIMITE_REGISTROS_TABELA:
        item["registros"] = None
        item["observacao"] = "Tabela grande: use o arquivo indicado em 'arquivo'."
    else:
        item["registros"] = json.loads(df.to_json(orient="records", force_ascii=False))
    return item


def main():
    if not os.path.isdir(PASTA_DADOS):
        print("[CONSOLIDAR] Pasta dados/ não existe; nada a consolidar.")
        return 0

    arquivos = sorted(
        a for a in glob.glob(os.path.join(PASTA_DADOS, "**", "*"), recursive=True)
        if a.lower().endswith((".csv", ".json")) and os.path.isfile(a) and not ignorado(a)
    )

    por_dataset = {ds["chave"]: [] for ds in DATASETS}
    for a in arquivos:
        chave = dataset_do_arquivo(a)
        if chave:
            por_dataset[chave].append(a)

    # Se o mesmo conteúdo existe em .csv e .json, usa só o .csv
    for chave, lista in por_dataset.items():
        radicais_csv = {os.path.splitext(a)[0] for a in lista if a.lower().endswith(".csv")}
        por_dataset[chave] = [a for a in lista if a.lower().endswith(".csv") or os.path.splitext(a)[0] not in radicais_csv]

    erros = 0
    saida = {
        "metadados": {
            "titulo": "Petróleo e Gás no Espírito Santo – dados consolidados",
            "fontes": sorted({ds["fonte"] for ds in DATASETS}),
            "observacoes": [
                "Cada conjunto reúne as tabelas geradas pelo robô correspondente.",
                "Tabelas muito grandes vêm sem 'registros'; use o caminho em 'arquivo' para ler o CSV.",
                "Confira os números com as fontes oficiais (ANP e Findes) antes de publicar.",
            ],
        },
        "datasets": {},
    }
    for ds in DATASETS:
        tabelas = []
        for a in por_dataset[ds["chave"]]:
            try:
                tabelas.append(descrever_tabela(a))
            except Exception as e:
                erros += 1
                print(f"::warning::[CONSOLIDAR] {a}: {e}")
        saida["datasets"][ds["chave"]] = {
            "titulo": ds["titulo"],
            "fonte": ds["fonte"],
            "total_tabelas": len(tabelas),
            "tabelas": tabelas,
        }
        status = f"{len(tabelas)} tabela(s)" if tabelas else "nenhum arquivo encontrado"
        print(f"[CONSOLIDAR] {ds['chave']}: {status}")
        for t in tabelas:
            print(f"   - {t['arquivo']} ({t.get('total_registros', '?')} registros"
                  f"{', só referência' if t.get('registros', 0) is None else ''})")

    vazios = [k for k, v in saida["datasets"].items() if not v["tabelas"]]
    if vazios:
        print(f"::warning::[CONSOLIDAR] Sem arquivos para: {', '.join(vazios)}. "
              "Confira os nomes em DATASETS no consolidar_petroleo_es.py.")

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as f:
        json.dump(saida, f, ensure_ascii=False, separators=(",", ":"))
    tamanho = os.path.getsize(ARQUIVO_SAIDA) / (1024 * 1024)
    print(f"[CONSOLIDAR] {ARQUIVO_SAIDA} gerado ({tamanho:.1f} MB).")
    if tamanho > 90:
        print("::warning::O JSON consolidado passou de 90 MB; reduza LIMITE_MB_TABELA (o GitHub recusa arquivos acima de 100 MB).")
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
