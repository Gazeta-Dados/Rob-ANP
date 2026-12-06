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

try:
    import pandas as pd
    TEM_PANDAS = True
except ImportError:
    TEM_PANDAS = False

# Modos: 'historico_completo' (padrão com checkpoint SHA-256), 'mensal', 'teste_rapido', 'apenas_tabular'
MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "historico_completo").strip().lower()
IGNORAR_CHECKPOINT = os.getenv("IGNORAR_CHECKPOINT", "false").lower() == "true"

ANO_ATUAL = datetime.now().year
PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_BRUTO = os.path.join(PASTA_DADOS, "anp_producao_es_bruto.json")
ARQUIVO_SERIE_JSON = os.path.join(PASTA_DADOS, "anp_producao_es_serie.json")
ARQUIVO_SERIE_CSV = os.path.join(PASTA_DADOS, "anp_producao_es_serie.csv")
ARQUIVO_TABULAR_JSON = os.path.join(PASTA_DADOS, "anp_producao_es_tabular.json")
ARQUIVO_TABULAR_CSV = os.path.join(PASTA_DADOS, "anp_producao_es_tabular.csv")

URLS_ANP_PRODUCAO = [
    "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/producao-de-petroleo-e-gas-natural-nacional",
    "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/anuario/anuario-estatistico-2026-dados-abertos",
]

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
        if TEM_PANDAS and pd.isna(val):
            return None
        return round(float(val), 4)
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
        return round(float(s_limpo), 4)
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


def eh_registro_es(texto_linha):
    low = normalizar_chave(texto_linha)
    if any(k in low for k in (
        "espirito santo", "bacia do espirito santo", "parque das baleias",
        "jubarte", "golfinho", "camarupim", "peroa", "cangoa",
        "fazenda alegre", "lagoa parda", "barra do riacho", "umbu", "ubaia",
        "baleia ana", "baleia azul", "baleia franca", "cachalote", "pirambu"
    )):
        return True
    return bool(re.search(r"(?:^|[\s;|,\-/])es(?:$|[\s;|,\-/])", low))


def classificar_ambiente(texto):
    low = normalizar_chave(texto)
    if any(k in low for k in ("mar", "offshore", "maritimo", "fpso", "plataforma", "subsea")):
        return "Offshore"
    if any(k in low for k in ("terra", "onshore", "terrestre")):
        return "Onshore"
    return "Não informado"


def ler_tabela_bytes(conteudo_bytes, nome_arquivo=""):
    nome_low = nome_arquivo.lower()
    registros = []

    if nome_low.endswith(".zip") or conteudo_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(BytesIO(conteudo_bytes)) as zf:
                for subnome in zf.namelist():
                    if subnome.lower().endswith((".csv", ".txt", ".xlsx", ".xls")):
                        registros.extend(ler_tabela_bytes(zf.read(subnome), subnome))
            return registros
        except Exception:
            pass

    if nome_low.endswith((".xlsx", ".xls")):
        if not TEM_PANDAS:
            return []
        try:
            xls = pd.ExcelFile(BytesIO(conteudo_bytes))
            for aba in xls.sheet_names:
                df = xls.parse(aba)
                if len(df.columns) >= 2 and len(df) >= 1:
                    df.columns = [limpar_texto(c) for c in df.columns]
                    for row in df.to_dict(orient="records"):
                        row["_aba_origem"] = aba
                        registros.append(row)
            return registros
        except Exception:
            return []

    texto_dec = None
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            texto_dec = conteudo_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not texto_dec:
        return []

    amostra = texto_dec.splitlines()[:5]
    sep = ";" if sum(l.count(";") for l in amostra) >= sum(l.count(",") for l in amostra) else ","
    try:
        reader = csv.DictReader(StringIO(texto_dec), delimiter=sep)
        for row in reader:
            if row:
                registros.append({limpar_texto(k): limpar_texto(v) for k, v in row.items() if k is not None})
    except Exception:
        return []
    return registros


def descobrir_arquivos_producao(session):
    descobertos = []
    vistos = set()
    for url_pag in URLS_ANP_PRODUCAO:
        try:
            resp = session.get(url_pag, headers=HEADERS_HTTP, timeout=45)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = urljoin(url_pag, a["href"]).strip()
                if href in vistos:
                    continue
                caminho = urlparse(href).path.lower()
                if not caminho.endswith((".csv", ".xlsx", ".xls", ".zip")):
                    continue
                titulo = limpar_texto(a.get_text(" ", strip=True))
                nome_arq = os.path.basename(caminho)
                low = normalizar_chave(f"{titulo} {nome_arq}")
                if not any(k in low for k in ("producao", "petroleo", "gas", "campo", "poco", "bacia", "reserva")):
                    continue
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
            print(f"   [AVISO] Falha ao listar {url_pag}: {e}")

    descobertos.sort(key=lambda x: (x["ano"], x["arquivo"]), reverse=True)
    print(f"[ROBÔ 1 - PRODUÇÃO ES] {len(descobertos)} arquivos localizados na ANP.")
    return descobertos


