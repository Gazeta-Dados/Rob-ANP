import os
import re
import csv
import json
import hashlib
import unicodedata
from io import BytesIO
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    import pdfplumber
    TEM_PDFPLUMBER = True
except ImportError:
    TEM_PDFPLUMBER = False

try:
    from pypdf import PdfReader
    TEM_PYPDF = True
except ImportError:
    TEM_PYPDF = False

MODO_EXECUCAO = os.getenv("MODO_EXECUCAO", "historico_completo").strip().lower()
IGNORAR_CHECKPOINT = os.getenv("IGNORAR_CHECKPOINT", "false").lower() == "true"

ANO_ATUAL = datetime.now().year
PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_BRUTO = os.path.join(PASTA_DADOS, "findes_anuario_petroleo_bruto.json")
ARQUIVO_SERIE_JSON = os.path.join(PASTA_DADOS, "findes_anuario_petroleo_investimentos.json")
ARQUIVO_SERIE_CSV = os.path.join(PASTA_DADOS, "findes_anuario_petroleo_investimentos.csv")
ARQUIVO_TABULAR_JSON = os.path.join(PASTA_DADOS, "findes_anuario_petroleo_tabular.json")
ARQUIVO_TABULAR_CSV = os.path.join(PASTA_DADOS, "findes_anuario_petroleo_tabular.csv")

