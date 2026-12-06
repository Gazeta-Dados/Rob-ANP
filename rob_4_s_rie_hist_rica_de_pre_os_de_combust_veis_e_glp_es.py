import os
import re
import csv
import json
import zipfile
import hashlib
import unicodedata
from io import BytesIO, StringIO
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

# Modos: 'mensal' (últimas 4 semanas + semestre atual), 'historico_completo', 'teste_rapido', 'apenas_tabular'
MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "mensal").strip().lower()
IGNORAR_CHECKPOINT = os.getenv("IGNORAR_CHECKPOINT", "false").lower() == "true"

ANO_ATUAL = datetime.now().year
PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_BRUTO = os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_bruto.json")
ARQUIVO_SERIE_JSON = os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_serie.json")
ARQUIVO_SERIE_CSV = os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_serie.csv")
ARQUIVO_TABULAR_JSON = os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_tabular.json")
ARQUIVO_TABULAR_CSV = os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_tabular.csv")

URL_ANP_PRECOS = "https://www.gov.br/anp/pt-br/assuntos/precos-e-defesa-da-concorrencia/precos/precos-revenda-e-de-distribuicao-combustiveis/serie-historica-do-levantamento-de-precos"

HEADERS_HTTP = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}


def limpar_texto(txt):
    if txt is None:
        return ""
    return re.sub(r"\s+", " ", str(txt)).strip()


def normalizar_chave(txt):
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", str(txt or ""))
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", sem_acento).strip().lower()


def normalizar_numero(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 3)
    s = limpar_texto(val)
    if not s or s.lower() in ("-", "–", "—", "n/d", "na", "nan", "null", "none"):
        return None
    s_limpo = re.sub(r"[^\d,.\-]", "", s)
    if not s_limpo or s_limpo in ("-", ".", ","):
        return None
    if "," in s_limpo and "." in s_limpo:
        s_limpo = s_limpo.replace(".", "").replace(",", ".")
    elif "," in s_limpo:
        s_limpo = s_limpo.replace(",", ".")
    try:
        return round(float(s_limpo), 3)
    except ValueError:
        return None


def carregar_json(caminho, padrao):
    if os.path.exists(caminho):
        try:
            with open(caminho, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"   [AVISO] Falha ao ler {caminho}: {e}")
    return padrao


def salvar_json(caminho, dados):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)


def salvar_csv(caminho, registros):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    colunas = []
    for r in registros:
        for k in r.keys():
            if k not in colunas:
                colunas.append(k)
    if not colunas:
        return
    with open(caminho, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=colunas, delimiter=",", extrasaction="ignore")
        writer.writeheader()
        for r in registros:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in colunas})


def descobrir_arquivos_precos(session):
    descobertos = []
    vistos = set()
    try:
        resp = session.get(URL_ANP_PRECOS, headers=HEADERS_HTTP, timeout=45)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = urljoin(URL_ANP_PRECOS, a["href"]).strip()
            if href in vistos:
                continue
            caminho = urlparse(href).path.lower()
            if not caminho.endswith((".csv", ".zip")):
                continue
            titulo = limpar_texto(a.get_text(" ", strip=True))
            nome_arq = os.path.basename(caminho)
            m_ano = re.search(r"(20\d{2})", f"{titulo} {nome_arq}")
            ano = int(m_ano.group(1)) if m_ano else 0
            chave = re.sub(r"[^a-z0-9_]", "_", normalizar_chave(nome_arq))[:80]
            vistos.add(href)
            descobertos.append({
                "chave": chave,
                "ano": ano,
                "titulo": titulo or nome_arq,
                "arquivo": nome_arq,
                "url": href,
            })
    except Exception as e:
        print(f"   [AVISO] Falha ao listar {URL_ANP_PRECOS}: {e}")

    descobertos.sort(key=lambda x: (x["ano"], x["arquivo"]), reverse=True)
    print(f"[ROBÔ 4 - PREÇOS COMBUSTÍVEIS ES] {len(descobertos)} arquivos localizados na ANP.")
    return descobertos


