"""Assistente em linguagem natural: o Claude responde perguntas consultando o grafo.

O Claude não escreve Cypher. Ele só pode chamar as ferramentas abaixo, todas de leitura,
com consultas fixas e parâmetros validados. Assim cada número da resposta vem do grafo
e das regras versionadas, e o assistente não altera nada no Neo4j.

Precisa de uma chave de API da Anthropic em ANTHROPIC_API_KEY (arquivo .env ou variável de ambiente).
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from typing import Any, Callable

import neo4j
from neo4j import Driver

MODELO = os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5")
MAX_PASSOS = 12          # limite de idas e voltas com ferramentas por pergunta
LIMITE_LINHAS = 50       # nenhuma ferramenta devolve mais que isto

SITUACOES = ["Ativo", "AntigoComGiro", "SemGiroEmAtencao", "PotencialmenteObsoleto", "DiagnosticoPendente"]
CRITERIOS = {"valor_a_custo": "r.valorACusto", "custo_oportunidade": "r.custoOportunidade",
             "saldo": "r.saldoRede", "dias_sem_venda": "r.diasSemVenda", "idade_meses": "r.idadeMeses"}

_FILTROS = {
    "marca": {"type": "string", "description": "Nome exato da marca (opcional). Use resumo_por_marca para ver os nomes."},
    "situacao": {"type": "string", "enum": SITUACOES, "description": "Situação Off Premium do diagnóstico (opcional)."},
    "condicao": {"type": "string", "enum": ["com_defeito", "sem_defeito"],
                 "description": "com_defeito: o produto-cor tem peças numa filial de defeito (opcional)."},
}

FERRAMENTAS: list[dict[str, Any]] = [
    {
        "name": "resumo_situacoes",
        "description": "Totais por situação do diagnóstico (Ativo, Antigo com giro, Sem giro em atenção, "
                       "Potencialmente obsoleto, Diagnóstico pendente): produtos-cor, peças, valor a custo e "
                       "custo de oportunidade. Use para dar a visão geral antes de detalhar.",
        "input_schema": {"type": "object", "properties": {"marca": _FILTROS["marca"], "condicao": _FILTROS["condicao"]},
                         "additionalProperties": False},
    },
    {
        "name": "resumo_por_marca",
        "description": "Totais por marca (produtos-cor, peças, valor a custo, custo de oportunidade), do maior "
                       "valor a custo para o menor. Também serve para descobrir os nomes exatos das marcas.",
        "input_schema": {"type": "object", "properties": {"situacao": _FILTROS["situacao"], "condicao": _FILTROS["condicao"]},
                         "additionalProperties": False},
    },
    {
        "name": "ranking_produtos",
        "description": "Lista os produtos-cor de maior impacto segundo um critério, com saldo, idade, dias sem venda, "
                       "valor a custo, custo de oportunidade, peças com defeito, motivos e ações recomendadas pelas "
                       "regras. Use para perguntas como 'os 10 maiores impactos a custo dos obsoletos'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "criterio": {"type": "string", "enum": list(CRITERIOS),
                             "description": "Ordena do maior para o menor. valor_a_custo = saldo × custo unitário."},
                "limite": {"type": "integer", "minimum": 1, "maximum": LIMITE_LINHAS, "description": "Quantos itens (padrão 10)."},
                **_FILTROS,
                "subgrupo": {"type": "string", "description": "Subgrupo de produto exato, por exemplo VESTIDO (opcional)."},
            },
            "required": ["criterio"],
            "additionalProperties": False,
        },
    },
    {
        "name": "diagnosticar_produto",
        "description": "Diagnóstico completo de um produto-cor: situação, regra que o gerou, evidências, motivos, "
                       "recomendações com prioridade e estoque por filial.",
        "input_schema": {"type": "object", "properties": {"codigo": {"type": "string", "description": "Código do produto-cor."}},
                         "required": ["codigo"], "additionalProperties": False},
    },
    {
        "name": "resumo_recomendacoes",
        "description": "Totais por ação de destinação recomendada (transferência, ação comercial, baixa, recolher "
                       "para filial de defeito, manter no CD, revisar classificação): quantas recomendações, "
                       "produtos-cor, peças e valor a custo envolvidos. Use para montar um plano de ação.",
        "input_schema": {"type": "object", "properties": {"situacao": _FILTROS["situacao"], "marca": _FILTROS["marca"]},
                         "additionalProperties": False},
    },
    {
        "name": "consultar_regras",
        "description": "Regras de negócio carregadas (id, versão, área responsável, arquivo) e os parâmetros em vigor "
                       "(limites de idade e de dias sem venda, taxa do custo de capital etc.).",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

_BASE = """
MATCH (r:PosicaoRede)-[:REFERE_SE_A]->(pc:ProdutoCor)-[:VARIACAO_DE]->(p:Produto)-[:PERTENCE_A_MARCA]->(m:Marca)
MATCH (r)-[:RECEBE_DIAGNOSTICO]->(:Diagnostico)-[:CLASSIFICADO_COMO]->(s:SituacaoGiroIdade)
WITH r, pc, p, m, s,
     reduce(t = 0, q IN [(r)-[:CONSOLIDA]->(pe:PosicaoEstoque)-[:TEM_CONDICAO]->(:CondicaoComercial {nome: 'ComDefeito'})
                         | pe.quantidade] | t + q) AS pecasComDefeito
