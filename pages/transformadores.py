import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import os
import json
import gspread


# _________________________ Checa se login foi feito ______________________________

if not st.session_state.get("authenticated", False):
    st.warning("Você precisa fazer login para acessar esta página.")
    st.switch_page("index.py")  # Redireciona para a tela de login
    st.stop()


# _________________________ Importação dos Dados ______________________________

COLUNAS_NUMERICAS = [
    "ano_fabricacao", "idade_anos_2025", "potencia_kva", "impedancia_pct",
    "temp_ambiente_c",
    "ir_at_t_1min_mohm", "ir_at_bt_1min_mohm", "ir_bt_t_1min_mohm",
    "ip_at_t", "ip_at_bt", "ip_bt_t", "ip_min", "ir_1min_min_mohm",
    "res_ohm_primario_media_ohm", "res_ohm_secundario_media_mohm",
    "ttr_teorica", "ttr_desvio_h1h2_pct", "ttr_desvio_h2h3_pct",
    "ttr_desvio_h3h1_pct", "ttr_desvio_max_abs_pct",
]


@st.cache_resource
def get_gspread_client():
    GOOGLE_REDE_CREDS = os.getenv("GOOGLE_REDE_CREDS")
    if isinstance(GOOGLE_REDE_CREDS, str):
        info_autenticacao = json.loads(GOOGLE_REDE_CREDS)
    else:
        info_autenticacao = GOOGLE_REDE_CREDS
    return gspread.service_account_from_dict(info_autenticacao)


def _para_numero(valor):
    """Converte valores da planilha (número ou texto com vírgula) em float."""
    if isinstance(valor, str):
        valor = valor.strip().replace(",", ".")
        if valor == "":
            return np.nan
        try:
            return float(valor)
        except ValueError:
            return np.nan
    return valor


def _para_data(valor):
    """Aceita data como texto dd/mm/aaaa ou como número serial do Sheets."""
    if isinstance(valor, (int, float)) and not pd.isna(valor):
        return pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(valor))
    return pd.to_datetime(str(valor), format="%d/%m/%Y", errors="coerce")


@st.cache_data(ttl=300)
def carregar_dados():
    gc = get_gspread_client()
    planilha = gc.open("Transformadores")
    aba = planilha.worksheet("Transformadores")

    # UNFORMATTED_VALUE evita que "112,5" ou "4.251" cheguem como texto
    # por causa da configuração regional da planilha.
    df = pd.DataFrame(aba.get_all_records(value_render_option="UNFORMATTED_VALUE"))
    df = df.replace("", np.nan)

    for col in COLUNAS_NUMERICAS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col].map(_para_numero), errors="coerce")

    df["DATA_ENSAIO"] = df["data_ensaio"].map(_para_data)
    df = df.dropna(subset=["DATA_ENSAIO"])
    return df


transformadores = carregar_dados()


# _________________________ Tratamentos e Constantes _____________________________

# Identificação amigável: usa a TAG quando existir, senão o protocolo
transformadores["ROTULO"] = transformadores["tag"].fillna(transformadores["id_protocolo"])
transformadores["ROTULO"] = transformadores["ROTULO"].astype(str)

for col in ["tensao_nominal", "numero_serie", "marca", "local", "setor"]:
    transformadores[col] = transformadores[col].fillna("-").astype(str)

# Status do laudo
STATUS_NORMAIS = ["Normal", "Em operação"]
STATUS_CRITICOS = ["Restrição de operação", "Sem condições de operação"]

ORDEM_STATUS = [
    "Normal",
    "Em operação",
    "Normal com observações",
    "Operação com observações",
    "Restrição de operação",
    "Sem condições de operação",
]

CORES_STATUS = {
    "Normal": "#2e7d32",
    "Em operação": "#66bb6a",
    "Normal com observações": "#f9a825",
    "Operação com observações": "#fb8c00",
    "Restrição de operação": "#e64a19",
    "Sem condições de operação": "#b71c1c",
}

# Índice de Polarização (IP = IR 10 min / IR 1 min)
IP_CRITICO = 1.0      # abaixo disso: isolação perigosa
IP_QUESTIONAVEL = 2.0 # entre 1,0 e 2,0: questionável / acima de 2,0: bom
IP_ALERTA = 1.5       # nível interno de alerta para o indicador do topo (ajustável)

# Tolerância da relação de transformação (TTR)
TTR_TOLERANCIA = 0.5  # %

# Faixas de idade
FAIXAS_IDADE = [-1, 5, 10, 20, 30, 200]
ROTULOS_IDADE = ["0–5 anos", "6–10 anos", "11–20 anos", "21–30 anos", "> 30 anos"]

