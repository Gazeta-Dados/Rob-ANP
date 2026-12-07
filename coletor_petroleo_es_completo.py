import os
import re
import csv
import json
import urllib3
import zipfile
import unicodedata
from io import BytesIO, StringIO
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import pandas as pd
    TEM_PANDAS = True
except ImportError:
    TEM_PANDAS = False

try:
    import pdfplumber
    TEM_PDFPLUMBER = True
except ImportError:
    TEM_PDFPLUMBER = False

MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "historico_completo").strip().lower()
PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

FONTES = {
    "producao_es": [
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/producao-de-petroleo-e-gas-natural-nacional",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/anuario/anuario-estatistico-2026-dados-abertos",
    ],
    "royalties_es": [
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/royalties-e-outras-participacoes",
        "https://www.gov.br/anp/pt-br/assuntos/royalties-e-outras-participacoes/royalties",
    ],
    "exploracao_contratos_es": [
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/gestao-contratos-exploracao-producao-dados-e-p",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/fase-exploracao",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/fase-de-desenvolvimento-e-producao",
    ],
    "precos_combustiveis_es": [
        "https://www.gov.br/anp/pt-br/assuntos/precos-e-defesa-da-concorrencia/precos/precos-revenda-e-de-distribuicao-combustiveis/serie-historica-do-levantamento-de-precos",
    ],
    "descomissionamento_es": [
        "https://www.gov.br/anp/pt-br/assuntos/exploracao-e-producao-de-oleo-e-gas/descomissionamento-de-instalacoes",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/instalacoes-de-producao-de-petroleo-e-gas-natural",
    ],
    "revenda_postos_es": [
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/postos-revendedores-de-combustiveis-automotivos",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/revendedores-de-glp",
    ],
    "investimentos_findes_es": [
        "https://observatoriofindes.com.br/anuario-do-petroleo/",
        "https://observatoriofindes.com.br/industria-do-petroleo/",
    ],
}

CKAN_QUERIES = {
    "producao_es": "producao petroleo gas natural anp",
    "royalties_es": "royalties participacoes governamentais anp",
    "exploracao_contratos_es": "pocos contratos exploracao producao anp",
    "precos_combustiveis_es": "serie historica precos combustiveis anp",
    "descomissionamento_es": "descomissionamento instalacoes anp",
    "revenda_postos_es": "postos revendedores combustiveis glp anp",
}

