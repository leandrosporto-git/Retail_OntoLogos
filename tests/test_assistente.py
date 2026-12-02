"""Assistente: as ferramentas de leitura e o laço com o Claude (com um cliente falso, sem chamar a API)."""
import json
from types import SimpleNamespace

import pytest
from neo4j.exceptions import ClientError

from retail_ontologos import assistente, carga


@pytest.fixture
def ler(driver):
    return assistente.leitor(driver)


def test_todas_as_ferramentas_tem_executor():
    assert {f["name"] for f in assistente.FERRAMENTAS} == set(assistente.EXECUTORES)


def test_resumo_situacoes_bate_com_o_total(ler, consultar):
    linhas = json.loads(assistente.executar_ferramenta("resumo_situacoes", {}, ler))
    total = consultar("MATCH (r:PosicaoRede)-[:RECEBE_DIAGNOSTICO]->() RETURN count(r) AS n")[0]["n"]
    assert sum(x["produtosCor"] for x in linhas) == total
    assert {x["situacao"] for x in linhas} <= set(assistente.SITUACOES)


def test_ranking_ordena_e_respeita_filtro_e_limite(ler):
    linhas = json.loads(assistente.executar_ferramenta(
        "ranking_produtos", {"criterio": "valor_a_custo", "situacao": "PotencialmenteObsoleto", "limite": 5}, ler))
    assert 0 < len(linhas) <= 5
    assert all(x["situacao"] == "PotencialmenteObsoleto" for x in linhas)
    valores = [x["valorACusto"] for x in linhas]
    assert valores == sorted(valores, reverse=True)


def test_ranking_rejeita_criterio_desconhecido(ler):
    with pytest.raises(ValueError):
        assistente.executar_ferramenta("ranking_produtos", {"criterio": "x; DETACH DELETE n"}, ler)


def test_diagnostico_do_controle_obsoleto(ler):
    linhas = json.loads(assistente.executar_ferramenta("diagnosticar_produto", {"codigo": "CTRL-OBSOLETO"}, ler))
    assert linhas[0]["situacao"] == "Potencialmente obsoleto"
    assert linhas[0]["evidencias"] and linhas[0]["estoquePorFilial"]


def test_resumo_recomendacoes_e_regras(ler):
    acoes = json.loads(assistente.executar_ferramenta("resumo_recomendacoes", {}, ler))
    assert acoes and all(x["recomendacoes"] > 0 for x in acoes)
    regras = json.loads(assistente.executar_ferramenta("consultar_regras", {}, ler, carga.ler_parametros()))
    assert regras["regras"] and regras["parametros"]["limites"]["idade_meses"] == 24


def test_sessao_do_assistente_nao_escreve(ler):
    with pytest.raises(ClientError):
        ler("CREATE (:Teste)")


class ClienteFalso:
    """Imita client.beta.messages.create: primeiro pede uma ferramenta, depois responde em texto."""

    def __init__(self):
        self.chamadas = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.chamadas.append(kw)
        if len(self.chamadas) == 1:
            bloco = SimpleNamespace(type="tool_use", id="t1", name="resumo_situacoes", input={})
            return SimpleNamespace(stop_reason="tool_use", content=[bloco])
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="Pronto.")])


def test_laco_roda_a_ferramenta_e_devolve_o_texto(ler):
    cliente, historico, vistas = ClienteFalso(), [{"role": "user", "content": "Resumo?"}], []
    texto = assistente.responder(cliente, historico, ler, carga.ler_parametros(), "exemplo",
                                 ao_chamar=lambda n, a: vistas.append(n))
    assert texto == "Pronto." and vistas == ["resumo_situacoes"]
    resultado = historico[2]["content"][0]
    assert resultado["tool_use_id"] == "t1" and not resultado["is_error"]
    assert json.loads(resultado["content"])
    pedido = cliente.chamadas[0]
    assert pedido["model"] == assistente.MODELO and pedido["fallbacks"] == "default"
    assert len(historico) == 4  # pergunta, pedido de ferramenta, resultado, resposta