transformadores["FAIXA_IDADE"] = pd.cut(
    transformadores["idade_anos_2025"],
    bins=FAIXAS_IDADE,
    labels=ROTULOS_IDADE,
)


# _________________________ Aplicação de Filtros _____________________________

data_min = transformadores["DATA_ENSAIO"].min().date()
data_max = transformadores["DATA_ENSAIO"].max().date()

with st.expander("Abrir Filtros"):
    setor_selecionado = st.multiselect(
        "Selecione o Setor",
        sorted(transformadores["setor"].dropna().unique().tolist()),
    )
    TAG_selecionada = st.multiselect(
        "Selecione a TAG / Protocolo",
        sorted(transformadores["ROTULO"].unique().tolist()),
    )
    marca_selecionada = st.multiselect(
        "Selecione a Marca",
        sorted(transformadores["marca"].dropna().unique().tolist()),
    )
    isolacao_selecionada = st.multiselect(
        "Selecione a Isolação",
        sorted(transformadores["isolacao"].dropna().unique().tolist()),
    )
    status_selecionado = st.multiselect(
        "Selecione o Status do Laudo",
        [s for s in ORDEM_STATUS if s in transformadores["status_laudo"].unique()],
    )
    faixa_idade_selecionada = st.multiselect(
        "Selecione a Faixa de Idade", ROTULOS_IDADE
    )
    periodo = st.date_input(
        "Período do Ensaio",
        value=(data_min, data_max),
        min_value=data_min,
        max_value=data_max,
    )

if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
    data_inicial, data_final = periodo
else:
    data_inicial, data_final = data_min, data_max

data_inicial = pd.Timestamp(data_inicial)
data_final = pd.Timestamp(data_final)

# Aplicar os filtros ao DataFrame
trafos = transformadores.copy()

if setor_selecionado:
    trafos = trafos[trafos["setor"].isin(setor_selecionado)]
if TAG_selecionada:
    trafos = trafos[trafos["ROTULO"].isin(TAG_selecionada)]
if marca_selecionada:
    trafos = trafos[trafos["marca"].isin(marca_selecionada)]
if isolacao_selecionada:
    trafos = trafos[trafos["isolacao"].isin(isolacao_selecionada)]
if status_selecionado:
    trafos = trafos[trafos["status_laudo"].isin(status_selecionado)]
if faixa_idade_selecionada:
    trafos = trafos[trafos["FAIXA_IDADE"].isin(faixa_idade_selecionada)]

trafos = trafos[
    (trafos["DATA_ENSAIO"] >= data_inicial) &
    (trafos["DATA_ENSAIO"] <= data_final)
]

st.title("Transformadores")

if trafos.empty:
    st.info("Nenhum transformador encontrado para os filtros selecionados.")
    st.stop()


# _______________ Geração de Informações ________________________

total_trafos = trafos.shape[0]

# Potência instalada (kVA -> MVA)
potencia_total_mva = trafos["potencia_kva"].sum() / 1000

# Idade média
idade_media = trafos["idade_anos_2025"].mean()

# Condição operacional
qtd_normais = trafos["status_laudo"].isin(STATUS_NORMAIS).sum()
percentual_normais = qtd_normais / total_trafos * 100

qtd_criticos = trafos["status_laudo"].isin(STATUS_CRITICOS).sum()

qtd_com_obs = (trafos["tem_observacao"] == "SIM").sum()

# Isolação (IP)
qtd_ip_baixo = (trafos["ip_min"] < IP_ALERTA).sum()

# TTR fora da tolerância
qtd_ttr_fora = (trafos["ttr_status_calc"] != "OK").sum()

# Análise físico-química pendente
qtd_oleo_pendente = (trafos["analise_fisico_quimica"] == "A analisar").sum()

# Alertas por transformador
def montar_alertas(linha):
    alertas = []
    if linha["status_laudo"] in STATUS_CRITICOS:
        alertas.append(linha["status_laudo"])
    if pd.notna(linha["ip_min"]) and linha["ip_min"] < IP_ALERTA:
        alertas.append(f"IP baixo ({linha['ip_min']:.2f})")
    if linha["ttr_status_calc"] != "OK":
        alertas.append(f"TTR fora ({linha['ttr_desvio_max_abs_pct']:.2f}%)")
    if linha["media_ohmica_inconsistente"] == "SIM":
        alertas.append("Média ôhmica inconsistente")
    return " | ".join(alertas)


trafos["ALERTAS"] = trafos.apply(montar_alertas, axis=1)
trafos["QTD_ALERTAS"] = trafos["ALERTAS"].apply(lambda x: len(x.split(" | ")) if x else 0)


# _________________ Criação da Página ___________________________

# Linha 1
l1c1, l1c2, l1c3 = st.columns(3)

# Linha 2
l2c1, l2c2, l2c3 = st.columns(3)