WHERE ($marca IS NULL OR m.nome = $marca)
  AND ($situacao IS NULL OR s.nome = $situacao)
  AND ($subgrupo IS NULL OR p.subgrupo = $subgrupo)
  AND ($condicao IS NULL OR ($condicao = 'com_defeito') = (pecasComDefeito > 0))
"""

_TOTAIS = """count(r) AS produtosCor, sum(r.saldoRede) AS pecas,
             round(sum(coalesce(r.valorACusto, 0)), 2) AS valorACusto,
             round(sum(coalesce(r.custoOportunidade, 0)), 2) AS custoOportunidade"""


def _filtros(args: dict) -> dict:
    return {"marca": args.get("marca"), "situacao": args.get("situacao"),
            "condicao": args.get("condicao"), "subgrupo": args.get("subgrupo")}


def resumo_situacoes(consultar, args: dict) -> Any:
    return consultar(_BASE + f"RETURN s.nome AS situacao, {_TOTAIS} ORDER BY valorACusto DESC", **_filtros(args))


def resumo_por_marca(consultar, args: dict) -> Any:
    return consultar(_BASE + f"RETURN m.nome AS marca, {_TOTAIS} ORDER BY valorACusto DESC LIMIT {LIMITE_LINHAS}",
                     **_filtros(args))


def ranking_produtos(consultar, args: dict) -> Any:
    criterio = args.get("criterio", "valor_a_custo")
    if criterio not in CRITERIOS:
        raise ValueError(f"critério inválido: {criterio}. Use um de {list(CRITERIOS)}.")
    limite = max(1, min(int(args.get("limite") or 10), LIMITE_LINHAS))
    campo = CRITERIOS[criterio]
    return consultar(_BASE + f"""
        WITH r, pc, p, m, s, pecasComDefeito WHERE {campo} IS NOT NULL
        WITH r, pc, p, m, s, pecasComDefeito ORDER BY {campo} DESC LIMIT $limite
        RETURN pc.codigo AS produtoCor, p.descricao AS produto, m.nome AS marca, p.subgrupo AS subgrupo,
               s.nome AS situacao, r.saldoRede AS saldo, pecasComDefeito, r.idadeMeses AS idadeMeses,
               r.diasSemVenda AS diasSemVenda, r.ultimaVendaValida AS ultimaVendaValida,
               r.valorACusto AS valorACusto, r.custoOportunidade AS custoOportunidade,
               [(r)-[:TEM_MOTIVO]->(:Motivo)-[:DO_TIPO_MOTIVO]->(t) | t.descricao] AS motivos,
               [(rec:Recomendacao)-[:CONSIDERA]->(x)<-[:TEM_MOTIVO|RECEBE_DIAGNOSTICO]-(r) |
                  {{prioridade: rec.prioridade, acao: [(rec)-[:SUGERE_ACAO]->(a) | a.descricao][0],
                   percentual: rec.percentualSugerido, justificativa: rec.justificativa}}] AS recomendacoes""",
                     limite=limite, **_filtros(args))


def diagnosticar_produto(consultar, args: dict) -> Any:
    linhas = consultar("""
        MATCH (r:PosicaoRede)-[:REFERE_SE_A]->(pc:ProdutoCor {codigo: $codigo})-[:VARIACAO_DE]->(p:Produto)
        MATCH (r)-[:RECEBE_DIAGNOSTICO]->(d)-[:CLASSIFICADO_COMO]->(s), (d)-[:GERADO_POR_REGRA]->(regra)
        RETURN pc.codigo AS produtoCor, p.descricao AS produto, p.subgrupo AS subgrupo, pc.cor AS cor,
               pc.dataLancamento AS dataLancamento, pc.origemDataLancamento AS origemDataLancamento,
               s.descricao AS situacao, regra.id + ' v' + regra.versao AS regra,
               r.saldoRede AS saldo, r.idadeMeses AS idadeMeses, r.diasSemVenda AS diasSemVenda,
               r.valorACusto AS valorACusto, r.custoOportunidade AS custoOportunidade,
               [(d)-[:SUSTENTADO_POR]->(e) | e.criterio + ': ' + e.justificativa] AS evidencias,
               [(r)-[:TEM_MOTIVO]->(mo)-[:DO_TIPO_MOTIVO]->(t) | t.descricao + ': ' + mo.justificativa] AS motivos,
               [(rec:Recomendacao)-[:CONSIDERA]->(x)<-[:TEM_MOTIVO|RECEBE_DIAGNOSTICO]-(r) |
                  {prioridade: rec.prioridade, acao: [(rec)-[:SUGERE_ACAO]->(a) | a.descricao][0],
                   percentual: rec.percentualSugerido, justificativa: rec.justificativa}] AS recomendacoes,
               [(r)-[:CONSOLIDA]->(pe)-[:ESTA_EM]->(f) | {filial: f.nome, pecas: pe.quantidade}] AS estoquePorFilial""",
                       codigo=args["codigo"].strip())
    return linhas or {"aviso": "Produto-cor sem diagnóstico: não encontrado, fora do escopo ou com saldo zero."}


def resumo_recomendacoes(consultar, args: dict) -> Any:
    return consultar("""
        MATCH (rec:Recomendacao)-[:SUGERE_ACAO]->(a:AcaoDestinacao)
        MATCH (rec)-[:CONSIDERA]->(x)<-[:TEM_MOTIVO|RECEBE_DIAGNOSTICO]-(r:PosicaoRede)
        MATCH (r)-[:RECEBE_DIAGNOSTICO]->(:Diagnostico)-[:CLASSIFICADO_COMO]->(s:SituacaoGiroIdade)
        MATCH (r)-[:REFERE_SE_A]->(:ProdutoCor)-[:VARIACAO_DE]->(:Produto)-[:PERTENCE_A_MARCA]->(m:Marca)
        WHERE ($marca IS NULL OR m.nome = $marca) AND ($situacao IS NULL OR s.nome = $situacao)
        WITH a, count(DISTINCT rec) AS recomendacoes, collect(DISTINCT r) AS posicoes
        RETURN a.descricao AS acao, recomendacoes, size(posicoes) AS produtosCor,
               reduce(t = 0, x IN posicoes | t + x.saldoRede) AS pecas,
               round(reduce(t = 0.0, x IN posicoes | t + coalesce(x.valorACusto, 0)), 2) AS valorACusto
        ORDER BY valorACusto DESC""", **_filtros(args))


def consultar_regras(consultar, args: dict, parametros: dict | None = None) -> Any:
    regras = consultar("""MATCH (r:RegraNegocio)
        RETURN r.id AS regra, r.versao AS versao, r.areaResponsavel AS area, r.arquivo AS arquivo ORDER BY regra""")
    return {"regras": regras, "parametros": parametros or {}}


EXECUTORES: dict[str, Callable] = {f.__name__: f for f in
                                   (resumo_situacoes, resumo_por_marca, ranking_produtos,
                                    diagnosticar_produto, resumo_recomendacoes, consultar_regras)}


def _serializavel(valor: Any) -> Any:
    if isinstance(valor, (date, datetime)):
        return valor.isoformat()
    if hasattr(valor, "iso_format"):  # datas do driver Neo4j
        return valor.iso_format()
    return str(valor)


def leitor(driver: Driver) -> Callable:
    """Função de consulta somente leitura: a sessão abre em modo READ."""
    def consultar(cypher: str, **params) -> list[dict]:
        with driver.session(default_access_mode=neo4j.READ_ACCESS) as s:
            return s.execute_read(lambda tx: tx.run(cypher, **params).data())
    return consultar


def executar_ferramenta(nome: str, args: dict, consultar: Callable, parametros: dict | None = None) -> str:
    """Roda uma ferramenta e devolve o resultado em JSON (texto) para o Claude."""
    if nome not in EXECUTORES:
        raise ValueError(f"ferramenta desconhecida: {nome}")
    if nome == "consultar_regras":
        resultado = consultar_regras(consultar, args, parametros)
    else:
        resultado = EXECUTORES[nome](consultar, args)
    return json.dumps(resultado, ensure_ascii=False, default=_serializavel)


def instrucoes(parametros: dict, dados: str) -> str:
    lim = parametros["limites"]
    taxa = parametros["financeiro"]["taxa_custo_capital_anual"]
    return f"""Você é o assistente do Retail OntoLogos, um sistema de apoio à decisão sobre estoques obsoletos no varejo de moda.
