import os
import re
import csv
import json
import urllib3
import zipfile
import hashlib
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

# ==============================================================================
# CONFIGURAÇÕES GERAIS
# ==============================================================================
MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "historico_completo").strip().lower()
IGNORAR_CHECKPOINT = os.getenv("IGNORAR_CHECKPOINT", "false").lower() == "true"

ANO_ATUAL = datetime.now().year
PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_CONSOLIDADO = os.path.join(PASTA_DADOS, "petroleo_gas_es_consolidado.json")

HEADERS_HTTP = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,text/csv,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Fontes primárias (gov.br/anp + Observatório Findes)
FONTES_PAGINAS = {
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
        "https://www.gov.br/anp/pt-br/assuntos/exploracao-e-producao-de-oleo-e-gas/descomissionamento-de-instalacoes/planos-de-descomissionamento-de-instalacoes-pdi",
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

# Fallback via Catálogo CKAN do Portal Brasileiro de Dados Abertos (dados.gov.br)
QUERIES_CKAN_FALLBACK = {
    "producao_es": "producao petroleo gas natural anp",
    "royalties_es": "royalties participacoes governamentais anp",
    "exploracao_contratos_es": "pocos contratos exploracao producao anp",
    "precos_combustiveis_es": "serie historica precos combustiveis anp",
    "descomissionamento_es": "descomissionamento instalacoes anp",
    "revenda_postos_es": "postos revendedores combustiveis glp anp",
}


# ==============================================================================
# UTILITÁRIOS
# ==============================================================================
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


def get_resiliente(session, url, timeout=90):
    """Faz GET tentando SSL normal primeiro e, em caso de certificado gov.br, fallback com verify=False."""
    try:
        r = session.get(url, headers=HEADERS_HTTP, timeout=timeout)
        r.raise_for_status()
        return r
    except requests.exceptions.SSLError:
        r = session.get(url, headers=HEADERS_HTTP, timeout=timeout, verify=False)
        r.raise_for_status()
        return r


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


def eh_registro_es(row):
    """Verifica colunas explícitas (Estado/UF/Bacia/Campo) e texto geral para Espírito Santo."""
    for k, v in row.items():
        if v is None:
            continue
        kn = normalizar_chave(k)
        vn = normalizar_chave(v)
        if kn in ("uf", "estado", "sigla_uf", "siglauf", "sigla estado"):
            if vn in ("es", "espirito santo"):
                return True
        if "bacia" in kn and "espirito santo" in vn:
            return True

    texto_geral = normalizar_chave(" ".join(str(v) for v in row.values() if v is not None))
    if any(t in texto_geral for t in (
        "espirito santo", "parque das baleias", "jubarte", "golfinho",
        "camarupim", "peroa", "cangoa", "fazenda alegre", "lagoa parda",
        "barra do riacho", "baleia ana", "baleia azul", "baleia franca",
        "cachalote", "pirambu", "fpso cidade de anchieta", "fpso capixaba",
        "fpso maria quiteria", "presidente kennedy", "itapemirim", "marataizes",
        "linhares", "sao mateus", "aracruz", "anchieta"
    )):
        return True
    return False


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
        except Exception as e:
            print(f"      [AVISO ZIP] {nome_arquivo}: {e}")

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
                        registros.append(row)
            return registros
        except Exception as e:
            print(f"      [AVISO EXCEL] {nome_arquivo}: {e}")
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

    amostra = texto_dec.splitlines()[:8]
    sep = ";" if sum(l.count(";") for l in amostra) >= sum(l.count(",") for l in amostra) else ","
    try:
        reader = csv.DictReader(StringIO(texto_dec), delimiter=sep)
        for row in reader:
            if row:
                registros.append({limpar_texto(k): limpar_texto(v) for k, v in row.items() if k is not None})
    except Exception as e:
        print(f"      [AVISO CSV] {nome_arquivo}: {e}")
        return []
    return registros


def descobrir_links_modulo(session, modulo):
    """Varre páginas oficiais ANP/Findes e, se vier vazio, consulta o catálogo CKAN dados.gov.br."""
    descobertos = []
    vistos = set()
    extensoes = (".pdf",) if modulo == "investimentos_findes_es" else (".csv", ".xlsx", ".xls", ".zip")

    for url_pag in FONTES_PAGINAS.get(modulo, []):
        try:
            resp = get_resiliente(session, url_pag, timeout=45)
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = urljoin(url_pag, a["href"]).strip()
                if href in vistos:
                    continue
                caminho = urlparse(href).path.lower()
                if not caminho.endswith(extensoes):
                    continue
                titulo = limpar_texto(a.get_text(" ", strip=True))
                nome_arq = os.path.basename(caminho)
                m_ano = re.search(r"(20\d{2})", f"{titulo} {nome_arq} {href}")
                ano = int(m_ano.group(1)) if m_ano else 0
                vistos.add(href)
                descobertos.append({
                    "ano": ano,
                    "titulo": titulo or nome_arq,
                    "arquivo": nome_arq,
                    "url": href,
                    "origem": "portal_oficial",
                })
        except Exception as e:
            print(f"   [AVISO] Falha ao acessar {url_pag}: {e}")

    # Fallback automático via API CKAN dados.gov.br caso o portal gov.br bloqueie ou não liste links diretos
    if not descobertos and modulo in QUERIES_CKAN_FALLBACK:
        q = QUERIES_CKAN_FALLBACK[modulo]
        url_ckan = f"https://dados.gov.br/api/3/action/package_search?q={requests.utils.quote(q)}&rows=15"
        try:
            r_ckan = get_resiliente(session, url_ckan, timeout=45)
            pacotes = r_ckan.json().get("result", {}).get("results", [])
            for pkg in pacotes:
                for res in pkg.get("resources", []):
                    u = (res.get("url") or "").strip()
                    fmt = (res.get("format") or "").lower()
                    if not u or u in vistos:
                        continue
                    if any(u.lower().endswith(ext) for ext in extensoes) or fmt in ("csv", "xlsx", "xls", "zip"):
                        nome_arq = os.path.basename(urlparse(u).path) or f"{res.get('id', 'recurso')}.{fmt or 'csv'}"
                        m_ano = re.search(r"(20\d{2})", f"{res.get('name', '')} {u}")
                        ano = int(m_ano.group(1)) if m_ano else 0
                        vistos.add(u)
                        descobertos.append({
                            "ano": ano,
                            "titulo": limpar_texto(res.get("name") or pkg.get("title") or nome_arq),
                            "arquivo": nome_arq,
                            "url": u,
                            "origem": "ckan_dados_gov",
                        })
        except Exception as e:
            print(f"   [AVISO CKAN] Falha no fallback {modulo}: {e}")

    descobertos.sort(key=lambda x: (x["ano"], x["arquivo"]), reverse=True)
    print(f"[{modulo.upper()}] {len(descobertos)} arquivos descobertos.")
    return descobertos


# ==============================================================================
# PROCESSAMENTO POR MÓDULO
# ==============================================================================
def coletar_modulo_tabular(session, modulo, links):
    limite = 2 if MODO_EXECUCAO == "teste_rapido" else (
        min(6, len(links)) if MODO_EXECUCAO == "mensal" else min(25, len(links))
    )
    tabular_es = []
    resumo_arquivos = []

    for item in links[:limite]:
        try:
            print(f"   -> Baixando [{modulo}] {item['arquivo']} ({item['url'][:85]})...")
            r = get_resiliente(session, item["url"], timeout=150)
            linhas = ler_tabela_bytes(r.content, item["arquivo"])
            if not linhas:
                print(f"      [AVISO] Nenhuma linha tabular lida em {item['arquivo']}.")
                continue

            linhas_es = [row for row in linhas if eh_registro_es(row)]
            print(f"      [OK] {len(linhas)} linhas totais | {len(linhas_es)} linhas do ES.")

            resumo_arquivos.append({
                "codigo_ibge": "32",
                "uf": "ES",
                "modulo": modulo,
                "arquivo": item["arquivo"],
                "titulo": item["titulo"],
                "ano_referencia": item["ano"] or None,
                "total_linhas_brasil": len(linhas),
                "total_linhas_es": len(linhas_es),
                "url": item["url"],
            })

            for row in linhas_es:
                reg = {
                    "codigo_ibge": "32",
                    "uf": "ES",
                    "arquivo_origem": item["arquivo"],
                }
                for k, v in row.items():
                    if v is not None and not (TEM_PANDAS and pd.isna(v)):
                        reg[k] = limpar_texto(v)
                tabular_es.append(reg)
        except Exception as e:
            print(f"      [ERRO] Falha em {item['url']}: {e}")

    return resumo_arquivos, tabular_es


def coletar_modulo_findes_pdf(session, links):
    investimentos = []
    tabular_pdf = []

    for item in links[:4]:
        try:
            print(f"   -> Baixando [FINDES PETRÓLEO] {item['arquivo']}...")
            r = get_resiliente(session, item["url"], timeout=90)
            if b"%PDF" not in r.content[:1024] or not TEM_PDFPLUMBER:
                continue
            with pdfplumber.open(BytesIO(r.content)) as pdf:
                for p_idx, page in enumerate(pdf.pages, start=1):
                    for t_idx, tbl in enumerate(page.extract_tables() or [], start=1):
                        linhas = [
                            [limpar_texto(c) for c in row]
                            for row in tbl
                            if any(limpar_texto(c) for c in row)
                        ]
                        if len(linhas) < 2:
                            continue
                        cab = linhas[0]
                        cab_norm = [normalizar_chave(c) for c in cab]
                        eh_inv = (
                            any("investidor" in c or "empresa" in c for c in cab_norm)
                            and any("projeto" in c or "valor" in c for c in cab_norm)
                        )
                        for row in linhas[1:]:
                            reg = {
                                "ano_edicao": item["ano"] or ANO_ATUAL,
                                "pagina": p_idx,
                                "tabela": t_idx,
                                "arquivo": item["arquivo"],
                            }
                            for ci, val in enumerate(row):
                                col = cab[ci] if ci < len(cab) and cab[ci] else f"col_{ci+1}"
                                reg[col] = val
                            tabular_pdf.append(reg)

                            if eh_inv and len(row) >= 3:
                                inv_nome = limpar_texto(row[0])
                                if inv_nome and normalizar_chave(inv_nome) not in ("total", "investidor"):
                                    investimentos.append({
                                        "codigo_ibge": "32",
                                        "uf": "ES",
                                        "ano_edicao": item["ano"] or ANO_ATUAL,
                                        "investidor": inv_nome,
                                        "projeto": limpar_texto(row[1]) if len(row) > 1 else "",
                                        "regiao": limpar_texto(row[2]) if len(row) > 2 else "",
                                        "valor_milhoes_brl": normalizar_numero(row[-1]),
                                        "url_pdf": item["url"],
                                    })
        except Exception as e:
            print(f"      [ERRO FINDES PDF] {item['url']}: {e}")

    return investimentos, tabular_pdf


def main():
    print(f"=== INICIANDO COLETOR COMPLETO PETRÓLEO & GÁS ES (Modo: {MODO_EXECUCAO}) ===")
    session = requests.Session()

    consolidado = {
        "metadata": {
            "uf": "ES",
            "codigo_ibge": "32",
            "gerado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "modo_execucao": MODO_EXECUCAO,
            "total_modulos": len(FONTES_PAGINAS),
        },
        "resumo_contagens": {},
        "dados": {},
    }

    mapa_arquivos_individuais = {
        "producao_es": ("anp_producao_es_serie", "anp_producao_es_tabular"),
        "royalties_es": ("anp_royalties_es_serie", "anp_royalties_es_tabular"),
        "exploracao_contratos_es": ("anp_exploracao_contratos_es_serie", "anp_exploracao_contratos_es_tabular"),
        "precos_combustiveis_es": ("anp_precos_combustiveis_es_serie", "anp_precos_combustiveis_es_tabular"),
        "descomissionamento_es": ("anp_descomissionamento_es_serie", "anp_descomissionamento_es_tabular"),
        "revenda_postos_es": ("anp_revenda_postos_es_serie", "anp_revenda_postos_es_tabular"),
        "investimentos_findes_es": ("findes_anuario_petroleo_investimentos", "findes_anuario_petroleo_tabular"),
    }

    for modulo in FONTES_PAGINAS.keys():
        links = descobrir_links_modulo(session, modulo)
        if modulo == "investimentos_findes_es":
            serie_mod, tabular_mod = coletar_modulo_findes_pdf(session, links)
        else:
            serie_mod, tabular_mod = coletar_modulo_tabular(session, modulo, links)

        nome_serie, nome_tab = mapa_arquivos_individuais[modulo]
        salvar_json(os.path.join(PASTA_DADOS, f"{nome_serie}.json"), serie_mod)
        salvar_csv(os.path.join(PASTA_DADOS, f"{nome_serie}.csv"), serie_mod)
        salvar_json(os.path.join(PASTA_DADOS, f"{nome_tab}.json"), tabular_mod)
        salvar_csv(os.path.join(PASTA_DADOS, f"{nome_tab}.csv"), tabular_mod)

        consolidado["resumo_contagens"][modulo] = {
            "total_arquivos_encontrados": len(links),
            "total_registros_serie": len(serie_mod),
            "total_registros_tabular": len(tabular_mod),
        }
        consolidado["dados"][modulo] = {
            "serie": serie_mod,
            "tabular": tabular_mod,
        }

    salvar_json(ARQUIVO_CONSOLIDADO, consolidado)
    tam_mb = os.path.getsize(ARQUIVO_CONSOLIDADO) / (1024 * 1024)
    print(f"=== CONCLUÍDO! Consolidado salvo em {ARQUIVO_CONSOLIDADO} ({tam_mb:.2f} MB) ===")
    print("Resumo por módulo:", json.dumps(consolidado["resumo_contagens"], ensure_ascii=False))


if __name__ == "__main__":
    main()