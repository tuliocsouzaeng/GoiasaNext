import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import os
import json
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

# Meta de ações concluídas dentro do prazo (%)
meta_no_prazo = 80

# Quantidade padrão de executantes exibidos no gráfico (ajustável pelo slider)
TOP_EXECUTANTES_PADRAO = 15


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

    # Campos calculados
    hoje = pd.Timestamp.today().normalize()
    concluida = df["STATUS"] == STATUS_CONCLUIDO

    df["DIAS_CICLO"] = (df["DATA_FECHAMENTO"] - df["DATA_ABERTURA"]).dt.days
    df["DESVIO_PRAZO_DIAS"] = (df["DATA_FECHAMENTO"] - df["DATA_PRAZO"]).dt.days
    df["CONCLUIDA_NO_PRAZO"] = concluida & (df["DESVIO_PRAZO_DIAS"] <= 0)
    df["DIAS_EM_ATRASO"] = (hoje - df["DATA_PRAZO"]).dt.days.where(df["STATUS"] == "ATRASADO")
    df["DIAS_PARA_VENCER"] = (df["DATA_PRAZO"] - hoje).dt.days.where(df["STATUS"] == "NO PRAZO")

    return df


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

# Linhas de gráficos
l4c1 = st.columns(1)[0]
l5c1 = st.columns(1)[0]
l6c1 = st.columns(1)[0]
l7c1 = st.columns(1)[0]
l8c1 = st.columns(1)[0]
l9c1 = st.columns(1)[0]
l10c1 = st.columns(1)[0]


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


# __________________ Dados Detalhados ______________

l11c1 = st.columns(1)[0]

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
            "DESCRIÇÃO DE PARADA / OCORRÊNCIA", "AÇÃO", "EXECUTANTE_N",
            "DATA_ABERTURA", "DATA_PRAZO", "DATA_FECHAMENTO", "STATUS",
            "DIAS_CICLO", "DESVIO_PRAZO_DIAS", "DIAS_EM_ATRASO", "ANDAMENTO",
        ]
        detalhes = acoes_filtradas[colunas_detalhe].rename(
            columns={
                "ORIGEM_N": "ORIGEM",
                "EXECUTANTE_N": "EXECUTANTE",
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