Quem conversa com você é um planejador de estoque. Responda em português do Brasil, de forma direta.

Base em uso: {dados}. Foto de estoque de {parametros['data_referencia']}, escopo {parametros['escopo']['nome']}.

Como o sistema funciona:
- A unidade de análise é o produto-cor na rede do escopo (todas as filiais somadas).
- Regras versionadas (Cypher) classificam cada produto-cor em uma de 5 situações, cruzando idade e giro:
  Ativo (até {lim['idade_meses']} meses e vendeu nos últimos {lim['dias_sem_venda']} dias);
  Antigo com giro (mais de {lim['idade_meses']} meses e ainda vende);
  Sem giro em atenção (até {lim['idade_meses']} meses e mais de {lim['dias_sem_venda']} dias sem venda);
  Potencialmente obsoleto (mais de {lim['idade_meses']} meses e mais de {lim['dias_sem_venda']} dias sem venda);
  Diagnóstico pendente (falta dado para decidir, como a data de lançamento).
- Valor a custo = saldo em peças × custo unitário.
- Custo de oportunidade = valor a custo × {taxa:.0%} ao ano × dias sem venda ÷ 365.
- Motivos (defeito, oportunidade local de venda em outra filial, coleção com mais de {lim['idade_meses_baixa'] // 12} anos,
  produto cancelado etc.) e recomendações de destinação com prioridade também vêm das regras.

Como responder:
- Use as ferramentas para obter qualquer número. Nunca invente nem estime valores que as ferramentas não deram.
- Mostre listas e rankings em tabela Markdown, com valores em reais no formato R$ 1.234,56.
- Para um plano de ação, parta das recomendações das regras (ação, prioridade, justificativa), agrupe por ação,
  dê ordem de execução pelo impacto e diga quais áreas ou decisões dependem do planejador. Deixe claro o que é
  recomendação das regras e o que é sugestão sua.
- Diga qual ferramenta e qual filtro sustentam os números, para que o resultado seja rastreável.
- Se a pergunta pedir algo que as ferramentas não cobrem, diga isso em vez de adivinhar.
- Você só lê o grafo. Não altera dados nem regras."""


def _texto(conteudo) -> str:
    return "\n\n".join(b.text for b in conteudo if getattr(b, "type", None) == "text").strip()


def responder(cliente, historico: list, consultar: Callable, parametros: dict, dados: str,
              ao_chamar: Callable[[str, dict], None] | None = None) -> str:
    """Envia a conversa ao Claude, roda as ferramentas pedidas e devolve o texto final.

    `historico` é a lista de mensagens da API e é atualizada no lugar (a resposta e as chamadas
    de ferramenta entram nela), para a próxima pergunta ter o contexto.
    """
    sistema = instrucoes(parametros, dados)
    for _ in range(MAX_PASSOS):
        resposta = cliente.beta.messages.create(
            model=MODELO,
            max_tokens=16000,
            system=sistema,
            messages=historico,
            tools=FERRAMENTAS,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            cache_control={"type": "ephemeral"},
            # Se o modelo principal recusar, a API repete o pedido num modelo reserva recomendado.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        historico.append({"role": "assistant", "content": resposta.content})
        if resposta.stop_reason == "refusal":
            return "O modelo não respondeu a este pedido. Tente reformular a pergunta."
        if resposta.stop_reason == "pause_turn":
            continue
        chamadas = [b for b in resposta.content if b.type == "tool_use"]
        if resposta.stop_reason != "tool_use" or not chamadas:
            texto = _texto(resposta.content)
            if resposta.stop_reason == "max_tokens":
                texto += "\n\n_(Resposta cortada por tamanho. Peça a continuação ou uma lista menor.)_"
            return texto
        resultados = []
        for chamada in chamadas:
            if ao_chamar:
                ao_chamar(chamada.name, chamada.input)
            try:
                conteudo, erro = executar_ferramenta(chamada.name, dict(chamada.input), consultar, parametros), False
            except Exception as e:  # o Claude recebe o erro e pode corrigir os argumentos
                conteudo, erro = f"Erro: {e}", True
            resultados.append({"type": "tool_result", "tool_use_id": chamada.id, "content": conteudo, "is_error": erro})
        historico.append({"role": "user", "content": resultados})
    return "Parei depois de muitas consultas seguidas. Tente uma pergunta mais específica."
