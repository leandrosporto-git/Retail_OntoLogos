"""Conexão com o Neo4j, local (Docker) ou na nuvem (Neo4j Aura).

Configure por variáveis de ambiente ou por um arquivo .env na raiz:
    NEO4J_URI=bolt://localhost:7687        (Aura: neo4j+s://xxxx.databases.neo4j.io)
    NEO4J_USER=neo4j
    NEO4J_PASSWORD=retail_ontologos
    DADOS=dados/exemplo                     (pasta dos CSV; dados reais em dados/real, fora do Git)
"""
from __future__ import annotations

import os
from pathlib import Path

from neo4j import GraphDatabase, Driver

RAIZ = Path(__file__).resolve().parents[2]


def pasta_dados() -> Path:
    """Pasta dos CSV a carregar. Padrão: dados/exemplo (fictícios).

    Para rodar com dados reais, aponte a variável DADOS para outra pasta (ex.: DADOS=dados/real).
    A pasta dados/real está no .gitignore: dados reais nunca vão ao repositório público.
    """
    _ler_env()
    pasta = Path(os.environ.get("DADOS", "dados/exemplo"))
    return pasta if pasta.is_absolute() else RAIZ / pasta


def _ler_env() -> None:
    arquivo = RAIZ / ".env"
    if arquivo.exists():
        for linha in arquivo.read_text(encoding="utf-8").splitlines():
            if "=" in linha and not linha.strip().startswith("#"):
                chave, valor = linha.split("=", 1)
                os.environ.setdefault(chave.strip(), valor.strip())


def conectar() -> Driver:
    _ler_env()
    uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
    usuario = os.environ.get("NEO4J_USER", "neo4j")
    senha = os.environ.get("NEO4J_PASSWORD", "retail_ontologos")
    driver = GraphDatabase.driver(uri, auth=(usuario, senha))
    driver.verify_connectivity()
    return driver
