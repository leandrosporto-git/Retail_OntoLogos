"""Interface do Retail OntoLogos.

Execute com:  streamlit run app/streamlit_app.py
"""
import io
import os
import sys
from pathlib import Path

import altair as alt
import anthropic
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from retail_ontologos import assistente, carga, motor  # noqa: E402
from retail_ontologos.conexao import conectar, pasta_dados  # noqa: E402

st.set_page_config(page_title="Retail OntoLogos", layout="wide")

PARAM = carga.ler_parametros()
JANELAS = {"Últimos 180 dias": 180, "Últimos 12 meses": 365}  # janela da demanda no gráfico
CORES = {"Sem defeito": "#1F5F7A", "Com defeito": "#E8743B"}

SITUACOES = ["Ativo", "AntigoComGiro", "SemGiroEmAtencao", "PotencialmenteObsoleto", "DiagnosticoPendente"]
ROTULOS = {"Ativo": "Ativo", "AntigoComGiro": "Antigo com giro", "SemGiroEmAtencao": "Sem giro em atenção",
           "PotencialmenteObsoleto": "Potencialmente obsoleto", "DiagnosticoPendente": "Diagnóstico pendente"}


@st.cache_resource
def driver():
    return conectar()


def consultar(cypher: str, **params) -> pd.DataFrame:
    with driver().session() as s:
        return pd.DataFrame(s.run(cypher, **params).data())


st.title("Retail OntoLogos")
PASTA = pasta_dados()
st.caption("Diagnóstico e destinação de estoques obsoletos no varejo de moda, com regras explícitas e rastreáveis. "
           + ("Dados de exemplo fictícios." if PASTA.name == "exemplo"
              else f"Dados da pasta {PASTA.name}, foto de estoque de {PARAM['data_referencia']}."))

try:
    driver()
except Exception as erro:
    st.error(f"Não foi possível conectar ao Neo4j. Verifique se ele está rodando e o arquivo .env. Detalhe: {erro}")
    st.stop()

with st.sidebar:
    st.header("Dados")
    if st.button("Recarregar os dados e rodar as regras"):
        with st.spinner("Carregando..."):
            carga.carregar_tudo(pasta_dados())
            motor.executar(verbose=False)
        st.success("Pronto.")
    st.header("Filtros")
    marcas = consultar("MATCH (:Produto)-[:PERTENCE_A_MARCA]->(m:Marca) RETURN DISTINCT m.nome AS nome ORDER BY nome")
    f_marcas = st.multiselect("Marca", marcas["nome"].tolist() if not marcas.empty else [])
    f_condicao = st.radio("Condição do produto", ["Todos", "Sem defeito", "Com defeito"], horizontal=True,
                          help="Com defeito: o produto-cor tem peças numa filial de defeito.")
    f_janela = st.selectbox("Demanda (eixo vertical do gráfico)", list(JANELAS), index=1,
                            help="Peças vendidas (vendas válidas nas filiais do escopo) na janela escolhida. Com 180 dias, todo produto sem giro fica em zero, porque é essa a regra; 12 meses mostra quanto ele vendia antes de parar.")

aba_visao, aba_assistente, aba_produto, aba_relatorio = st.tabs(
    ["Visão geral", "Analista de Planejamento de AI", "Detalhe do produto-cor", "Relatório de produto"])