# Linha 3
l3c1, l3c2, l3c3 = st.columns(3)

# Linhas seguintes (gráficos e tabelas)
l4c1 = st.columns(1)[0]
l5c1 = st.columns(1)[0]
l6c1 = st.columns(1)[0]
l7c1 = st.columns(1)[0]
l8c1 = st.columns(1)[0]
l9c1 = st.columns(1)[0]
l10c1 = st.columns(1)[0]
l11c1 = st.columns(1)[0]


# __________________ Visualização das Informações ______________

# Início Linha 1
with l1c1:
    st.metric("Total de Transformadores", total_trafos)

with l1c2:
    st.metric("Potência Instalada", f"{potencia_total_mva:,.1f} MVA".replace(",", "X").replace(".", ",").replace("X", "."))

    with st.popover("Como é calculada?"):
        st.write("""
        Soma da potência nominal (kVA) de todos os transformadores filtrados,
        apresentada em MVA.
        """)

with l1c3:
    st.metric(
        "Idade Média",
        f"{idade_media:.1f} anos" if pd.notna(idade_media) else "-"
    )

    with st.popover("Como é calculada?"):
        st.write("""
        Média da idade dos transformadores (ano do ensaio − ano de fabricação).

        Transformadores sem ano de fabricação informado não entram no cálculo.
        """)

# Início Linha 2
with l2c1:
    st.metric("Em Condição Normal", f"{percentual_normais:.1f}%")

    with st.popover("Como é calculado?"):
        st.write("""
        Percentual de transformadores com status do laudo
        **Normal** ou **Em operação** (sem observações).
        """)

with l2c2:
    st.metric(
        "Restrição / Fora de Operação",
        qtd_criticos,
        delta=f"{qtd_criticos}" if qtd_criticos > 0 else None,
        delta_color="inverse"
    )

    with st.popover("Como é calculado?"):
        st.write("""
        Quantidade de transformadores com status do laudo
        **Restrição de operação** ou **Sem condições de operação**.
        """)

with l2c3:
    st.metric("Com Observações", qtd_com_obs)

    with st.popover("Como é calculado?"):
        st.write("""
        Quantidade de transformadores com observações registradas no laudo
        (vazamentos, para-raios danificados, impossibilidade de coleta de óleo etc.).
        """)

# Início Linha 3
with l3c1:
    st.metric(f"IP Mínimo < {IP_ALERTA:.1f}".replace(".", ","), qtd_ip_baixo)

    with st.popover("Como é calculado?"):
        st.write(f"""
        IP (Índice de Polarização) = IR 10 min / IR 1 min.

        Para cada transformador considera-se o **menor IP** entre as três
        medições (AT-T, AT-BT e BT-T).

        Referência geral: IP < 1,0 perigoso; 1,0 a 2,0 questionável; > 2,0 bom.

        O indicador conta os transformadores com IP mínimo abaixo de
        {IP_ALERTA:.1f} (nível de alerta interno).
        """)

with l3c2:
    st.metric(f"TTR Fora de Tolerância (> {TTR_TOLERANCIA:.1f}%)".replace(".", ","), qtd_ttr_fora)

    with st.popover("Como é calculado?"):
        st.write(f"""
        TTR = relação de transformação medida.

        Conta os transformadores cujo maior desvio absoluto entre as fases
        (H1H2, H2H3 e H3H1) em relação à relação teórica é maior que
        {TTR_TOLERANCIA}%.
        """)

with l3c3:
    st.metric("Análises de Óleo Pendentes", qtd_oleo_pendente)

    with st.popover("Como é calculado?"):
        st.write("""
        Transformadores com análise físico-química marcada como
        **A analisar** (óleo coletado ou a coletar, ainda sem resultado).
        """)


# __________________ Gráficos ______________

with l4c1:
    status_count = (
        trafos["status_laudo"]
        .value_counts()
        .reindex(ORDEM_STATUS)
        .dropna()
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
        title="Transformadores por Status do Laudo"
    )
    fig.update_traces(textposition="outside")
    fig.update_layout(showlegend=False)
    st.plotly_chart(fig, use_container_width=True)

with l5c1:
    setor_count = (
        trafos["setor"]
        .value_counts()
        .reset_index()
    )
    setor_count.columns = ["Setor", "Quantidade"]

    fig = px.bar(
        setor_count,
        x="Setor",
        y="Quantidade",
        text="Quantidade",
        title="Transformadores por Setor"
    )
    fig.update_traces(textposition="outside")
    st.plotly_chart(fig, use_container_width=True)

