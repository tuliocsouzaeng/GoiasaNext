import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import os
import json
import re
import unicodedata
from difflib import SequenceMatcher
import gspread


# _________________________ Checa se login foi feito ______________________________

if not st.session_state.get("authenticated", False):
    st.warning("Você precisa fazer login para acessar esta página.")
    st.switch_page("index.py")  # Redireciona para a tela de login


# _________________________ Constantes ______________________________

STATUS_ABERTOS = ["NO PRAZO", "ATRASADO"]
STATUS_CONCLUIDO = "CONCLUÍDO"
STATUS_CANCELADO = "CANCELADA"

CORES_STATUS = {
    "CONCLUÍDO": "#2E9E5B",
    "NO PRAZO": "#3B82F6",
    "ATRASADO": "#E5484D",
    "CANCELADA": "#9CA3AF",
}

SEM_EXECUTANTE = "(Sem executante)"
SEM_ORIGEM = "(Sem origem)"
SEM_FLUXO = "(Sem fluxo)"

# Meta de ações concluídas dentro do prazo (%)
meta_no_prazo = 80

# Quantidade padrão de executantes exibidos no gráfico (ajustável pelo slider)
TOP_EXECUTANTES_PADRAO = 15

# Vínculo Ações x Paradas (Análise de Pequenas Paradas)
ORIGEM_PEQUENAS_PARADAS = "análise de pequenas paradas"   # comparação sem maiúsc./minúsc.
PLANILHA_PARADAS = "Paradas_25_26"
LIMIAR_SIMILARIDADE = 0.88   # abaixo disso a descrição NÃO é vinculada

COL_DESC_ACAO = "DESCRIÇÃO DE PARADA / OCORRÊNCIA"
COL_DESC_PARADA = "Descrição da Ocorrência"

ICONE_STATUS = {
    "CONCLUÍDO": "🟢",
    "NO PRAZO": "🔵",
    "ATRASADO": "🔴",
    "CANCELADA": "⚪",
}


# _________________________ Importação dos Dados ______________________________

@st.cache_resource
def get_gspread_client():
    GOOGLE_REDE_CREDS = os.getenv("GOOGLE_REDE_CREDS")
    if isinstance(GOOGLE_REDE_CREDS, str):
        info_autenticacao = json.loads(GOOGLE_REDE_CREDS)
    else:
        info_autenticacao = GOOGLE_REDE_CREDS
    return gspread.service_account_from_dict(info_autenticacao)


def normalizar_categoria(serie, rotulo_vazio):
    """Unifica variações de maiúsculas/minúsculas e espaços
    (ex.: 'Reunião diária' / 'Reunião Diária', 'felipe' / 'Felipe'),
    mantendo a grafia mais frequente."""
    s = serie.fillna("").astype(str).str.strip()
    chave = s.str.casefold()
    preenchidos = s != ""
    grafia_mais_comum = (
        s[preenchidos]
        .groupby(chave[preenchidos])
        .agg(lambda x: x.value_counts().idxmax())
    )
    return chave.map(grafia_mais_comum).fillna(rotulo_vazio)


@st.cache_data(ttl=300)
def carregar_dados():
    gc = get_gspread_client()
    planilha = gc.open("Acoes")
    aba = planilha.worksheet("Acoes")
    df = pd.DataFrame(aba.get_all_records())

    # Remove linhas sem ação descrita (linhas em branco)
    df = df[df["AÇÃO"].astype(str).str.strip() != ""].copy()

    # Datas
    df["DATA_ABERTURA"] = pd.to_datetime(df["ABERTURA"], format="%d/%m/%Y", errors="coerce")
    df["DATA_PRAZO"] = pd.to_datetime(df["PRAZO"], format="%d/%m/%Y", errors="coerce")
    df["DATA_FECHAMENTO"] = pd.to_datetime(df["FECHAMENTO"], format="%d/%m/%Y", errors="coerce")

    # Status
    df["STATUS"] = df["STATUS"].astype(str).str.strip().str.upper()

    # Origem e Executante padronizados
    df["ORIGEM_N"] = normalizar_categoria(df["ORIGEM"], SEM_ORIGEM)

    # Na planilha, ações canceladas trazem "CANCELADA" no campo EXECUTANTE
    executante = df["EXECUTANTE"].astype(str).str.strip()
    executante = executante.where(executante.str.upper() != "CANCELADA", "")
    df["EXECUTANTE_N"] = normalizar_categoria(executante, SEM_EXECUTANTE)

    # Fluxo (OS, Não se aplica, Gestão de Mudanças) padronizado
    fluxo = df["FLUXO"] if "FLUXO" in df.columns else pd.Series("", index=df.index)
    df["FLUXO_N"] = normalizar_categoria(fluxo, SEM_FLUXO)

    # Campos calculados
    hoje = pd.Timestamp.today().normalize()
    concluida = df["STATUS"] == STATUS_CONCLUIDO

    df["DIAS_CICLO"] = (df["DATA_FECHAMENTO"] - df["DATA_ABERTURA"]).dt.days
    df["DESVIO_PRAZO_DIAS"] = (df["DATA_FECHAMENTO"] - df["DATA_PRAZO"]).dt.days
    df["CONCLUIDA_NO_PRAZO"] = concluida & (df["DESVIO_PRAZO_DIAS"] <= 0)
    df["DIAS_EM_ATRASO"] = (hoje - df["DATA_PRAZO"]).dt.days.where(df["STATUS"] == "ATRASADO")
    df["DIAS_PARA_VENCER"] = (df["DATA_PRAZO"] - hoje).dt.days.where(df["STATUS"] == "NO PRAZO")

    return df