base = consultar("""
    MATCH (r:PosicaoRede)-[:REFERE_SE_A]->(pc:ProdutoCor)-[:VARIACAO_DE]->(p:Produto)-[:PERTENCE_A_MARCA]->(m:Marca)
    MATCH (r)-[:RECEBE_DIAGNOSTICO]->(:Diagnostico)-[:CLASSIFICADO_COMO]->(s:SituacaoGiroIdade)
    OPTIONAL MATCH (r)-[:NA_FASE]->(f:FaseColecao)
    RETURN pc.codigo AS `Produto-cor`, p.descricao AS Produto, m.nome AS Marca, p.subgrupo AS Subgrupo,
           s.nome AS situacao, f.descricao AS Fase, r.saldoRede AS Saldo, r.idadeMeses AS `Idade (meses)`,
           r.diasSemVenda AS `Dias sem venda`, r.valorACusto AS `Valor a custo (R$)`,
           r.custoOportunidade AS `Custo de oportunidade (R$)`,
           [(r)-[:TEM_MOTIVO]->(:Motivo)-[:DO_TIPO_MOTIVO]->(t) | t.descricao] AS Motivos,
           reduce(tot = 0, q IN [(r)-[:AVALIADA_NO_ESCOPO]->(:EscopoRede)-[:INCLUI_FILIAL]->(:Filial)<-[:OCORREU_EM]-(v:Venda)-[:REFERE_SE_A]->(pc)
                               WHERE v.tipoMovimento IN $tipos AND v.dataVenda <= r.dataReferencia
                                 AND v.dataVenda > r.dataReferencia - duration({days: $dias}) | v.quantidade] | tot + q) AS demanda,
           reduce(tot = 0, q IN [(r)-[:CONSOLIDA]->(pe:PosicaoEstoque)-[:TEM_CONDICAO]->(:CondicaoComercial {nome: 'ComDefeito'})
                               | pe.quantidade] | tot + q) AS pecasComDefeito""",
                 tipos=PARAM["venda_valida"]["tipos"], dias=JANELAS[f_janela])
if base.empty:
    st.warning("O grafo está vazio. Use o botão na barra lateral para carregar os dados de exemplo.")
    st.stop()
base["Situação"] = base.pop("situacao").map(ROTULOS)
col_dem = f"Peças vendidas ({f_janela.lower()})"
base[col_dem] = base.pop("demanda")
base["Condição"] = base.pop("pecasComDefeito").gt(0).map({True: "Com defeito", False: "Sem defeito"})

filtro = base.copy()
if f_marcas:
    filtro = filtro[filtro["Marca"].isin(f_marcas)]
if f_condicao != "Todos":
    filtro = filtro[filtro["Condição"] == f_condicao]

if "cluster" not in st.session_state:
    st.session_state.cluster = None


def escolher(situacao):
    st.session_state.cluster = None if st.session_state.cluster == situacao else situacao


def num(x) -> str:
    return f"{x:,.0f}".replace(",", ".")


def reais_curto(x) -> str:
    """Valor em reais que cabe no card: R$ 107.321, R$ 1,19 mi."""
    return f"R$ {x / 1e6:.2f} mi".replace(".", ",") if abs(x) >= 1e6 else f"R$ {num(x)}"


def pct(parte, todo) -> str:
    return f"{(100 * parte / todo if todo else 0):.0f}% do total"


