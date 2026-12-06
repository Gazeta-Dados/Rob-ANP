import os
import json
from datetime import datetime

PASTA_DADOS = "dados"
os.makedirs(PASTA_DADOS, exist_ok=True)

ARQUIVO_SAIDA_MASTER = os.path.join(PASTA_DADOS, "petroleo_gas_es_consolidado.json")

MODULOS_FONTES = {
    "producao_es": {
        "descricao": "Produção Mensal de Petróleo e Gás Natural no ES (Onshore/Offshore, Empresa, Campo e Poço)",
        "serie": os.path.join(PASTA_DADOS, "anp_producao_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_producao_es_tabular.json"),
    },
    "royalties_es": {
        "descricao": "Participações Governamentais no ES (Royalties e Participação Especial - Estado e Municípios)",
        "serie": os.path.join(PASTA_DADOS, "anp_royalties_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_royalties_es_tabular.json"),
    },
    "exploracao_contratos_es": {
        "descricao": "Exploração, Reservas, Contratos E&P e Cadastro de Poços no ES",
        "serie": os.path.join(PASTA_DADOS, "anp_exploracao_contratos_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_exploracao_contratos_es_tabular.json"),
    },
    "precos_combustiveis_es": {
        "descricao": "Série Histórica de Preços de Combustíveis e GLP no ES",
        "serie": os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_precos_combustiveis_es_tabular.json"),
    },
    "investimentos_findes_es": {
        "descricao": "Anuário do Petróleo Observatório Findes (Investimentos Confirmados no ES)",
        "serie": os.path.join(PASTA_DADOS, "findes_anuario_petroleo_investimentos.json"),
        "tabular": os.path.join(PASTA_DADOS, "findes_anuario_petroleo_tabular.json"),
    },
    "descomissionamento_es": {
        "descricao": "Descomissionamento de Instalações, Plataformas e Poços no ES (PDI ANP)",
        "serie": os.path.join(PASTA_DADOS, "anp_descomissionamento_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_descomissionamento_es_tabular.json"),
    },
    "revenda_postos_es": {
        "descricao": "Cadastro de Postos de Combustíveis e Revendedores de GLP no ES",
        "serie": os.path.join(PASTA_DADOS, "anp_revenda_postos_es_serie.json"),
        "tabular": os.path.join(PASTA_DADOS, "anp_revenda_postos_es_tabular.json"),
    },
}


def ler_json_seguro(caminho):
    if not os.path.exists(caminho):
        return []
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            dados = json.load(f)
            return dados if isinstance(dados, list) else []
    except Exception as e:
        print(f"   [AVISO] Falha ao ler {caminho}: {e}")
        return []


def main():
    consolidado = {
        "metadata": {
            "uf": "ES",
            "codigo_ibge": "32",
            "gerado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_modulos": len(MODULOS_FONTES),
        },
        "resumo_contagens": {},
        "dados": {},
    }

    for chave, info in MODULOS_FONTES.items():
        dados_serie = ler_json_seguro(info["serie"])
        dados_tabular = ler_json_seguro(info["tabular"])

        consolidado["resumo_contagens"][chave] = {
            "descricao": info["descricao"],
            "total_registros_serie": len(dados_serie),
            "total_registros_tabular": len(dados_tabular),
        }
        consolidado["dados"][chave] = {
            "serie": dados_serie,
            "tabular": dados_tabular,
        }

    with open(ARQUIVO_SAIDA_MASTER, "w", encoding="utf-8") as f:
        json.dump(consolidado, f, ensure_ascii=False, indent=2)

    tamanho_mb = os.path.getsize(ARQUIVO_SAIDA_MASTER) / (1024 * 1024)
    print(f"[CONSOLIDADOR] JSON único gerado em {ARQUIVO_SAIDA_MASTER} ({tamanho_mb:.2f} MB).")


if __name__ == "__main__":
    main()