def extrair_competencia(row):
    ano = mes = None
    for k, v in row.items():
        kn = normalizar_chave(k)
        val = limpar_texto(v)
        if not val:
            continue
        if kn in ("ano", "year") and re.fullmatch(r"20\d{2}", val):
            ano = int(val)
        elif kn in ("mes", "mês", "month") and re.fullmatch(r"0?[1-9]|1[0-2]", val):
            mes = int(val)
        elif any(x in kn for x in ("periodo", "data", "competencia", "mes/ano", "ano/mes")):
            m1 = re.search(r"(20\d{2})[/\-](0?[1-9]|1[0-2])", val)
            m2 = re.search(r"(0?[1-9]|1[0-2])[/\-](20\d{2})", val)
            if m1:
                ano, mes = int(m1.group(1)), int(m1.group(2))
            elif m2:
                mes, ano = int(m2.group(1)), int(m2.group(2))
    if ano and mes:
        return ano, mes, f"{ano:04d}-{mes:02d}"
    if ano:
        return ano, 0, f"{ano:04d}"
    return None, None, ""


def buscar_str(row, chaves):
    for k, v in row.items():
        if any(c in normalizar_chave(k) for c in chaves):
            val = limpar_texto(v)
            if val:
                return val
    return ""


def buscar_num(row, chaves):
    for k, v in row.items():
        if any(c in normalizar_chave(k) for c in chaves):
            n = normalizar_numero(v)
            if n is not None:
                return n
    return None


def exportar_tabelas(base_bruta):
    serie_map = {}
    tabular = []

    for arq in base_bruta.get("arquivos", {}).values():
        for row in arq.get("registros_es", []):
            ano, mes, comp = extrair_competencia(row)
            if not comp:
                continue

            ambiente = classificar_ambiente(
                buscar_str(row, ("ambiente", "terra/mar", "localizacao", "situacao"))
                or " ".join(str(v) for v in row.values())
            )
            empresa = buscar_str(row, ("operador", "empresa", "concessionario", "raz"))
            campo = buscar_str(row, ("campo", "field"))
            poco = buscar_str(row, ("poco", "poço", "well", "cadastro"))
            bacia = buscar_str(row, ("bacia", "basin"))

            petroleo = buscar_num(row, ("petroleo", "oleo", "óleo", "oil"))
            gas = buscar_num(row, ("gas", "gás"))
            boe = buscar_num(row, ("boe", "equivalente", "total"))
            if boe is None and (petroleo is not None or gas is not None):
                boe = round((petroleo or 0.0) + ((gas or 0.0) * 6.2898), 2)

            if mes > 0:
                rec = serie_map.setdefault(
                    comp,
                    {
                        "codigo_ibge": "32",
                        "uf": "ES",
                        "ano": ano,
                        "mes_num": mes,
                        "competencia": comp,
                        "petroleo_total": 0.0,
                        "gas_natural_total": 0.0,
                        "producao_total_boe": 0.0,
                        "offshore_boe": 0.0,
                        "onshore_boe": 0.0,
                        "offshore_petroleo": 0.0,
                        "onshore_petroleo": 0.0,
                        "offshore_gas": 0.0,
                        "onshore_gas": 0.0,
                        "campos": set(),
                        "pocos": set(),
                        "empresas": set(),
                    },
                )
                rec["petroleo_total"] = round(rec["petroleo_total"] + (petroleo or 0.0), 2)
                rec["gas_natural_total"] = round(rec["gas_natural_total"] + (gas or 0.0), 2)
                rec["producao_total_boe"] = round(rec["producao_total_boe"] + (boe or 0.0), 2)

                if ambiente == "Offshore":
                    rec["offshore_boe"] = round(rec["offshore_boe"] + (boe or 0.0), 2)
                    rec["offshore_petroleo"] = round(rec["offshore_petroleo"] + (petroleo or 0.0), 2)
                    rec["offshore_gas"] = round(rec["offshore_gas"] + (gas or 0.0), 2)
                elif ambiente == "Onshore":
                    rec["onshore_boe"] = round(rec["onshore_boe"] + (boe or 0.0), 2)
                    rec["onshore_petroleo"] = round(rec["onshore_petroleo"] + (petroleo or 0.0), 2)
                    rec["onshore_gas"] = round(rec["onshore_gas"] + (gas or 0.0), 2)

                if campo:
                    rec["campos"].add(campo)
                if poco:
                    rec["pocos"].add(poco)
                if empresa:
                    rec["empresas"].add(empresa)

            dimensao = "poco" if poco else ("campo" if campo else ("empresa" if empresa else "ambiente"))
            tabular.append({
                "dimensao": dimensao,
                "ano": ano,
                "mes_num": mes,
                "competencia": comp,
                "ambiente": ambiente,
                "bacia": bacia,
                "empresa_operadora": empresa,
                "campo": campo,
                "poco": poco,
                "petroleo": petroleo,
                "gas_natural": gas,
                "total_boe": boe,
                "arquivo_origem": arq.get("arquivo", ""),
            })

    serie_final = []
    for comp in sorted(serie_map.keys()):
        r = serie_map[comp]
        serie_final.append({
            "codigo_ibge": "32",
            "uf": "ES",
            "ano": r["ano"],
            "mes_num": r["mes_num"],
            "competencia": r["competencia"],
            "petroleo_total": r["petroleo_total"],
            "gas_natural_total": r["gas_natural_total"],
            "producao_total_boe": r["producao_total_boe"],
            "offshore_boe": r["offshore_boe"],
            "onshore_boe": r["onshore_boe"],
            "offshore_petroleo": r["offshore_petroleo"],
            "onshore_petroleo": r["onshore_petroleo"],
            "offshore_gas": r["offshore_gas"],
            "onshore_gas": r["onshore_gas"],
            "total_campos_ativos": len(r["campos"]),
            "total_pocos_ativos": len(r["pocos"]),
            "total_empresas_operadoras": len(r["empresas"]),
        })

    salvar_json(ARQUIVO_SERIE_JSON, serie_final)
    salvar_csv(ARQUIVO_SERIE_CSV, serie_final)
    salvar_json(ARQUIVO_TABULAR_JSON, tabular)
    salvar_csv(ARQUIVO_TABULAR_CSV, tabular)

    print(
        f"[ROBÔ 1 - PRODUÇÃO ES] Concluído! "
        f"Série: {len(serie_final)} meses ({ARQUIVO_SERIE_JSON}) | "
        f"Tabular separado: {len(tabular)} linhas ({ARQUIVO_TABULAR_JSON})"
    )