with l6c1:
    potencia_setor = (
        trafos.groupby("setor", as_index=False)["potencia_kva"]
        .sum()
        .sort_values("potencia_kva", ascending=False)
    )
    potencia_setor["Potência (MVA)"] = potencia_setor["potencia_kva"] / 1000

    fig = px.bar(
        potencia_setor,
        x="setor",
        y="Potência (MVA)",
        text=potencia_setor["Potência (MVA)"].round(2),
        title="Potência Instalada por Setor (MVA)"
    )
    fig.update_traces(textposition="outside")
    fig.update_layout(xaxis_title="Setor")
    st.plotly_chart(fig, use_container_width=True)

with l7c1:
    idade_count = (
        trafos["FAIXA_IDADE"]
        .value_counts()
        .reindex(ROTULOS_IDADE)
        .fillna(0)
        .reset_index()
    )
    idade_count.columns = ["Faixa de Idade", "Quantidade"]

    fig = px.bar(
        idade_count,
        x="Faixa de Idade",
        y="Quantidade",
        text="Quantidade",
        title="Transformadores por Faixa de Idade"
    )
    fig.update_traces(textposition="outside")
    st.plotly_chart(fig, use_container_width=True)

with l8c1:
    isolacao_count = (
        trafos["isolacao"]
        .value_counts()
        .reset_index()
    )
    isolacao_count.columns = ["Isolação", "Quantidade"]

    fig = px.bar(
        isolacao_count,
        x="Isolação",
        y="Quantidade",
        text="Quantidade",
        title="Transformadores por Tipo de Isolação"
    )
    fig.update_traces(textposition="outside")
    st.plotly_chart(fig, use_container_width=True)

with l9c1:
    df_ip = trafos.dropna(subset=["ip_min"]).sort_values("ip_min")

    fig = px.bar(
        df_ip,
        x="ROTULO",
        y="ip_min",
        color="status_laudo",
        color_discrete_map=CORES_STATUS,
        category_orders={"status_laudo": ORDEM_STATUS},
        hover_data=["setor", "local", "marca"],
        title="Índice de Polarização Mínimo por Transformador"
    )
    fig.add_hline(
        y=IP_CRITICO,
        line_dash="dash",
        line_color="red",
        annotation_text="Perigoso (1,0)"
    )
    fig.add_hline(
        y=IP_QUESTIONAVEL,
        line_dash="dash",
        line_color="green",
        annotation_text="Bom (2,0)"
    )
    fig.update_layout(
        xaxis_title="Transformador",
        yaxis_title="IP mínimo",
        legend_title="Status do laudo"
    )
    st.plotly_chart(fig, use_container_width=True)

with l10c1:
    df_ttr = trafos.dropna(subset=["ttr_desvio_max_abs_pct"]).sort_values(
        "ttr_desvio_max_abs_pct", ascending=False
    )

    fig = px.bar(
        df_ttr,
        x="ROTULO",
        y="ttr_desvio_max_abs_pct",
        color="ttr_status_calc",
        color_discrete_map={"OK": "#2e7d32", "FORA (>0,5%)": "#e64a19"},
        hover_data=["setor", "local", "marca"],
        title="Desvio Máximo da Relação de Transformação (TTR)"
    )
    fig.add_hline(
        y=TTR_TOLERANCIA,
        line_dash="dash",
        line_color="red",
        annotation_text="Tolerância (0,5%)"
    )
    fig.update_layout(
        xaxis_title="Transformador",
        yaxis_title="Desvio máximo (%)",
        legend_title="Status TTR"
    )
    st.plotly_chart(fig, use_container_width=True)

with l11c1:
    st.subheader("Transformadores com Alertas")

    df_alertas = trafos[trafos["QTD_ALERTAS"] > 0].sort_values(
        ["QTD_ALERTAS", "ip_min"], ascending=[False, True]
    )

    if df_alertas.empty:
        st.success("Nenhum transformador com alerta para os filtros selecionados.")
    else:
        st.caption(
            "Alertas: status com restrição/fora de operação, IP mínimo abaixo "
            f"de {IP_ALERTA:.1f}, TTR fora da tolerância e média ôhmica inconsistente."
        )
        st.dataframe(
            df_alertas[[
                "ROTULO", "setor", "local", "potencia_kva", "idade_anos_2025",
                "status_laudo", "ALERTAS", "observacoes"
            ]].rename(columns={
                "ROTULO": "TAG / Protocolo",
                "setor": "Setor",
                "local": "Local",
                "potencia_kva": "Potência (kVA)",
                "idade_anos_2025": "Idade (anos)",
                "status_laudo": "Status",
                "ALERTAS": "Alertas",
                "observacoes": "Observações",
            }),
            height=400,
            use_container_width=True,
            hide_index=True,
        )

    with st.expander("Mais Detalhes"):
        st.subheader("Detalhes dos Transformadores Filtrados")
        st.dataframe(trafos, height=400)
