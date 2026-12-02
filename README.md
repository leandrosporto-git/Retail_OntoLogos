# Retail OntoLogos

Protótipo de apoio à decisão para **diagnóstico e destinação de estoques obsoletos no varejo de moda**,
fundamentado em uma ontologia de domínio (OWL) e implementado com Neo4j.

Projeto Final de Programação (INF2102, PUC-Rio), de Leandro Porto, com orientação do Prof. Sérgio Lifschitz.
Continua o relatório técnico *Ontologia para diagnóstico e destinação de estoques obsoletos no Varejo de Moda*
(Monografias em Ciência da Computação nº 06/2026, DI/PUC-Rio).

> **Estado:** versão 0.3.0 (ontologia V_Zero, revisada pelo especialista em 20/11/2026), prova de conceito em desenvolvimento. Os dados de exemplo são
> fictícios (marcas e filiais inventadas). Os limites das regras (24 meses e 180 dias) seguem o documento de
> definições validado em 17/11/2026; a definição de venda válida e a fórmula de excesso ainda estão em aberto.

## O que o programa faz

1. Lê uma ontologia OWL (`ontologia/retail_ontologos.ttl`) com o vocabulário do domínio: marca, coleção, produto,
   produto-cor, SKU, filial, escopo de rede, classificação com vigência, posição de estoque, posição na rede,
   venda, diagnóstico, evidência, motivo, recomendação e regra de negócio.
2. Carrega no Neo4j marcas, coleções, filiais (com nomes anteriores), produtos, classificações, estoque e vendas (CSV).
3. Executa regras de negócio explícitas e versionadas, escritas em Cypher:
   - **R00 preparação:** consolida o saldo de cada produto-cor nas filiais do escopo, calcula dias sem venda válida
     na rede, meses desde o lançamento e custo de oportunidade, e marca dados inconsistentes (saldo negativo);
   - **R01 diagnóstico:** classifica cada produto-cor com saldo positivo como **Ativo, Antigo com giro, Sem giro em
     atenção, Potencialmente obsoleto** ou **Diagnóstico pendente** (mais de 180 dias sem venda × mais de 24 meses
     desde o lançamento, limites estritos), com as evidências de cada critério;
   - **R02 motivos:** registra motivos que coexistem com a situação (marca descontinuada, produto com defeito,
     produto cancelado, oportunidade local, bloqueio de envio, contínuo com sinal de obsolescência, coleção com mais
     de 5 anos sem giro);
   - **R03 recomendação:** sugere a destinação de cada motivo e de cada potencialmente obsoleto (transferência,
     ação comercial, baixa para produto sem valor comercial (marca descontinuada, coleção com mais de 5 anos,
     defeito sem giro), recolher e enviar à filial de defeito, manter no CD, revisar classificação) e ordena
     as recomendações pelo custo de oportunidade.
4. Mostra tudo numa interface web (Streamlit), incluindo, para cada diagnóstico, as evidências, a regra e a versão,
   e um relatório de produto com as recomendações, exportável para Excel.
5. Tem uma aba **Analista de Planejamento de AI** (Claude) para perguntas em linguagem natural, como "liste os 10 maiores impactos a custo
   dos produtos potencialmente obsoletos e proponha um plano de ação". O Claude não escreve consultas: ele só chama
   seis ferramentas de leitura com consultas Cypher fixas (`src/retail_ontologos/assistente.py`), e a tela mostra
   quais consultas ele fez. Assim os números da resposta são os mesmos do grafo e das regras.

## Como rodar

### Opção A: tudo com Docker (recomendado)