# _________________ Vínculo Ações x Paradas (funções auxiliares) _________________

def normalizar_texto(valor):
    """Minúsculas, sem acentos, sem pontuação e com espaços únicos.
    Serve só para comparar descrições (o texto original é preservado para exibição)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^\w\s]", " ", texto.casefold())
    return re.sub(r"\s+", " ", texto).strip()


@st.cache_data(ttl=300)
def carregar_paradas():
    gc = get_gspread_client()
    planilha = gc.open(PLANILHA_PARADAS)
    try:
        aba = planilha.worksheet(PLANILHA_PARADAS)
    except gspread.WorksheetNotFound:
        aba = planilha.sheet1
    df = pd.DataFrame(aba.get_all_records())

    df["INICIO"] = pd.to_datetime(df["Início (Data/Hora)"], dayfirst=True, errors="coerce")
    df["FIM"] = pd.to_datetime(df["Fim (Data/Hora)"], dayfirst=True, errors="coerce")
    df["DURACAO_H"] = pd.to_numeric(
        df["Duração (Horas)"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce",
    )
    df["CHAVE"] = df[COL_DESC_PARADA].map(normalizar_texto)
    return df[df["CHAVE"] != ""].copy()


def _numeros(texto):
    return set(re.findall(r"\d+", texto))


def _melhor_correspondencia(chave, chaves_paradas, conjunto_paradas):
    """Retorna (chave_da_parada, similaridade, tipo) ou None."""
    if chave in conjunto_paradas:
        return chave, 1.0, "Exata"

    melhor, melhor_score = None, 0.0
    for candidata in chaves_paradas:
        maior = max(len(chave), len(candidata))
        if abs(len(chave) - len(candidata)) > maior * 0.3:
            continue
        sm = SequenceMatcher(None, chave, candidata)
        if sm.real_quick_ratio() < LIMIAR_SIMILARIDADE or sm.quick_ratio() < LIMIAR_SIMILARIDADE:
            continue
        score = sm.ratio()
        if score > melhor_score:
            melhor, melhor_score = candidata, score

    if melhor is None or melhor_score < LIMIAR_SIMILARIDADE:
        return None

    # Números diferentes (ex.: esteira 7601 x 7604) indicam equipamentos diferentes
    n1, n2 = _numeros(chave), _numeros(melhor)
    if n1 and n2 and n1 != n2:
        return None
    return melhor, melhor_score, "Aproximada"


@st.cache_data(ttl=300)
def mapear_descricoes(descricoes, chaves_paradas):
    """Para cada descrição de ação (texto original), devolve a lista de
    (chave_da_parada, similaridade, tipo) encontrada.
    Descrições com várias linhas, quando o texto inteiro não casa, são
    comparadas linha a linha (uma ação pode ter nascido de mais de uma parada)."""
    conjunto = set(chaves_paradas)
    resultado = {}
    for texto in descricoes:
        inteira = _melhor_correspondencia(normalizar_texto(texto), chaves_paradas, conjunto)
        if inteira:
            resultado[texto] = [inteira]
            continue

        linhas = [l for l in re.split(r"[\r\n]+", texto) if normalizar_texto(l)]
        achados = {}
        if len(linhas) > 1:
            for linha in linhas:
                m = _melhor_correspondencia(normalizar_texto(linha), chaves_paradas, conjunto)
                if m and (m[0] not in achados or m[1] > achados[m[0]][1]):
                    achados[m[0]] = m
        resultado[texto] = list(achados.values())
    return resultado


def vincular_acoes_paradas(acoes_pp, paradas):
    """Tabela de vínculos: uma linha por (ação, falha)."""
    descricoes = tuple(
        sorted({str(t) for t in acoes_pp[COL_DESC_ACAO].dropna() if normalizar_texto(t)})
    )
    chaves = tuple(sorted(paradas["CHAVE"].unique()))
    mapa = mapear_descricoes(descricoes, chaves)

    linhas = []
    for idx, texto in acoes_pp[COL_DESC_ACAO].items():
        if pd.isna(texto):
            continue
        for chave, score, tipo in mapa.get(str(texto), []):
            linhas.append({"IDX_ACAO": idx, "CHAVE": chave, "CORRESPONDENCIA": tipo, "SIMILARIDADE": score})
    return pd.DataFrame(linhas, columns=["IDX_ACAO", "CHAVE", "CORRESPONDENCIA", "SIMILARIDADE"])


acoes = carregar_dados()

if acoes.empty:
    st.title("Indicadores de Ações")
    st.warning("Nenhuma ação encontrada na planilha.")
    st.stop()


# _________________________ Aplicação de Filtros _____________________________

def limites_datas(serie):
    validas = serie.dropna()
    if validas.empty:
        hoje = pd.Timestamp.today().date()
        return hoje, hoje
    return validas.min().date(), validas.max().date()


abertura_min, abertura_max = limites_datas(acoes["DATA_ABERTURA"])
fechamento_min, fechamento_max = limites_datas(acoes["DATA_FECHAMENTO"])

hoje_data = pd.Timestamp.today().normalize()

OPCOES_PERIODO = ["Todo o período", "Este ano (01/01 até hoje)", "Personalizado"]


def seletor_periodo(titulo, chave, data_min, data_max):
    """Retorna (data_inicial, data_final) a ser aplicada ou None (sem filtro)."""
    opcao = st.radio(titulo, OPCOES_PERIODO, horizontal=True, key=f"{chave}_opcao")

    if opcao == OPCOES_PERIODO[1]:
        return pd.Timestamp(year=hoje_data.year, month=1, day=1), hoje_data

    if opcao == OPCOES_PERIODO[2]:
        intervalo = st.date_input(
            f"{titulo} - intervalo",
            value=(data_min, data_max),
            min_value=data_min,
            max_value=data_max,
            format="DD/MM/YYYY",
            key=f"{chave}_intervalo",
        )
        if len(intervalo) == 2:
            return pd.Timestamp(intervalo[0]), pd.Timestamp(intervalo[1])

    return None


st.title("Indicadores de Ações")

with st.expander("Abrir Filtros"):
    origem_selecionada = st.multiselect(
        "Selecione a Origem",
        sorted(acoes["ORIGEM_N"].unique().tolist()),
    )
    executante_selecionado = st.multiselect(
        "Selecione o Executante",
        sorted(acoes["EXECUTANTE_N"].unique().tolist()),
    )
    status_selecionado = st.multiselect(
        "Selecione o Status",
        ["NO PRAZO", "ATRASADO", "CONCLUÍDO", "CANCELADA"],
    )
    fluxo_selecionado = st.multiselect(
        "Selecione o Fluxo",
        sorted(acoes["FLUXO_N"].unique().tolist()),
    )
    intervalo_abertura = seletor_periodo(
        "Data de Abertura", "abertura", abertura_min, abertura_max
    )
    intervalo_fechamento = seletor_periodo(
        "Data de Fechamento", "fechamento", fechamento_min, fechamento_max
    )
    st.caption(
        "Ao filtrar a Abertura ou o Fechamento, ações sem essa data "
        "(ex.: canceladas, ou em aberto no caso do Fechamento) ficam fora do resultado."
    )


acoes_filtradas = acoes.copy()

if origem_selecionada:
    acoes_filtradas = acoes_filtradas[acoes_filtradas["ORIGEM_N"].isin(origem_selecionada)]

if executante_selecionado:
    acoes_filtradas = acoes_filtradas[acoes_filtradas["EXECUTANTE_N"].isin(executante_selecionado)]

if status_selecionado:
    acoes_filtradas = acoes_filtradas[acoes_filtradas["STATUS"].isin(status_selecionado)]

if fluxo_selecionado:
    acoes_filtradas = acoes_filtradas[acoes_filtradas["FLUXO_N"].isin(fluxo_selecionado)]

# Abertura
if intervalo_abertura is not None:
    ini, fim = intervalo_abertura
    acoes_filtradas = acoes_filtradas[
        (acoes_filtradas["DATA_ABERTURA"] >= ini) & (acoes_filtradas["DATA_ABERTURA"] <= fim)
    ]

# Fechamento
if intervalo_fechamento is not None:
    ini, fim = intervalo_fechamento
    acoes_filtradas = acoes_filtradas[
        (acoes_filtradas["DATA_FECHAMENTO"] >= ini) & (acoes_filtradas["DATA_FECHAMENTO"] <= fim)
    ]


# _________________________ Criação da Página ___________________________

if acoes_filtradas.empty:
    st.info("Nenhuma ação encontrada com os filtros selecionados.")
    st.stop()


# _______________ Geração de Informações ________________________

total_acoes = len(acoes_filtradas)

concluidas = acoes_filtradas[acoes_filtradas["STATUS"] == STATUS_CONCLUIDO]
abertas = acoes_filtradas[acoes_filtradas["STATUS"].isin(STATUS_ABERTOS)]
atrasadas = acoes_filtradas[acoes_filtradas["STATUS"] == "ATRASADO"]
no_prazo_abertas = acoes_filtradas[acoes_filtradas["STATUS"] == "NO PRAZO"]
canceladas = acoes_filtradas[acoes_filtradas["STATUS"] == STATUS_CANCELADO]

qtd_concluidas = len(concluidas)
qtd_abertas = len(abertas)
qtd_atrasadas = len(atrasadas)
qtd_canceladas = len(canceladas)

# Base válida = exclui canceladas
base_valida = total_acoes - qtd_canceladas

# % de conclusão
percentual_conclusao = qtd_concluidas / base_valida * 100 if base_valida > 0 else 0

# % concluídas no prazo
qtd_concl_no_prazo = int(concluidas["CONCLUIDA_NO_PRAZO"].sum())
percentual_no_prazo = qtd_concl_no_prazo / qtd_concluidas * 100 if qtd_concluidas > 0 else 0

# % de ações abertas que estão atrasadas
percentual_atrasadas = qtd_atrasadas / qtd_abertas * 100 if qtd_abertas > 0 else 0

# Tempo médio de conclusão (abertura -> fechamento)
ciclo_validos = concluidas["DIAS_CICLO"].dropna()
ciclo_medio = ciclo_validos.mean() if not ciclo_validos.empty else 0

# Atraso médio das ações em atraso (hoje - prazo)
atraso_validos = atrasadas["DIAS_EM_ATRASO"].dropna()
atraso_medio = atraso_validos.mean() if not atraso_validos.empty else 0

# Ações que vencem nos próximos 7 dias
vencem_7_dias = int(
    no_prazo_abertas["DIAS_PARA_VENCER"].between(0, 7).sum()
)

# Atraso médio das concluídas fora do prazo
fora_prazo = concluidas[concluidas["DESVIO_PRAZO_DIAS"] > 0]["DESVIO_PRAZO_DIAS"]
atraso_medio_concluidas = fora_prazo.mean() if not fora_prazo.empty else 0


# _________________ Layout da Página ___________________________

# Linha 1
l1c1, l1c2, l1c3 = st.columns(3)

# Linha 2
l2c1, l2c2, l2c3 = st.columns(3)

# Linha 3
l3c1, l3c2, l3c3 = st.columns(3)

# Abas (logo após os cards de indicadores)
tab_geral, tab_paradas = st.tabs(["Informações Gerais", "Ações por Parada"])

# Linhas de gráficos (dentro da aba "Informações Gerais")
l4c1 = tab_geral.container()
l5c1 = tab_geral.container()
l6c1 = tab_geral.container()
l7c1 = tab_geral.container()
l8c1 = tab_geral.container()
l9c1 = tab_geral.container()
l10c1 = tab_geral.container()
l_fluxo = tab_geral.container()


# __________________ Visualização das Informações ______________

# Linha 1
with l1c1:
    st.metric("Total de Ações", total_acoes)
    st.caption(f"{qtd_canceladas} cancelada(s) incluída(s) no total.")

with l1c2:
    st.metric("% de Conclusão", f"{percentual_conclusao:.1f}%")

with l1c3:
    st.metric(
        "% Concluídas no Prazo",
        f"{percentual_no_prazo:.1f}%",
        delta=f"{percentual_no_prazo - meta_no_prazo:.1f} p.p. vs meta ({meta_no_prazo}%)",
    )

# Linha 2
with l2c1:
    st.metric("Ações em Aberto", qtd_abertas)

with l2c2:
    st.metric(
        "Ações Atrasadas",
        qtd_atrasadas,
        delta=f"{percentual_atrasadas:.1f}% das abertas",
        delta_color="inverse",
    )

with l2c3:
    st.metric("Vencem em até 7 dias", vencem_7_dias)

# Linha 3
with l3c1:
    st.metric("Tempo Médio de Conclusão", f"{ciclo_medio:.0f} dias")

    with st.popover("Como é calculado?"):
        st.write("""
        Média de (Fechamento − Abertura) das ações concluídas.
        """)

with l3c2:
    st.metric("Atraso Médio (em aberto)", f"{atraso_medio:.0f} dias")

    with st.popover("Como é calculado?"):
        st.write("""
        Média de (Hoje − Prazo) das ações com Status **Atrasado**.
        """)

with l3c3:
    st.metric("Atraso Médio (concluídas fora do prazo)", f"{atraso_medio_concluidas:.0f} dias")

    with st.popover("Como é calculado?"):
        st.write("""
        Média de (Fechamento − Prazo) das ações concluídas após o prazo.
        """)


# Gráfico 1 - Status
with l4c1:
    status_count = (
        acoes_filtradas["STATUS"]
        .value_counts()
        .reset_index()
    )
    status_count.columns = ["Status", "Quantidade"]

    fig = px.bar(
        status_count,
        x="Status",
        y="Quantidade",
        text="Quantidade",
        color="Status",
        color_discrete_map=CORES_STATUS,
        title="Ações por Status",
    )
    fig.update_traces(textposition="outside")
    fig.update_layout(showlegend=False)

    st.plotly_chart(fig, use_container_width=True)


# Gráfico 2 - Origem x Status
with l5c1:
    origem_status = (
        acoes_filtradas
        .groupby(["ORIGEM_N", "STATUS"])
        .size()
        .reset_index(name="Quantidade")
    )
    ordem_origem = (
        origem_status.groupby("ORIGEM_N")["Quantidade"].sum()
        .sort_values(ascending=False).index.tolist()
    )

    fig = px.bar(
        origem_status,
        y="ORIGEM_N",
        x="Quantidade",
        color="STATUS",
        orientation="h",
        color_discrete_map=CORES_STATUS,
        category_orders={"ORIGEM_N": ordem_origem},
        title="Ações por Origem e Status",
        labels={"ORIGEM_N": "Origem", "STATUS": "Status"},
    )
    # autorange "reversed": a primeira categoria (maior) fica no topo
    fig.update_yaxes(categoryorder="array", categoryarray=ordem_origem, autorange="reversed")
    fig.update_layout(height=max(400, 28 * len(ordem_origem) + 150))

    st.plotly_chart(fig, use_container_width=True)


# Gráfico 3 - Executante x Status
with l6c1:
    exec_status = (
        acoes_filtradas
        .groupby(["EXECUTANTE_N", "STATUS"])
        .size()
        .reset_index(name="Quantidade")
    )
    total_por_exec = (
        exec_status.groupby("EXECUTANTE_N")["Quantidade"]
        .sum()
        .sort_values(ascending=False)
    )
    qtd_executantes = len(total_por_exec)

    if qtd_executantes > 1:
        top_n = st.slider(
            "Quantidade de executantes no gráfico",
            min_value=1,
            max_value=qtd_executantes,
            value=min(TOP_EXECUTANTES_PADRAO, qtd_executantes),
        )
    else:
        top_n = qtd_executantes

    top_exec = total_por_exec.head(top_n)
    exec_status = exec_status[exec_status["EXECUTANTE_N"].isin(top_exec.index)]
    ordem_exec = top_exec.index.tolist()  # maior primeiro

    fig = px.bar(
        exec_status,
        y="EXECUTANTE_N",
        x="Quantidade",
        color="STATUS",
        orientation="h",
        color_discrete_map=CORES_STATUS,
        category_orders={"EXECUTANTE_N": ordem_exec},
        title=f"Ações por Executante e Status (Top {top_n})",
        labels={"EXECUTANTE_N": "Executante", "STATUS": "Status"},
    )
    fig.update_yaxes(categoryorder="array", categoryarray=ordem_exec, autorange="reversed")
    fig.update_layout(height=max(400, 28 * len(ordem_exec) + 150))

    st.plotly_chart(fig, use_container_width=True)


# Gráfico 4 - Abertas x Fechadas por mês + saldo acumulado
with l7c1:
    datas_abertura = acoes_filtradas["DATA_ABERTURA"].dropna()
    datas_fechamento = acoes_filtradas["DATA_FECHAMENTO"].dropna()

    if datas_abertura.empty and datas_fechamento.empty:
        st.info("Sem datas disponíveis para montar a evolução mensal.")
    else:
        abertas_mes = datas_abertura.dt.to_period("M").value_counts().sort_index()
        fechadas_mes = datas_fechamento.dt.to_period("M").value_counts().sort_index()

        inicio = min(
            [s.index.min() for s in (abertas_mes, fechadas_mes) if not s.empty]
        )
        fim = max(
            [s.index.max() for s in (abertas_mes, fechadas_mes) if not s.empty]
        )
        meses = pd.period_range(inicio, fim, freq="M")

        evolucao = pd.DataFrame(index=meses)
        evolucao["Abertas"] = abertas_mes.reindex(meses, fill_value=0)
        evolucao["Fechadas"] = fechadas_mes.reindex(meses, fill_value=0)
        evolucao["Saldo acumulado"] = (evolucao["Abertas"] - evolucao["Fechadas"]).cumsum()
        evolucao["Mês"] = evolucao.index.to_timestamp()

        fig = go.Figure()
        fig.add_bar(x=evolucao["Mês"], y=evolucao["Abertas"], name="Abertas", marker_color="#3B82F6")
        fig.add_bar(x=evolucao["Mês"], y=evolucao["Fechadas"], name="Fechadas", marker_color="#2E9E5B")
        fig.add_trace(
            go.Scatter(
                x=evolucao["Mês"],
                y=evolucao["Saldo acumulado"],
                name="Saldo acumulado (backlog)",
                mode="lines+markers",
                line=dict(color="#E5484D", width=3),
                yaxis="y2",
            )
        )
        fig.update_layout(
            title="Ações Abertas x Fechadas por Mês",
            barmode="group",
            xaxis_title="Mês",
            yaxis_title="Quantidade",
            yaxis2=dict(title="Saldo acumulado", overlaying="y", side="right", showgrid=False),
            legend=dict(orientation="h", y=-0.2),
        )

        st.plotly_chart(fig, use_container_width=True)


# Gráfico 5 - % no prazo por mês de fechamento
with l8c1:
    concl_datas = concluidas.dropna(subset=["DATA_FECHAMENTO"]).copy()

    if concl_datas.empty:
        st.info("Sem ações concluídas para calcular o cumprimento de prazo.")
    else:
        concl_datas["Mês"] = concl_datas["DATA_FECHAMENTO"].dt.to_period("M").dt.to_timestamp()
        prazo_mes = (
            concl_datas.groupby("Mês")
            .agg(Concluidas=("STATUS", "size"), NoPrazo=("CONCLUIDA_NO_PRAZO", "sum"))
            .reset_index()
        )
        prazo_mes["% no Prazo"] = (prazo_mes["NoPrazo"] / prazo_mes["Concluidas"] * 100).round(1)

        fig = px.line(
            prazo_mes,
            x="Mês",
            y="% no Prazo",
            markers=True,
            title="% de Ações Concluídas no Prazo (por mês de fechamento)",
            hover_data=["Concluidas", "NoPrazo"],
        )
        fig.add_hline(
            y=meta_no_prazo,
            line_dash="dash",
            line_color="#E5484D",
            annotation_text=f"Meta {meta_no_prazo}%",
        )
        fig.update_layout(yaxis_title="% no Prazo", yaxis_range=[0, 105], xaxis_title="Mês de Fechamento")

        st.plotly_chart(fig, use_container_width=True)


# Gráfico 6 - Aging das ações atrasadas
with l9c1:
    atraso_dias = atrasadas["DIAS_EM_ATRASO"].dropna()

    if atraso_dias.empty:
        st.info("Não há ações atrasadas no filtro selecionado.")
    else:
        faixas = pd.cut(
            atraso_dias,
            bins=[-1, 30, 60, 90, 180, 365, float("inf")],
            labels=["Até 30 dias", "31–60 dias", "61–90 dias", "91–180 dias", "181–365 dias", "> 365 dias"],
        )
        aging = faixas.value_counts().reindex(faixas.cat.categories, fill_value=0).reset_index()
        aging.columns = ["Faixa de Atraso", "Quantidade"]

        fig = px.bar(
            aging,
            x="Faixa de Atraso",
            y="Quantidade",
            text="Quantidade",
            title="Ações Atrasadas por Faixa de Atraso (Aging)",
        )
        fig.update_traces(textposition="outside", marker_color="#E5484D")

        st.plotly_chart(fig, use_container_width=True)


# Gráfico 7 - Tempo médio de conclusão por origem
with l10c1:
    ciclo_origem = (
        concluidas.dropna(subset=["DIAS_CICLO"])
        .groupby("ORIGEM_N")
        .agg(Tempo_Medio=("DIAS_CICLO", "mean"), Concluidas=("DIAS_CICLO", "size"))
        .reset_index()
        .sort_values("Tempo_Medio")
    )

    if ciclo_origem.empty:
        st.info("Sem ações concluídas para calcular o tempo médio por origem.")
    else:
        ciclo_origem["Tempo_Medio"] = ciclo_origem["Tempo_Medio"].round(1)

        fig = px.bar(
            ciclo_origem,
            y="ORIGEM_N",
            x="Tempo_Medio",
            orientation="h",
            text="Tempo_Medio",
            hover_data=["Concluidas"],
            title="Tempo Médio de Conclusão por Origem (dias)",
            labels={"ORIGEM_N": "Origem", "Tempo_Medio": "Dias", "Concluidas": "Ações concluídas"},
        )
        fig.update_traces(textposition="outside")
        fig.update_layout(height=max(400, 28 * len(ciclo_origem) + 150))

        st.plotly_chart(fig, use_container_width=True)


# Gráfico 8 - Ações por classificação do Fluxo
with l_fluxo:
    fluxo_count = (
        acoes_filtradas["FLUXO_N"]
        .value_counts()
        .reset_index()
    )
    fluxo_count.columns = ["Fluxo", "Quantidade"]

    fig = px.bar(
        fluxo_count,
        x="Fluxo",
        y="Quantidade",
        text="Quantidade",
        title="Ações por Fluxo",
    )
    fig.update_traces(textposition="outside", marker_color="#3B82F6")
    fig.update_layout(showlegend=False)

    st.plotly_chart(fig, use_container_width=True)


# __________________ Ações x Paradas (Análise de Pequenas Paradas) ______________

with tab_paradas:
    st.subheader("Ações x Paradas — Análise de Pequenas Paradas")

    acoes_pp = acoes_filtradas[
        acoes_filtradas["ORIGEM_N"].str.strip().str.casefold() == ORIGEM_PEQUENAS_PARADAS
    ]

    if acoes_pp.empty:
        st.info("Nenhuma ação de 'Análise de Pequenas Paradas' no filtro selecionado.")
    else:
        try:
            paradas = carregar_paradas()
        except Exception as erro:
            st.error(f"Não foi possível carregar a planilha de paradas: {erro}")
            paradas = None

        if paradas is not None:
            vinculos = vincular_acoes_paradas(acoes_pp, paradas)

            qtd_pp = len(acoes_pp)
            qtd_vinculadas = vinculos["IDX_ACAO"].nunique()
            st.caption(
                f"{qtd_vinculadas} de {qtd_pp} ações de Pequenas Paradas foram vinculadas a uma falha. "
                "O vínculo compara a descrição da ação com a 'Descrição da Ocorrência' das paradas "
                "(ignorando maiúsculas, acentos e pontuação; textos muito parecidos aparecem como 'Aproximada'). "
                "Os filtros acima também valem para esta seção."
            )

            if vinculos.empty:
                st.info("Nenhuma ação pôde ser vinculada a uma parada.")
            else:
                # --- Resumo por falha -------------------------------------------------
                v = vinculos.merge(
                    acoes_pp[["STATUS"]], left_on="IDX_ACAO", right_index=True, how="left"
                )
                resumo_acoes = (
                    v.groupby("CHAVE")
                    .agg(
                        Acoes=("IDX_ACAO", "nunique"),
                        Em_Aberto=("STATUS", lambda s: s.isin(STATUS_ABERTOS).sum()),
                        Atrasadas=("STATUS", lambda s: (s == "ATRASADO").sum()),
                    )
                )

                paradas_falha = paradas[paradas["CHAVE"].isin(resumo_acoes.index)]
                resumo_paradas = paradas_falha.groupby("CHAVE").agg(
                    Falha=(COL_DESC_PARADA, lambda s: s.value_counts().idxmax()),
                    Area=("Área / Setor", lambda s: s.value_counts().idxmax()),
                    Ocorrencias=("CHAVE", "size"),
                    Horas_Paradas=("DURACAO_H", "sum"),
                    Ultima_Ocorrencia=("INICIO", "max"),
                )

                tabela_falhas = (
                    resumo_paradas.join(resumo_acoes)
                    .reset_index()
                    .sort_values(["Horas_Paradas", "Ocorrencias"], ascending=False)
                    .reset_index(drop=True)
                )
                tabela_falhas["Horas_Paradas"] = tabela_falhas["Horas_Paradas"].round(1)

                busca = st.text_input(
                    "Buscar falha",
                    placeholder="Digite parte da descrição (ex.: caldeira, esteira, picador)",
                    key="busca_falha_pp",
                )
                if busca.strip():
                    termo = normalizar_texto(busca)
                    tabela_falhas = tabela_falhas[
                        tabela_falhas["Falha"].map(normalizar_texto).str.contains(termo, regex=False)
                    ].reset_index(drop=True)

                if tabela_falhas.empty:
                    st.info("Nenhuma falha encontrada para essa busca.")
                else:
                    st.markdown("**Selecione uma falha** (clique na linha) para ver as ações relacionadas:")
                    exibicao = tabela_falhas[
                        ["Falha", "Area", "Ocorrencias", "Horas_Paradas", "Ultima_Ocorrencia",
                         "Acoes", "Em_Aberto", "Atrasadas"]
                    ].rename(columns={
                        "Area": "Área / Setor",
                        "Ocorrencias": "Ocorrências",
                        "Horas_Paradas": "Horas paradas",
                        "Ultima_Ocorrencia": "Última ocorrência",
                        "Acoes": "Ações",
                        "Em_Aberto": "Em aberto",
                    })

                    config_colunas = {
                        "Falha": st.column_config.TextColumn(width="large"),
                        "Última ocorrência": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                    }

                    linha_escolhida = None
                    try:
                        evento = st.dataframe(
                            exibicao,
                            hide_index=True,
                            height=350,
                            column_config=config_colunas,
                            on_select="rerun",
                            selection_mode="single-row",
                            key="tabela_falhas_pp",
                        )
                        if evento.selection.rows:
                            linha_escolhida = evento.selection.rows[0]
                    except TypeError:
                        # Versões antigas do Streamlit (sem seleção em tabela): usa lista suspensa
                        st.dataframe(exibicao, hide_index=True, height=350, column_config=config_colunas)
                        escolha = st.selectbox(
                            "Falha", [None] + list(range(len(tabela_falhas))),
                            format_func=lambda i: "Selecione..." if i is None else tabela_falhas.loc[i, "Falha"][:120],
                            key="select_falha_pp",
                        )
                        linha_escolhida = escolha

                    # --- Painel da falha selecionada -------------------------------------
                    if linha_escolhida is None or linha_escolhida >= len(tabela_falhas):
                        st.info("Selecione uma falha na tabela para abrir o painel de ações relacionadas.")
                    else:
                        falha = tabela_falhas.iloc[linha_escolhida]
                        chave = falha["CHAVE"]

                        with st.container(border=True):
                            st.markdown(f"### 🔧 {falha['Falha']}")
                            st.caption(f"Área / Setor: {falha['Area']}")

                            pc1, pc2, pc3, pc4 = st.columns(4)
                            pc1.metric("Ocorrências da parada", int(falha["Ocorrencias"]))
                            pc2.metric("Horas paradas", f"{falha['Horas_Paradas']:.1f} h")
                            pc3.metric("Ações relacionadas", int(falha["Acoes"]))
                            pc4.metric(
                                "Em aberto / Atrasadas",
                                f"{int(falha['Em_Aberto'])} / {int(falha['Atrasadas'])}",
                            )

                            aba_acoes, aba_paradas = st.tabs(["Ações relacionadas", "Ocorrências da parada"])

                            with aba_acoes:
                                v_falha = vinculos[vinculos["CHAVE"] == chave]
                                acoes_falha = (
                                    acoes_pp.loc[v_falha["IDX_ACAO"]]
                                    .join(v_falha.set_index("IDX_ACAO")[["CORRESPONDENCIA", "SIMILARIDADE"]])
                                    .sort_values("DATA_PRAZO")
                                )

                                if (acoes_falha["CORRESPONDENCIA"] == "Aproximada").any():
                                    st.caption(
                                        "ℹ️ Ações marcadas como *Aproximada* têm descrição parecida, "
                                        "mas não idêntica, à da parada. Confira antes de usar."
                                    )

                                for _, acao in acoes_falha.iterrows():
                                    icone = ICONE_STATUS.get(acao["STATUS"], "⚫")
                                    titulo = " ".join(str(acao["AÇÃO"]).split())
                                    if len(titulo) > 110:
                                        titulo = titulo[:107] + "..."
                                    with st.expander(f"{icone} {acao['STATUS']} — {titulo}"):
                                        st.markdown(f"**Ação:** {acao['AÇÃO']}")
                                        d1, d2, d3, d4 = st.columns(4)
                                        d1.write(f"**Executante**\n\n{acao['EXECUTANTE_N']}")
                                        d2.write(
                                            "**Abertura**\n\n"
                                            + (acao["DATA_ABERTURA"].strftime("%d/%m/%Y") if pd.notna(acao["DATA_ABERTURA"]) else "—")
                                        )
                                        d3.write(
                                            "**Prazo**\n\n"
                                            + (acao["DATA_PRAZO"].strftime("%d/%m/%Y") if pd.notna(acao["DATA_PRAZO"]) else "—")
                                        )
                                        d4.write(
                                            "**Fechamento**\n\n"
                                            + (acao["DATA_FECHAMENTO"].strftime("%d/%m/%Y") if pd.notna(acao["DATA_FECHAMENTO"]) else "—")
                                        )
                                        if pd.notna(acao["DIAS_EM_ATRASO"]):
                                            st.warning(f"Em atraso há {int(acao['DIAS_EM_ATRASO'])} dias.")
                                        andamento = str(acao.get("ANDAMENTO", "")).strip()
                                        if andamento and andamento.lower() != "nan":
                                            st.markdown(f"**Andamento:** {andamento}")
                                        st.caption(
                                            f"ID da ação: {acao['ID']:.0f}" if pd.notna(acao["ID"]) else "ID da ação: —"
                                        )
                                        if acao["CORRESPONDENCIA"] == "Aproximada":
                                            st.caption(f"Vínculo aproximado ({acao['SIMILARIDADE']:.0%} de similaridade).")

                            with aba_paradas:
                                ocorrencias = (
                                    paradas[paradas["CHAVE"] == chave]
                                    .sort_values("INICIO", ascending=False)
                                    [["INICIO", "FIM", "DURACAO_H", "Área / Setor", "Tipo de Parada",
                                      "Equipamento", COL_DESC_PARADA]]
                                    .rename(columns={
                                        "INICIO": "Início",
                                        "FIM": "Fim",
                                        "DURACAO_H": "Duração (h)",
                                        COL_DESC_PARADA: "Descrição da Ocorrência",
                                    })
                                )
                                st.dataframe(
                                    ocorrencias,
                                    hide_index=True,
                                    height=300,
                                    column_config={
                                        "Início": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                                        "Fim": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                                        "Duração (h)": st.column_config.NumberColumn(format="%.2f"),
                                    },
                                )

            # --- Ações sem parada vinculada (transparência) ------------------------
            sem_vinculo = acoes_pp[~acoes_pp.index.isin(vinculos["IDX_ACAO"])]
            if not sem_vinculo.empty:
                with st.expander(f"Ações de Pequenas Paradas sem parada vinculada ({len(sem_vinculo)})"):
                    st.caption(
                        "Sem descrição de parada preenchida ou com texto que não corresponde a nenhuma "
                        "'Descrição da Ocorrência'. Ajustar o texto na planilha de Ações faz o vínculo aparecer."
                    )
                    st.dataframe(
                        sem_vinculo[["ID", "OCORRÊNCIA", COL_DESC_ACAO, "AÇÃO", "EXECUTANTE_N", "STATUS"]]
                        .rename(columns={"EXECUTANTE_N": "EXECUTANTE"}),
                        hide_index=True,
                        height=300,
                    )


# __________________ Dados Detalhados ______________

l11c1 = tab_geral.container()

with l11c1:
    with st.expander("Mais Detalhes"):

        # Resumo por executante
        st.subheader("Desempenho por Executante")

        resumo_exec = (
            acoes_filtradas
            .groupby("EXECUTANTE_N")
            .agg(
                Total=("STATUS", "size"),
                Concluidas=("STATUS", lambda s: (s == STATUS_CONCLUIDO).sum()),
                Em_Aberto=("STATUS", lambda s: s.isin(STATUS_ABERTOS).sum()),
                Atrasadas=("STATUS", lambda s: (s == "ATRASADO").sum()),
                Canceladas=("STATUS", lambda s: (s == STATUS_CANCELADO).sum()),
                Concluidas_no_Prazo=("CONCLUIDA_NO_PRAZO", "sum"),
                Tempo_Medio_Dias=("DIAS_CICLO", "mean"),
            )
            .reset_index()
            .rename(columns={"EXECUTANTE_N": "Executante"})
        )
        resumo_exec["% no Prazo"] = (
            resumo_exec["Concluidas_no_Prazo"] / resumo_exec["Concluidas"].where(resumo_exec["Concluidas"] > 0) * 100
        ).astype(float).round(1)
        resumo_exec["Tempo_Medio_Dias"] = resumo_exec["Tempo_Medio_Dias"].round(1)
        resumo_exec = resumo_exec.sort_values("Total", ascending=False)

        st.dataframe(resumo_exec, height=300, hide_index=True)

        # Resumo por origem
        st.subheader("Desempenho por Origem")

        resumo_origem = (
            acoes_filtradas
            .groupby("ORIGEM_N")
            .agg(
                Total=("STATUS", "size"),
                Concluidas=("STATUS", lambda s: (s == STATUS_CONCLUIDO).sum()),
                Em_Aberto=("STATUS", lambda s: s.isin(STATUS_ABERTOS).sum()),
                Atrasadas=("STATUS", lambda s: (s == "ATRASADO").sum()),
                Canceladas=("STATUS", lambda s: (s == STATUS_CANCELADO).sum()),
                Concluidas_no_Prazo=("CONCLUIDA_NO_PRAZO", "sum"),
                Tempo_Medio_Dias=("DIAS_CICLO", "mean"),
            )
            .reset_index()
            .rename(columns={"ORIGEM_N": "Origem"})
        )
        resumo_origem["% no Prazo"] = (
            resumo_origem["Concluidas_no_Prazo"] / resumo_origem["Concluidas"].where(resumo_origem["Concluidas"] > 0) * 100
        ).astype(float).round(1)
        resumo_origem["Tempo_Medio_Dias"] = resumo_origem["Tempo_Medio_Dias"].round(1)
        resumo_origem = resumo_origem.sort_values("Total", ascending=False)

        st.dataframe(resumo_origem, height=300, hide_index=True)

        # Dados completos
        st.subheader("Detalhes das Ações Filtradas")

        colunas_detalhe = [
            "ID", "ORIGEM_N", "OCORRÊNCIA", "INDICADOR NÍVEL 1", "INDICADOR NÍVEL 2",
            "DESCRIÇÃO DE PARADA / OCORRÊNCIA", "AÇÃO", "EXECUTANTE_N", "FLUXO_N",
            "DATA_ABERTURA", "DATA_PRAZO", "DATA_FECHAMENTO", "STATUS",
            "DIAS_CICLO", "DESVIO_PRAZO_DIAS", "DIAS_EM_ATRASO", "ANDAMENTO",
        ]
        detalhes = acoes_filtradas[colunas_detalhe].rename(
            columns={
                "ORIGEM_N": "ORIGEM",
                "EXECUTANTE_N": "EXECUTANTE",
                "FLUXO_N": "FLUXO",
                "DATA_ABERTURA": "ABERTURA",
                "DATA_PRAZO": "PRAZO",
                "DATA_FECHAMENTO": "FECHAMENTO",
            }
        )

        st.dataframe(
            detalhes,
            height=400,
            column_config={
                "ABERTURA": st.column_config.DateColumn(format="DD/MM/YYYY"),
                "PRAZO": st.column_config.DateColumn(format="DD/MM/YYYY"),
                "FECHAMENTO": st.column_config.DateColumn(format="DD/MM/YYYY"),
            },
        )

        st.download_button(
            "Baixar dados filtrados (CSV)",
            data=detalhes.to_csv(index=False, sep=";", date_format="%d/%m/%Y").encode("utf-8-sig"),
            file_name="acoes_filtradas.csv",
            mime="text/csv",
        )