def main():
    base_bruta = carregar_json(ARQUIVO_BRUTO, {"ultima_atualizacao": "", "arquivos": {}})
    if MODO_EXECUCAO == "apenas_tabular":
        exportar_tabelas(base_bruta)
        return

    session = requests.Session()
    links = descobrir_arquivos_producao(session)
    alvo = links[:3] if MODO_EXECUCAO == "teste_rapido" else (
        [x for x in links if x["ano"] >= (ANO_ATUAL - 1) or x["ano"] == 0]
        if MODO_EXECUCAO == "mensal" else links
    )

    store = base_bruta.setdefault("arquivos", {})
    for item in alvo:
        chave = item["chave"]
        ja_existe = chave in store and store[chave].get("registros_es") is not None
        if ja_existe and not IGNORAR_CHECKPOINT and 0 < item["ano"] < ANO_ATUAL:
            continue
        try:
            r = session.get(item["url"], headers=HEADERS_HTTP, timeout=120)
            r.raise_for_status()
            sha256 = hashlib.sha256(r.content).hexdigest()
            if ja_existe and store[chave].get("sha256") == sha256 and not IGNORAR_CHECKPOINT:
                continue

            linhas = ler_tabela_bytes(r.content, item["arquivo"])
            linhas_es = [
                row for row in linhas
                if eh_registro_es(" ".join(str(v) for v in row.values() if v is not None))
            ]
            store[chave] = {
                **item,
                "sha256": sha256,
                "coletado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_linhas": len(linhas),
                "total_es": len(linhas_es),
                "registros_es": linhas_es,
            }
            print(f"   [OK] {item['arquivo']}: {len(linhas_es)} linhas ES.")
            base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            salvar_json(ARQUIVO_BRUTO, base_bruta)
        except Exception as e:
            print(f"   [ERRO] {item['url']}: {e}")

    base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    salvar_json(ARQUIVO_BRUTO, base_bruta)
    exportar_tabelas(base_bruta)


if __name__ == "__main__":
    main()