Pré-requisito: [Docker Desktop](https://www.docker.com/products/docker-desktop/).

```bash
docker compose up --build
```

Abra a interface em http://localhost:8501. O navegador do Neo4j fica em http://localhost:7474
(usuário `neo4j`, senha `retail_ontologos`).

### Opção B: Python local + Neo4j Aura (sem instalar banco de dados)

1. Crie uma instância gratuita em [Neo4j Aura](https://neo4j.com/cloud/aura-free/) e guarde a URI e a senha.
2. Copie `.env.example` para `.env` e preencha a URI (`neo4j+s://...`) e a senha.
3. Com Python 3.11 ou mais recente:

```bash
pip install -r requirements.txt
export PYTHONPATH=src                       # no Windows (PowerShell): $env:PYTHONPATH="src"
python -m retail_ontologos.gerar_dados        # gera dados/exemplo/*.csv (opcional: já vêm no repositório)
python -m retail_ontologos.carga              # carrega o grafo (apaga o conteúdo anterior)
python -m retail_ontologos.motor              # roda as regras
streamlit run app/streamlit_app.py
```

### Rodar com dados reais (fora do repositório)

Os dados reais de uma empresa nunca vão para o repositório. Para usá-los:

1. Crie a pasta `dados/real` (ela está no `.gitignore`).
2. Coloque nela a planilha modelo preenchida (`.xlsx`, uma aba por tabela: marcas, colecoes, filiais, produtos,
   produtos_cor, skus, classificacoes, estoque, vendas) ou os CSV de mesmo nome.
3. Coloque também um `parametros.yaml` só com o que muda em relação a `regras/parametros.yaml`, por exemplo:

```yaml
data_referencia: "2026-10-31"          # data da foto de estoque
inicio_historico_vendas: "2025-11-01"  # primeiro dia coberto pelas vendas
escopo: {codigo: OFFPREMIUM, nome: "Off Premium", fachada: "OFF"}  # códigos entre aspas
```

4. Rode com a variável `DADOS` apontando para a pasta:

```bash
DADOS=dados/real docker compose up --build             # Linux/macOS
$env:DADOS="dados/real"; docker compose up --build     # Windows (PowerShell)
```

Os testes usam sempre a base fictícia, mesmo com `DADOS` definida.

### Ativar o assistente (Claude)

A aba Analista de Planejamento de AI usa a API da Anthropic, que é paga por uso (cada pergunta custa alguns centavos de dólar).

1. Crie uma conta em <https://platform.claude.com>, adicione crédito em **Billing** e gere uma chave em
   **API keys** (começa com `sk-ant-`).
2. Na pasta do projeto, crie um arquivo `.env` (pode copiar o `.env.example`) com a linha
   `ANTHROPIC_API_KEY=sk-ant-...`. O `.env` está no `.gitignore`: a chave nunca vai ao repositório.
3. Rode de novo com `docker compose up --build`.

Sem a chave, a aba pede que você cole a chave na própria tela (vale só enquanto a página estiver aberta).
O modelo padrão é `claude-opus-5-5`; para trocar, defina `ANTHROPIC_MODEL` no `.env`. Se o modelo recusar um pedido,
a API repete o pedido automaticamente num modelo reserva (recurso `fallbacks` da API).

### Testes

```bash
python -m pytest
```

Cada questão de competência da ontologia é um teste automatizado (`tests/test_questoes_competencia.py`).
Também há testes de consistência lógica da ontologia com o reasoner HermiT (requer Java) e de conformidade
entre o grafo e a ontologia. Sem Neo4j disponível, os testes que dependem do banco são pulados.

## Estrutura

| Pasta | Conteúdo |
| --- | --- |
| `ontologia/` | Ontologia OWL em Turtle (abre no [Protégé](https://protege.stanford.edu/)) |
| `regras/` | Regras em Cypher (`01_preparacao` a `04_recomendacao`) e `parametros.yaml` com data de referência, escopo, limites e taxa de custo de capital |
| `dados/exemplo/` | Dataset sintético (120 produtos, semente 42, mais 17 casos de controle `CTRL-*`) no formato de marcas, coleções, filiais, produtos, produtos_cor, skus, classificacoes, estoque e vendas |
| `src/retail_ontologos/` | Gerador de dados, carga, motor de regras, leitura da ontologia, assistente (ferramentas do Claude) |
| `app/` | Interface Streamlit |
| `tests/` | Testes automatizados |
| `docs/` | Questões de competência e mapeamento OWL → Neo4j |

## Como mudar uma regra

1. Ajuste os limites em `regras/parametros.yaml` ou a consulta no arquivo `.cypher` correspondente.
2. Suba `versao_regras` em `parametros.yaml` e a versão no cabeçalho da regra (`// regra: R01 | versao: 0.3.0 | ...`).
3. Rode `python -m retail_ontologos.motor` e `python -m pytest`.

## Licença

Código sob licença MIT. Ontologia sob CC BY 4.0. Ver `LICENSE`.
