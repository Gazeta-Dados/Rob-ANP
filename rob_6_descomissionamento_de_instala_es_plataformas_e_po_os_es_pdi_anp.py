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

MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "historico_completo").strip().lower()
IGNORAR_CHECKPOINT = os.getenv("IGNORAR_CHECKPOINT", "false").lower() == "true"

PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_BRUTO = os.path.join(PASTA_DADOS, "anp_descomissionamento_es_bruto.json")
ARQUIVO_SERIE_JSON = os.path.join(PASTA_DADOS, "anp_descomissionamento_es_serie.json")
ARQUIVO_SERIE_CSV = os.path.join(PASTA_DADOS, "anp_descomissionamento_es_serie.csv")
ARQUIVO_TABULAR_JSON = os.path.join(PASTA_DADOS, "anp_descomissionamento_es_tabular.json")
ARQUIVO_TABULAR_CSV = os.path.join(PASTA_DADOS, "anp_descomissionamento_es_tabular.csv")

# Portais oficiais da ANP para Planos de Descomissionamento (PDI), Instalações e Poços
URLS_ANP_DESCOMISSIONAMENTO = [
    "https://www.gov.br/anp/pt-br/assuntos/exploracao-e-producao-de-oleo-e-gas/descomissionamento-de-instalacoes",
    "https://www.gov.br/anp/pt-br/assuntos/exploracao-e-producao-de-oleo-e-gas/descomissionamento-de-instalacoes/planos-de-descomissionamento-de-instalacoes-pdi",
    "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/instalacoes-de-producao-de-petroleo-e-gas-natural",
    "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/fase-de-desenvolvimento-e-producao",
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
        return round(float(val), 2)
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
        return round(float(s_limpo), 2)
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
    """Identifica ativos ligados ao Espírito Santo (Bacia do ES, Parque das Baleias, Golfinho, Peroá, etc.)."""
    low = normalizar_chave(texto_linha)
    if any(k in low for k in (
        "espirito santo", "bacia do espirito santo", "parque das baleias",
        "jubarte", "golfinho", "camarupim", "peroa", "cangoa",
        "fazenda alegre", "lagoa parda", "barra do riacho", "umbu", "ubaia",
        "baleia ana", "baleia azul", "baleia franca", "cachalote", "pirambu",
        "fpso cidade de anchieta", "fpso capixaba", "fpso espirito santo",
        "fpso cidade de vitoria", "fpso maria quiteria", "p-57", "p-58"
    )):
        return True
    return bool(re.search(r"(?:^|[\s;|,\-/])es(?:$|[\s;|,\-/])", low))


def ler_tabela_bytes(conteudo_bytes, nome_arquivo=""):
    nome_low = nome_arquivo.lower()
    registros = []

    if nome_low.endswith(".zip") or conteudo_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(BytesIO(conteudo_bytes)) as zf:
                for sub in zf.namelist():
                    if sub.lower().endswith((".csv", ".txt", ".xlsx", ".xls")):
                        registros.extend(ler_tabela_bytes(zf.read(sub), sub))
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


def descobrir_arquivos_descomissionamento(session):
    descobertos = []
    vistos = set()

    for url_pag in URLS_ANP_DESCOMISSIONAMENTO:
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
                chave = re.sub(r"[^a-z0-9_]", "_", normalizar_chave(nome_arq))[:80]
                vistos.add(href)
                descobertos.append({
                    "chave": chave,
                    "titulo": titulo or nome_arq,
                    "arquivo": nome_arq,
                    "url": href,
                    "pagina_origem": url_pag,
                })
        except Exception as e:
            print(f"   [AVISO] Falha ao listar {url_pag}: {e}")

    print(f"[ROBÔ 6 - DESCOMISSIONAMENTO ES] {len(descobertos)} arquivos localizados na ANP.")
    return descobertos


def exportar_tabelas(base_bruta):
    resumo_ativos = []
    tabular = []

    for arq in base_bruta.get("arquivos", {}).values():
        nome_arq = arq.get("arquivo", "")
        titulo_ds = arq.get("titulo", "")
        regs_es = arq.get("registros_es", [])

        resumo_ativos.append({
            "codigo_ibge": "32",
            "uf": "ES",
            "dataset": titulo_ds,
            "arquivo": nome_arq,
            "total_registros_brasil": arq.get("total_linhas", 0),
            "total_ativos_es": len(regs_es),
            "coletado_em": arq.get("coletado_em", ""),
            "url": arq.get("url", ""),
        })

        for row in regs_es:
            linha_limpa = {
                "codigo_ibge": "32",
                "uf": "ES",
                "dataset": titulo_ds,
                "arquivo_origem": nome_arq,
            }
            for k, v in row.items():
                if v is not None and not (TEM_PANDAS and pd.isna(v)):
                    linha_limpa[k] = limpar_texto(v)
            tabular.append(linha_limpa)

    salvar_json(ARQUIVO_SERIE_JSON, resumo_ativos)
    salvar_csv(ARQUIVO_SERIE_CSV, resumo_ativos)
    salvar_json(ARQUIVO_TABULAR_JSON, tabular)
    salvar_csv(ARQUIVO_TABULAR_CSV, tabular)

    print(
        f"[ROBÔ 6 - DESCOMISSIONAMENTO ES] Concluído! "
        f"Resumo: {len(resumo_ativos)} datasets ({ARQUIVO_SERIE_JSON}) | "
        f"Ativos ES separados: {len(tabular)} registros ({ARQUIVO_TABULAR_JSON})"
    )


def main():
    base_bruta = carregar_json(ARQUIVO_BRUTO, {"ultima_atualizacao": "", "arquivos": {}})
    if MODO_EXECUCAO == "apenas_tabular":
        exportar_tabelas(base_bruta)
        return

    session = requests.Session()
    links = descobrir_arquivos_descomissionamento(session)
    alvo = links[:3] if MODO_EXECUCAO == "teste_rapido" else links

    store = base_bruta.setdefault("arquivos", {})
    for item in alvo:
        chave = item["chave"]
        try:
            r = session.get(item["url"], headers=HEADERS_HTTP, timeout=120)
            r.raise_for_status()
            sha256 = hashlib.sha256(r.content).hexdigest()
            if chave in store and store[chave].get("sha256") == sha256 and not IGNORAR_CHECKPOINT:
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
            print(f"   [OK] {item['arquivo']}: {len(linhas_es)} ativos ES.")
            base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            salvar_json(ARQUIVO_BRUTO, base_bruta)
        except Exception as e:
            print(f"   [ERRO] {item['url']}: {e}")

    base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    salvar_json(ARQUIVO_BRUTO, base_bruta)
    exportar_tabelas(base_bruta)


if __name__ == "__main__":
    main()