def norm(txt):
    s = "".join(c for c in unicodedata.normalize("NFD", str(txt or "")) if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", s).strip().lower()

def get_url(session, url, timeout=90):
    try:
        r = session.get(url, headers=HEADERS, timeout=timeout)
        r.raise_for_status()
        return r
    except requests.exceptions.SSLError:
        r = session.get(url, headers=HEADERS, timeout=timeout, verify=False)
        r.raise_for_status()
        return r

def eh_es(row):
    for k, v in row.items():
        if v is None:
            continue
        kn, vn = norm(k), norm(v)
        if kn in ("uf", "estado", "sigla_uf", "siglauf") and vn in ("es", "espirito santo"):
            return True
        if "bacia" in kn and "espirito santo" in vn:
            return True
    txt = norm(" ".join(str(v) for v in row.values() if v is not None))
    return any(t in txt for t in (
        "espirito santo", "parque das baleias", "jubarte", "golfinho",
        "camarupim", "peroa", "cangoa", "fazenda alegre", "lagoa parda",
        "presidente kennedy", "itapemirim", "linhares", "sao mateus", "aracruz", "anchieta"
    ))

def ler_dados(raw_bytes, nome=""):
    low = nome.lower()
    out = []
    if low.endswith(".zip") or raw_bytes[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(BytesIO(raw_bytes)) as zf:
            for sub in zf.namelist():
                if sub.lower().endswith((".csv", ".txt", ".xlsx", ".xls")):
                    out.extend(ler_dados(zf.read(sub), sub))
        return out
    if low.endswith((".xlsx", ".xls")) and TEM_PANDAS:
        xls = pd.ExcelFile(BytesIO(raw_bytes))
        for aba in xls.sheet_names:
            df = xls.parse(aba)
            if len(df.columns) >= 2:
                df.columns = [str(c).strip() for c in df.columns]
                out.extend(df.to_dict(orient="records"))
        return out
    texto = None
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            texto = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            pass
    if not texto:
        return []
    amostra = texto.splitlines()[:5]
    sep = ";" if sum(l.count(";") for l in amostra) >= sum(l.count(",") for l in amostra) else ","
    for row in csv.DictReader(StringIO(texto), delimiter=sep):
        if row:
            out.append({str(k).strip(): str(v).strip() for k, v in row.items() if k is not None})
    return out

def descobrir_links(session, modulo):
    links, vistos = [], set()
    exts = (".pdf",) if modulo == "investimentos_findes_es" else (".csv", ".xlsx", ".xls", ".zip")
    for pag in FONTES[modulo]:
        try:
            soup = BeautifulSoup(get_url(session, pag, 45).text, "html.parser")
            for a in soup.find_all("a", href=True):
                u = urljoin(pag, a["href"]).strip()
                if u not in vistos and urlparse(u).path.lower().endswith(exts):
                    vistos.add(u)
                    links.append({"arquivo": os.path.basename(urlparse(u).path), "url": u})
        except Exception as e:
            print(f"[AVISO] {pag}: {e}")
    if not links and modulo in CKAN_QUERIES:
        try:
            q = requests.utils.quote(CKAN_QUERIES[modulo])
            res = get_url(session, f"https://dados.gov.br/api/3/action/package_search?q={q}&rows=12", 45).json()
            for pkg in res.get("result", {}).get("results", []):
                for r in pkg.get("resources", []):
                    u = (r.get("url") or "").strip()
                    if u and u not in vistos and any(u.lower().endswith(e) for e in exts):
                        vistos.add(u)
                        links.append({"arquivo": os.path.basename(urlparse(u).path) or "dados.csv", "url": u})
        except Exception as e:
            print(f"[AVISO CKAN] {modulo}: {e}")
    print(f"[{modulo}] {len(links)} arquivos encontrados.")
    return links

def main():
    session = requests.Session()
    consolidado = {
        "metadata": {"uf": "ES", "gerado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
        "resumo": {},
        "dados": {},
    }
    limite = 2 if MODO_EXECUCAO == "teste_rapido" else 15

    for modulo in FONTES:
        links = descobrir_links(session, modulo)
        registros_es = []
        for item in links[:limite]:
            try:
                r = get_url(session, item["url"], 120)
                if modulo == "investimentos_findes_es" and TEM_PDFPLUMBER and b"%PDF" in r.content[:1024]:
                    with pdfplumber.open(BytesIO(r.content)) as pdf:
                        for p_i, page in enumerate(pdf.pages, 1):
                            for tbl in page.extract_tables() or []:
                                if len(tbl) >= 2:
                                    cab = [str(c or "").strip() for c in tbl[0]]
                                    for row in tbl[1:]:
                                        registros_es.append({"pagina": p_i, **{cab[i] or f"c{i}": str(v or "").strip() for i, v in enumerate(row)}})
                else:
                    linhas = ler_dados(r.content, item["arquivo"])
                    filtradas = [row for row in linhas if eh_es(row)]
                    print(f"   -> {item['arquivo']}: {len(filtradas)} ES / {len(linhas)} total")
                    for row in filtradas:
                        registros_es.append({"arquivo_origem": item["arquivo"], **{k: ("" if v is None or (TEM_PANDAS and pd.isna(v)) else str(v).strip()) for k, v in row.items()}})
            except Exception as e:
                print(f"   [ERRO] {item['url']}: {e}")

        arq_mod = os.path.join(PASTA_DADOS, f"{modulo}.json")
        with open(arq_mod, "w", encoding="utf-8") as f:
            json.dump(registros_es, f, ensure_ascii=False, indent=2)

        consolidado["resumo"][modulo] = len(registros_es)
        consolidado["dados"][modulo] = registros_es

    arq_master = os.path.join(PASTA_DADOS, "petroleo_gas_es_consolidado.json")
    with open(arq_master, "w", encoding="utf-8") as f:
        json.dump(consolidado, f, ensure_ascii=False, indent=2)
    print("CONCLUÍDO! Resumo:", consolidado["resumo"])

if __name__ == "__main__":
    main()