def processar_csv_precos_es(conteudo_bytes, nome_arquivo=""):
    """Agrega os microdados posto a posto do ES em médias mensais por produto e por município."""
    arquivos_txt = []
    if nome_arquivo.lower().endswith(".zip") or conteudo_bytes[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(BytesIO(conteudo_bytes)) as zf:
            for sub in zf.namelist():
                if sub.lower().endswith(".csv"):
                    arquivos_txt.append(zf.read(sub))
    else:
        arquivos_txt.append(conteudo_bytes)

    agregado = {}  # (competencia, municipio, produto) -> {soma_rev, soma_dist, qtd_rev, qtd_dist, bandeiras}
    for raw in arquivos_txt:
        texto = None
        for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
            try:
                texto = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not texto:
            continue

        reader = csv.DictReader(StringIO(texto), delimiter=";")
        for row in reader:
            uf = ""
            municipio = ""
            produto = ""
            data_coleta = ""
            val_venda = None
            val_compra = None

            for k, v in row.items():
                if k is None:
                    continue
                kn = normalizar_chave(k)
                if "estado" in kn and "sigla" in kn:
                    uf = limpar_texto(v).upper()
                elif kn == "municipio":
                    municipio = limpar_texto(v)
                elif kn == "produto":
                    produto = limpar_texto(v)
                elif "data da coleta" in kn:
                    data_coleta = limpar_texto(v)
                elif "valor de venda" in kn:
                    val_venda = normalizar_numero(v)
                elif "valor de compra" in kn:
                    val_compra = normalizar_numero(v)

            if uf != "ES" or not produto or not data_coleta:
                continue

            m_dt = re.search(r"(\d{2})/(\d{2})/(20\d{2})", data_coleta)
            if not m_dt:
                continue
            comp = f"{m_dt.group(3)}-{m_dt.group(2)}"

            chave_agg = (comp, municipio or "Não informado", produto)
            acc = agregado.setdefault(
                chave_agg,
                {"soma_venda": 0.0, "qtd_venda": 0, "soma_compra": 0.0, "qtd_compra": 0},
            )
            if val_venda is not None:
                acc["soma_venda"] += val_venda
                acc["qtd_venda"] += 1
            if val_compra is not None:
                acc["soma_compra"] += val_compra
                acc["qtd_compra"] += 1

    saida = []
    for (comp, mun, prod), acc in sorted(agregado.items()):
        saida.append({
            "competencia": comp,
            "ano": int(comp[:4]),
            "mes_num": int(comp[5:7]),
            "municipio": mun,
            "produto": prod,
            "preco_medio_revenda_brl": round(acc["soma_venda"] / acc["qtd_venda"], 3) if acc["qtd_venda"] else None,
            "preco_medio_distribuicao_brl": round(acc["soma_compra"] / acc["qtd_compra"], 3) if acc["qtd_compra"] else None,
            "qtd_coletas_postos": acc["qtd_venda"],
        })
    return saida


def exportar_tabelas(base_bruta):
    # Consolida todas as observações municipais/mensais sem duplicar semanas sobrepostas
    mapa_mun = {}
    for arq in base_bruta.get("arquivos", {}).values():
        for reg in arq.get("agregado_es", []):
            chave = (reg["competencia"], reg["municipio"], reg["produto"])
            if chave not in mapa_mun or reg["qtd_coletas_postos"] >= mapa_mun[chave]["qtd_coletas_postos"]:
                mapa_mun[chave] = reg

    tabular = [mapa_mun[k] for k in sorted(mapa_mun.keys())]

    # Série estadual mensal pivotada por combustível
    serie_map = {}
    for r in tabular:
        comp = r["competencia"]
        s = serie_map.setdefault(
            comp,
            {
                "codigo_ibge": "32",
                "uf": "ES",
                "ano": r["ano"],
                "mes_num": r["mes_num"],
                "competencia": comp,
                "_acc": {},
            },
        )
        p_norm = normalizar_chave(r["produto"])
        col = None
        if "gasolina comum" in p_norm:
            col = "gasolina_comum_brl"
        elif "gasolina aditivada" in p_norm:
            col = "gasolina_aditivada_brl"
        elif "etanol" in p_norm:
            col = "etanol_hidratado_brl"
        elif "diesel s10" in p_norm:
            col = "diesel_s10_brl"
        elif "diesel" in p_norm:
            col = "diesel_s500_brl"
        elif "gnv" in p_norm:
            col = "gnv_brl"
        elif "glp" in p_norm:
            col = "glp_13kg_brl"

        if col and r["preco_medio_revenda_brl"] is not None:
            peso = max(1, r["qtd_coletas_postos"])
            acc = s["_acc"].setdefault(col, [0.0, 0])
            acc[0] += r["preco_medio_revenda_brl"] * peso
            acc[1] += peso

    serie_final = []
    for comp in sorted(serie_map.keys()):
        s = serie_map[comp]
        row_out = {
            "codigo_ibge": "32",
            "uf": "ES",
            "ano": s["ano"],
            "mes_num": s["mes_num"],
            "competencia": comp,
            "gasolina_comum_brl": None,
            "gasolina_aditivada_brl": None,
            "etanol_hidratado_brl": None,
            "diesel_s10_brl": None,
            "diesel_s500_brl": None,
            "gnv_brl": None,
            "glp_13kg_brl": None,
        }
        for col, (soma, peso) in s["_acc"].items():
            row_out[col] = round(soma / peso, 3) if peso else None
        serie_final.append(row_out)

    salvar_json(ARQUIVO_SERIE_JSON, serie_final)
    salvar_csv(ARQUIVO_SERIE_CSV, serie_final)
    salvar_json(ARQUIVO_TABULAR_JSON, tabular)
    salvar_csv(ARQUIVO_TABULAR_CSV, tabular)

    print(
        f"[ROBÔ 4 - PREÇOS COMBUSTÍVEIS ES] Concluído! "
        f"Série estadual: {len(serie_final)} meses ({ARQUIVO_SERIE_JSON}) | "
        f"Tabular por município separado: {len(tabular)} linhas ({ARQUIVO_TABULAR_JSON})"
    )


def main():
    base_bruta = carregar_json(ARQUIVO_BRUTO, {"ultima_atualizacao": "", "arquivos": {}})
    if MODO_EXECUCAO == "apenas_tabular":
        exportar_tabelas(base_bruta)
        return

    session = requests.Session()
    links = descobrir_arquivos_precos(session)
    alvo = links[:2] if MODO_EXECUCAO == "teste_rapido" else (
        [x for x in links if x["ano"] >= ANO_ATUAL or x["ano"] == 0]
        if MODO_EXECUCAO == "mensal" else links
    )

    store = base_bruta.setdefault("arquivos", {})
    for item in alvo:
        chave = item["chave"]
        ja_existe = chave in store and store[chave].get("agregado_es") is not None
        if ja_existe and not IGNORAR_CHECKPOINT and 0 < item["ano"] < ANO_ATUAL:
            continue
        try:
            r = session.get(item["url"], headers=HEADERS_HTTP, timeout=180)
            r.raise_for_status()
            sha256 = hashlib.sha256(r.content).hexdigest()
            if ja_existe and store[chave].get("sha256") == sha256 and not IGNORAR_CHECKPOINT:
                continue

            agregado = processar_csv_precos_es(r.content, item["arquivo"])
            store[chave] = {
                **item,
                "sha256": sha256,
                "coletado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_registros_es": len(agregado),
                "agregado_es": agregado,
            }
            print(f"   [OK] {item['arquivo']}: {len(agregado)} séries município/produto ES.")
            base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            salvar_json(ARQUIVO_BRUTO, base_bruta)
        except Exception as e:
            print(f"   [ERRO] {item['url']}: {e}")

    base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    salvar_json(ARQUIVO_BRUTO, base_bruta)
    exportar_tabelas(base_bruta)


if __name__ == "__main__":
    main()