with aba_visao:
    tot_refs, tot_pecas = len(filtro), filtro["Saldo"].sum()
    tot_valor, tot_custo = filtro["Valor a custo (R$)"].sum(), filtro["Custo de oportunidade (R$)"].sum()
    c1, c2, c3 = st.columns(3)
    c1.metric("Produtos-cor (referências)", num(tot_refs))
    c2.metric("Peças em estoque", num(tot_pecas))
    c3.metric("Estoque a custo", f"R$ {num(tot_valor)}")
    st.caption("Clique num card para ver só os produtos-cor daquela situação no gráfico e na tabela; clique de novo "
               "para voltar a todos.")
    cards = st.columns(len(SITUACOES))
    for coluna, nome in zip(cards, SITUACOES):
        rotulo = ROTULOS[nome]
        grupo = filtro[filtro["Situação"] == rotulo]
        selecionado = st.session_state.cluster == rotulo
        with coluna.container(border=True):
            # Altura fixa do título: "Potencialmente obsoleto" quebra em duas linhas e desalinhava os cards.
            st.markdown(f"<div style='min-height:3.2em;font-weight:600'>{rotulo}</div>", unsafe_allow_html=True)
            custo = grupo["Custo de oportunidade (R$)"].sum()
            st.metric("Custo de oportunidade", reais_curto(custo), help=f"R$ {num(custo)}")
            st.markdown(f"<small>({pct(custo, tot_custo)})<br>"
                        f"{num(grupo['Saldo'].sum())} peças ({pct(grupo['Saldo'].sum(), tot_pecas)})<br>"
                        f"{num(len(grupo))} referências ({pct(len(grupo), tot_refs)})</small>",
                        unsafe_allow_html=True)
            st.button("Mostrando" if selecionado else "Ver no gráfico", key=f"card_{nome}", on_click=escolher,
                      args=(rotulo,), type="primary" if selecionado else "secondary", width="stretch")
    visao = filtro if st.session_state.cluster is None else filtro[filtro["Situação"] == st.session_state.cluster]

    st.subheader("Demanda × idade do estoque" + (f": {st.session_state.cluster}" if st.session_state.cluster else ""))
    pontos = visao.dropna(subset=["Idade (meses)"])
    sem_data = len(visao) - len(pontos)
    limite_x = max(6, int(pontos["Idade (meses)"].max() // 6 + 1) * 6) if not pontos.empty else 6
    eixo_x = alt.X("Idade (meses):Q", title="Idade do estoque (meses desde o lançamento)",
                   scale=alt.Scale(domain=[0, limite_x]),
                   axis=alt.Axis(values=list(range(0, limite_x + 1, 6)), grid=True))
    teto_y = max(10, int(pontos[col_dem].max()) if not pontos.empty else 10)
    marcas_y = [v for v in (0, 1, 3, 10, 30, 100, 300, 1000, 3000, 10000, 30000, 100000) if v <= teto_y]
    dispersao = alt.Chart(pontos).mark_circle(size=90, opacity=0.8, stroke="white", strokeWidth=0.5).encode(
        x=eixo_x,
        y=alt.Y(field=col_dem, type="quantitative", title=f"Demanda: {col_dem.lower()}",
              scale=alt.Scale(type="symlog", domainMin=0, domainMax=teto_y),
              axis=alt.Axis(format=",.0f", values=marcas_y)),
        color=alt.Color("Condição:N", scale=alt.Scale(domain=list(CORES), range=list(CORES.values())),
                        legend=alt.Legend(title=None, orient="top")),
        tooltip=["Produto-cor", "Produto", "Marca", "Situação", "Condição", "Idade (meses)", col_dem, "Saldo",
                 alt.Tooltip("Custo de oportunidade (R$):Q", format=",.0f")])
    limite = PARAM["limites"]["idade_meses"]
    regra = alt.Chart(pd.DataFrame({"x": [limite]})).mark_rule(strokeDash=[6, 4], color="#888").encode(x="x:Q")
    texto = alt.Chart(pd.DataFrame({"x": [limite], "t": [f"{limite} meses"]})).mark_text(
        align="left", dx=4, dy=-6, color="#666", baseline="top").encode(x="x:Q", y=alt.value(0), text="t:N")
    st.altair_chart(alt.layer(regra, texto, dispersao).properties(height=420), width="stretch")
    nota = f"Cada ponto é um produto-cor. A linha tracejada marca o limite de idade da regra ({limite} meses). O eixo vertical usa escala logarítmica, para que produtos de venda baixa e alta caibam no mesmo gráfico."
    if sem_data:
        nota += f" {sem_data} produto(s)-cor sem data de lançamento não aparecem no gráfico (diagnóstico pendente)."
    st.caption(nota)

    st.subheader("Produtos-cor ordenados por custo de oportunidade")
    st.dataframe(visao.sort_values("Custo de oportunidade (R$)", ascending=False, na_position="last"),
                 hide_index=True, width="stretch")
    alertas = consultar("""
        MATCH (r:PosicaoRede)-[:REFERE_SE_A]->(pc) WHERE r.alertaConsistencia IS NOT NULL
        RETURN pc.codigo AS `Produto-cor`, r.saldoRede AS Saldo, r.alertaConsistencia AS Alerta""")
    if not alertas.empty:
        st.info("Posições fora do diagnóstico por inconsistência de dados:")
        st.dataframe(alertas, hide_index=True)

with aba_produto:
    codigo = st.text_input("Produto-cor", value="CTRL-OBSOLETO")
    detalhe = consultar("""
        MATCH (r:PosicaoRede)-[:REFERE_SE_A]->(pc:ProdutoCor {codigo: $codigo})
        MATCH (r)-[:RECEBE_DIAGNOSTICO]->(d)-[:CLASSIFICADO_COMO]->(s), (d)-[:GERADO_POR_REGRA]->(regra)
        RETURN s.descricao AS situacao, regra.id + ' v' + regra.versao AS regra,
               [(d)-[:SUSTENTADO_POR]->(e) | e.criterio + ': ' + e.justificativa] AS evidencias,
               [(r)-[:TEM_MOTIVO]->(m)-[:DO_TIPO_MOTIVO]->(t) | t.descricao + ': ' + m.justificativa] AS motivos,
               [(rec:Recomendacao)-[:CONSIDERA]->(x)<-[:TEM_MOTIVO|RECEBE_DIAGNOSTICO]-(r) |
                  '#' + toString(rec.prioridade) + ' ' + [(rec)-[:SUGERE_ACAO]->(a) | a.descricao][0] + ': ' + rec.justificativa] AS recomendacoes,
               [(r)-[:CONSOLIDA]->(p)-[:ESTA_EM]->(f) | f.nome + ': ' + toString(p.quantidade) + ' peças'] AS posicoes""",
                        codigo=codigo)
    if detalhe.empty:
        st.warning("Produto-cor sem diagnóstico (não encontrado, fora do escopo ou com saldo zero ou negativo).")
    for _, linha in detalhe.iterrows():
        with st.container(border=True):
            st.markdown(f"**{linha['situacao']}** · regra {linha['regra']}")
            st.markdown("Estoque na rede: " + "; ".join(linha["posicoes"]))
            for e in sorted(linha["evidencias"]):
                st.markdown(f"- Evidência {e}")
            for m in linha["motivos"]:
                st.markdown(f"- Motivo: {m}")
            for r in linha["recomendacoes"]:
                st.markdown(f"- Recomendação {r}")

with aba_relatorio:
    recs = consultar("""
        MATCH (rec:Recomendacao)-[:SUGERE_ACAO]->(a:AcaoDestinacao)
        MATCH (rec)-[:CONSIDERA]->(x)<-[:TEM_MOTIVO|RECEBE_DIAGNOSTICO]-(r:PosicaoRede)-[:REFERE_SE_A]->(pc:ProdutoCor)
        OPTIONAL MATCH (x)-[:DO_TIPO_MOTIVO]->(t:TipoMotivo)
        RETURN rec.prioridade AS Prioridade, pc.codigo AS `Produto-cor`,
               coalesce(t.descricao, 'Diagnóstico') AS `Considera`, a.descricao AS `Ação`,
               rec.percentualSugerido AS `%`, rec.justificativa AS Justificativa
        ORDER BY Prioridade""")
    if not recs.empty:
        # junta os dados do produto-cor; o merge interno também aplica os filtros de marca e condição
        colunas = ["Produto-cor", "Produto", "Marca", "Subgrupo", "Situação", "Condição", "Saldo", "Idade (meses)",
                   "Dias sem venda", "Valor a custo (R$)", "Custo de oportunidade (R$)"]
        recs = recs.merge(filtro[colunas], on="Produto-cor", how="inner")
        recs = recs[["Prioridade"] + colunas + ["Considera", "Ação", "%", "Justificativa"]]
        topo_rel = st.columns([3, 1])
        topo_rel[0].caption(f"{num(len(recs))} recomendações, da maior prioridade (maior custo de oportunidade) para a "
                            "menor. Os filtros da barra lateral valem aqui e no arquivo exportado.")

        def para_excel(tabela=recs) -> bytes:
            buffer = io.BytesIO()
            with pd.ExcelWriter(buffer, engine="openpyxl") as escritor:
                tabela.to_excel(escritor, sheet_name="Relatório de produto", index=False)
            return buffer.getvalue()

        topo_rel[1].download_button("Exportar para Excel", data=para_excel, on_click="ignore", width="stretch",
                                    file_name=f"relatorio_produto_{PARAM['data_referencia']}.xlsx",
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    st.dataframe(recs, hide_index=True, width="stretch")

EXEMPLOS = ["Liste os 10 maiores impactos a custo dos produtos potencialmente obsoletos e proponha um plano de ação.",
            "Quais marcas concentram mais estoque potencialmente obsoleto?",
            "Resuma o estoque por situação e diga onde agir primeiro."]
ROTULO_FERRAMENTA = {"resumo_situacoes": "resumo por situação", "resumo_por_marca": "resumo por marca",
                     "ranking_produtos": "ranking de produtos-cor", "diagnosticar_produto": "diagnóstico do produto-cor",
                     "resumo_recomendacoes": "resumo das recomendações", "consultar_regras": "regras e parâmetros"}


def descrever_chamada(nome: str, args: dict) -> str:
    filtros = ", ".join(f"{k}={v}" for k, v in args.items())
    return ROTULO_FERRAMENTA.get(nome, nome) + (f" ({filtros})" if filtros else "")


with aba_assistente:
    st.caption("Pergunte em linguagem natural. O Claude consulta o grafo só por ferramentas de leitura, com as "
               "mesmas regras e números das outras abas, e mostra quais consultas fez. Os filtros da barra lateral "
               "não valem aqui: diga a marca ou a situação na pergunta.")
    chave = os.environ.get("ANTHROPIC_API_KEY", "")
    if not chave:
        st.info("Para usar o assistente, coloque sua chave de API da Anthropic no arquivo .env "
                "(linha ANTHROPIC_API_KEY=...) e reinicie, ou cole a chave abaixo (vale só enquanto a página estiver aberta).")
        chave = st.text_input("Chave de API da Anthropic", type="password")
    if "chat_api" not in st.session_state:
        st.session_state.chat_api, st.session_state.chat_tela = [], []

    topo = st.columns([4, 1])
    if topo[1].button("Nova conversa", width="stretch"):
        st.session_state.chat_api, st.session_state.chat_tela = [], []
    conversa = st.container()  # a conversa fica acima dos exemplos e da caixa de pergunta
    for msg in st.session_state.chat_tela:
        with conversa.chat_message(msg["papel"]):
            if msg.get("consultas"):
                with st.expander(f"{len(msg['consultas'])} consulta(s) ao grafo"):
                    for c in msg["consultas"]:
                        st.markdown(f"- {c}")
            st.markdown(msg["texto"])

    pergunta = None
    if not st.session_state.chat_tela:
        st.markdown("Exemplos:")
        for i, ex in enumerate(EXEMPLOS):
            if st.button(ex, key=f"ex_{i}", disabled=not chave):
                pergunta = ex
    pergunta = st.chat_input("Escreva sua pergunta", disabled=not chave) or pergunta

    if pergunta and chave:
        st.session_state.chat_tela.append({"papel": "user", "texto": pergunta})
        with conversa.chat_message("user"):
            st.markdown(pergunta)
        with conversa.chat_message("assistant"):
            consultas = []
            andamento = st.status("Consultando o grafo...", expanded=False)

            def registrar(nome, args):
                consultas.append(descrever_chamada(nome, args))
                andamento.write(consultas[-1])

            tamanho = len(st.session_state.chat_api)
            st.session_state.chat_api.append({"role": "user", "content": pergunta})
            dados = ("dados de exemplo fictícios" if PASTA.name == "exemplo" else f"pasta {PASTA.name}")
            try:
                texto = assistente.responder(anthropic.Anthropic(api_key=chave), st.session_state.chat_api,
                                             assistente.leitor(driver()), PARAM, dados, ao_chamar=registrar)
            except anthropic.AuthenticationError:
                texto = "A chave de API foi recusada. Confira se copiou a chave inteira, sem espaços."
            except anthropic.APIConnectionError:
                texto = "Não consegui falar com a API da Anthropic. Verifique a conexão com a internet."
            except anthropic.APIStatusError as erro:
                texto = f"A API da Anthropic devolveu um erro ({erro.status_code}): {erro.message}"
            else:
                tamanho = None
            if tamanho is not None:  # erro: tira a pergunta do histórico para a conversa continuar válida
                del st.session_state.chat_api[tamanho:]
            andamento.update(label=f"{len(consultas)} consulta(s) ao grafo", state="complete")
            st.markdown(texto)
        st.session_state.chat_tela.append({"papel": "assistant", "texto": texto, "consultas": consultas})
        st.rerun()  # redesenha sem os exemplos