URLS_FINDES_PETROLEO = [
    "https://observatoriofindes.com.br/anuario-do-petroleo/",
    "https://observatoriofindes.com.br/industria-do-petroleo/",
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


def localizar_pdfs_findes(session):
    edicoes = []
    vistos = set()

    for url_pag in URLS_FINDES_PETROLEO:
        try:
            resp = session.get(url_pag, headers=HEADERS_HTTP, timeout=45)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            for a in soup.find_all("a", href=True):
                href = urljoin(url_pag, a["href"]).strip()
                if href in vistos or ".pdf" not in href.lower():
                    continue
                titulo_link = limpar_texto(a.get_text(" ", strip=True))
                nome_arq = os.path.basename(urlparse(href).path)
                card = a.find_parent(["article", "div", "li", "section"])
                texto_card = limpar_texto(card.get_text(" ", strip=True)) if card and len(card.get_text()) < 300 else ""
                low = normalizar_chave(f"{titulo_link} {texto_card} {nome_arq}")

                if any(k in low for k in ("privacidade", "lgpd", "compliance", "ouvidoria")):
                    continue

                m_ano = re.search(r"(20\d{2})", f"{titulo_link} {texto_card} {href}")
                ano = int(m_ano.group(1)) if m_ano else ANO_ATUAL
                titulo_final = titulo_link if len(titulo_link) >= 5 else (texto_card or nome_arq)
                chave = f"findes_petroleo_{ano}_{re.sub(r'[^a-z0-9]', '_', normalizar_chave(nome_arq))[:45]}"

                vistos.add(href)
                edicoes.append({
                    "chave": chave,
                    "ano": ano,
                    "titulo": titulo_final,
                    "arquivo": nome_arq,
                    "url": href,
                })
        except Exception as e:
            print(f"   [AVISO] Falha ao varrer {url_pag}: {e}")

    edicoes.sort(key=lambda x: (x["ano"], x["titulo"]), reverse=True)
    print(f"[ROBÔ 5 - ANUÁRIO PETRÓLEO FINDES] {len(edicoes)} PDFs localizados.")
    return edicoes


def extrair_conteudo_pdf(conteudo_bytes):
    paginas = []
    tabelas = []
    if TEM_PDFPLUMBER:
        with pdfplumber.open(BytesIO(conteudo_bytes)) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                txt = page.extract_text() or ""
                if txt.strip():
                    paginas.append({"pagina": idx, "texto": txt})
                for tbl in page.extract_tables() or []:
                    linhas_limpas = [
                        [limpar_texto(c) for c in row]
                        for row in tbl
                        if any(limpar_texto(c) for c in row)
                    ]
                    if len(linhas_limpas) >= 2:
                        tabelas.append({"pagina": idx, "linhas": linhas_limpas})
    elif TEM_PYPDF:
        reader = PdfReader(BytesIO(conteudo_bytes))
        for idx, page in enumerate(reader.pages, start=1):
            txt = page.extract_text() or ""
            if txt.strip():
                paginas.append({"pagina": idx, "texto": txt})
    else:
        raise RuntimeError("Instale 'pdfplumber' ou 'pypdf' para ler os PDFs do Anuário do Petróleo.")
    return paginas, tabelas


def exportar_tabelas(base_bruta):
    investimentos = []
    tabular = []

    for doc in sorted(base_bruta.get("edicoes", {}).values(), key=lambda x: x.get("ano", 0), reverse=True):
        ano_ed = doc.get("ano")
        url_pdf = doc.get("url", "")

        for t_idx, tbl in enumerate(doc.get("tabelas", []), start=1):
            linhas = tbl.get("linhas") or []
            if len(linhas) < 2:
                continue
            cab = linhas[0]
            cab_norm = [normalizar_chave(c) for c in cab]

            eh_tabela_invest = (
                any("investidor" in c or "empresa" in c for c in cab_norm)
                and any("projeto" in c or "valor" in c for c in cab_norm)
            )

            for r in linhas[1:]:
                if not any(r):
                    continue
                reg_tab = {
                    "fonte": "Anuário do Petróleo - Observatório Findes",
                    "ano_edicao": ano_ed,
                    "pagina": tbl.get("pagina"),
                    "tabela_ordem": t_idx,
                    "url_pdf": url_pdf,
                }
                for c_i, val in enumerate(r):
                    nome_col = cab[c_i] if c_i < len(cab) and cab[c_i] else f"coluna_{c_i + 1}"
                    reg_tab[nome_col] = val
                tabular.append(reg_tab)

                if eh_tabela_invest and len(r) >= 3:
                    investidor = limpar_texto(r[0])
                    projeto = limpar_texto(r[1]) if len(r) > 1 else ""
                    regiao = limpar_texto(r[2]) if len(r) > 2 else ""
                    valor_mi = normalizar_numero(r[-1])
                    if investidor and normalizar_chave(investidor) not in ("total", "investidor"):
                        investimentos.append({
                            "codigo_ibge": "32",
                            "uf": "ES",
                            "ano_edicao": ano_ed,
                            "investidor": investidor,
                            "projeto": projeto,
                            "regiao_municipios": regiao,
                            "valor_milhoes_brl": valor_mi,
                            "url_pdf": url_pdf,
                        })

    salvar_json(ARQUIVO_SERIE_JSON, investimentos)
    salvar_csv(ARQUIVO_SERIE_CSV, investimentos)
    salvar_json(ARQUIVO_TABULAR_JSON, tabular)
    salvar_csv(ARQUIVO_TABULAR_CSV, tabular)

    print(
        f"[ROBÔ 5 - ANUÁRIO PETRÓLEO FINDES] Concluído! "
        f"Investimentos confirmados: {len(investimentos)} projetos ({ARQUIVO_SERIE_JSON}) | "
        f"Tabulação separada: {len(tabular)} linhas ({ARQUIVO_TABULAR_JSON})"
    )


def main():
    base_bruta = carregar_json(ARQUIVO_BRUTO, {"ultima_atualizacao": "", "edicoes": {}})
    if MODO_EXECUCAO == "apenas_tabular":
        exportar_tabelas(base_bruta)
        return

    session = requests.Session()
    edicoes = localizar_pdfs_findes(session)
    alvo = edicoes[:2] if MODO_EXECUCAO == "teste_rapido" else edicoes

    store = base_bruta.setdefault("edicoes", {})
    for ed in alvo:
        chave = ed["chave"]
        ja_existe = chave in store and store[chave].get("paginas")
        if ja_existe and not IGNORAR_CHECKPOINT and ed["ano"] < ANO_ATUAL:
            continue
        try:
            r = session.get(ed["url"], headers=HEADERS_HTTP, timeout=90)
            r.raise_for_status()
            if b"%PDF" not in r.content[:1024]:
                continue
            sha256 = hashlib.sha256(r.content).hexdigest()
            if ja_existe and store[chave].get("sha256") == sha256 and not IGNORAR_CHECKPOINT:
                continue

            paginas, tabelas = extrair_conteudo_pdf(r.content)
            store[chave] = {
                **ed,
                "sha256": sha256,
                "coletado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_paginas": len(paginas),
                "paginas": paginas,
                "tabelas": tabelas,
            }
            print(f"   [OK] {ed['arquivo']}: {len(paginas)} págs, {len(tabelas)} tabelas.")
            base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            salvar_json(ARQUIVO_BRUTO, base_bruta)
        except Exception as e:
            print(f"   [ERRO] {ed['url']}: {e}")

    base_bruta["ultima_atualizacao"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    salvar_json(ARQUIVO_BRUTO, base_bruta)
    exportar_tabelas(base_bruta)


if __name__ == "__main__":
    main()