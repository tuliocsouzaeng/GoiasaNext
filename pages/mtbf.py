import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
import os
import json
import gspread


# _________________________ Checa se login foi feito ______________________________

if not st.session_state.get("authenticated", False):
    st.warning("Você precisa fazer login para acessar esta página.")
    st.switch_page("index.py")  # Redireciona para a tela de login


# _________________________ Importação dos Dados ______________________________
# Planilhas no Drive (mesmo padrão do OEE):
#   - "Paradas_25_26"   -> aba "Paradas_25_26"   (falhas / paradas)
#   - "Desempenho"      -> aba "Desempenho"      (coluna "10884 - Aproveit. tempo Moagem (%)")
# Para atualizar, basta acrescentar linhas nas planilhas. Cabeçalhos iguais aos arquivos.

PLANILHA_PARADAS = "Paradas_25_26"
ABA_PARADAS = "Paradas_25_26"
PLANILHA_DISP = "Desempenho"
ABA_DISP = "Desempenho"
COD_APROVEIT_MOAGEM = "10884"  # código da coluna "Aproveit. tempo Moagem (%)" (o cabeçalho tem quebra de linha)

TIPO_PROGRAMADA = "PARADA PROGRAMADA"
TIPOS_EXTERNOS = ["CLIMA", "INCENDIO ACIDENTAL"]  # causas fora do controle da manutenção
LOCAIS_EXTERNOS = ["FRENTE DE COLHEITA"]  # equipamentos fora do escopo da indústria
AREAS_EXTERNAS = ["AGRÍCOLA"]  # áreas fora do escopo da indústria (macro-área, antes da barra)

COR = {"MTBF": "#636EFA", "MTTR": "#EF553B", "Falhas": "#AB63FA", "Disponibilidade": "#00CC96"}


# _________________________ Funções auxiliares ______________________________

def fmt(valor, casas=1, sufixo=""):
    """Formata no padrão brasileiro: 8.417,1 h"""
    if valor is None or pd.isna(valor):
        return "-"
    txt = f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{txt}{sufixo}"


def pct(valor, casas=1):
    return fmt(None if valor is None or pd.isna(valor) else valor * 100, casas, "%")


def mostrar(fig, altura=380):
    """Gráficos com separadores brasileiros e visual enxuto (títulos ficam fora da figura)."""
    fig.update_layout(separators=",.", height=altura, margin=dict(t=20, b=10, l=10, r=10), title=None,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0))
    try:
        st.plotly_chart(fig, width="stretch")
    except TypeError:                      # versões antigas do Streamlit
        st.plotly_chart(fig, use_container_width=True)


def _parse_datetime(serie):
    """Aceita AAAA-MM-DD[ HH:MM[:SS]] (com espaço ou 'T') e DD/MM/AAAA[ HH:MM[:SS]]
    sem trocar dia e mês."""
    s = serie.astype(str).str.strip().str.replace("T", " ", regex=False)
    formatos = [
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
    ]
    out = pd.to_datetime(s, format=formatos[0], errors="coerce")
    for f in formatos[1:]:
        out = out.fillna(pd.to_datetime(s, format=f, errors="coerce"))
    return out


def _para_float(serie):
    """Aceita 0,42 / 0.42 / 1.234,5 e números já numéricos."""
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    s = serie.astype(str).str.strip()
    tem_virgula = s.str.contains(",", regex=False)
    s = s.where(~tem_virgula, s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    return pd.to_numeric(s, errors="coerce")


@st.cache_resource
def get_gspread_client():
    GOOGLE_REDE_CREDS = os.getenv("GOOGLE_REDE_CREDS")
    if isinstance(GOOGLE_REDE_CREDS, str):
        info_autenticacao = json.loads(GOOGLE_REDE_CREDS)
    else:
        info_autenticacao = GOOGLE_REDE_CREDS
    return gspread.service_account_from_dict(info_autenticacao)


@st.cache_data(ttl=300)
def carregar_paradas():
    gc = get_gspread_client()
    aba = gc.open(PLANILHA_PARADAS).worksheet(ABA_PARADAS)
    df = pd.DataFrame(aba.get_all_records())

    df["INICIO"] = _parse_datetime(df["Início (Data/Hora)"])
    df["FIM"] = _parse_datetime(df["Fim (Data/Hora)"])
    df = df.dropna(subset=["INICIO", "FIM"])

    for col in ["Localização", "Área / Setor", "Tipo de Parada"]:
        df[col] = df[col].astype(str).str.strip()
    df["Tipo de Parada"] = df["Tipo de Parada"].str.upper()

    # Usa a coluna "Duração (Horas)" da planilha (aceita 0,42 / 0.42 / 1.234,5).
    # Se estiver vazia/inválida, usa Fim − Início como reserva.
    dur_calc = (df["FIM"] - df["INICIO"]).dt.total_seconds() / 3600
    if "Duração (Horas)" in df.columns:
        df["DURACAO_H"] = _para_float(df["Duração (Horas)"]).fillna(dur_calc)
    else:
        df["DURACAO_H"] = dur_calc
    df = df[df["DURACAO_H"] > 0]

    # Mantém a coluna original igual à duração efetivamente usada nos indicadores,
    # para que a tabela e os indicadores sempre batam.
    df["Duração (Horas)"] = df["DURACAO_H"]

    df["DATA_CONVERTIDA"] = df["INICIO"].dt.normalize()
    df["ANO"] = df["INICIO"].dt.year
    return df.sort_values("INICIO").reset_index(drop=True)


@st.cache_data(ttl=300)
def carregar_disponibilidade():
    """Dias efetivos de moagem por dia, a partir de "Aproveit. tempo Moagem (%)" ÷ 100."""
    gc = get_gspread_client()
    aba = gc.open(PLANILHA_DISP).worksheet(ABA_DISP)
    raw = pd.DataFrame(aba.get_all_records())

    # Localiza as colunas pelo nome normalizado (o cabeçalho tem "\n" e o prefixo pode variar)
    col_data = next(c for c in raw.columns if str(c).strip().lower() == "data")
    col_aprov = next(c for c in raw.columns if COD_APROVEIT_MOAGEM in str(c))

    df = pd.DataFrame({
        "Data": _parse_datetime(raw[col_data]).dt.normalize(),
        # Percentual (0-100) -> fração do dia (0-1), equivalente ao antigo DIAS_MOAGEM
        "DIAS_MOAGEM": _para_float(raw[col_aprov]) / 100,
    })
    df = df.dropna(subset=["Data", "DIAS_MOAGEM"])
    # Mantém 1 registro por dia
    df = df.drop_duplicates(subset="Data", keep="last").sort_values("Data")
    df["HORAS_OPERADAS"] = df["DIAS_MOAGEM"] * 24
    return df.reset_index(drop=True)


def classificar_safra(data):
    # Safra = ano civil. Ex.: qualquer data de 2025 = Safra 25
    return f"Safra {str(data.year)[-2:]}"


def _chaves_tempo(frame, coluna_data):
    """Chaves de agrupamento do eixo X (iguais nas bases de disponibilidade e de paradas)."""
    frame["SAFRA"] = frame[coluna_data].apply(classificar_safra)
    frame["MES"] = frame[coluna_data].dt.to_period("M").dt.to_timestamp()
    frame["SEMANA"] = frame[coluna_data].dt.to_period("W-SUN").dt.start_time
    frame["Data"] = frame[coluna_data]
    return frame


paradas = _chaves_tempo(carregar_paradas(), "DATA_CONVERTIDA")
disp = _chaves_tempo(carregar_disponibilidade(), "Data")

# "Área / Setor" -> macro-área (antes da barra) para um gráfico mais limpo
paradas["AREA"] = paradas["Área / Setor"].str.split("/").str[0].str.strip()
paradas.loc[paradas["AREA"].str.upper().str.startswith("UTIL"), "AREA"] = "UTILIDADES"
paradas.loc[paradas["AREA"].str.upper().str.startswith("PRODU"), "AREA"] = "PRODUÇÃO"


# _________________________ Estilo e cabeçalho _____________________________

st.markdown("""
<style>
[data-testid="stMetricValue"] { font-size: 2.2rem; font-weight: 700; }
[data-testid="stMetricLabel"] p { font-size: 0.95rem; opacity: 0.8; }
.contexto { opacity: 0.65; font-size: 0.9rem; margin-bottom: 0.6rem; }
</style>
""", unsafe_allow_html=True)

st.title("MTBF - Mean Time Between Failures")
contexto_ph = st.empty()


# _________________________ Aplicação de Filtros _____________________________

data_min = min(disp["Data"].min(), paradas["DATA_CONVERTIDA"].min()).date()
data_max = max(disp["Data"].max(), paradas["DATA_CONVERTIDA"].max()).date()

with st.expander("Filtros"):
    safra_selecionada = st.multiselect(
        "Safra",
        sorted(set(disp["SAFRA"]) | set(paradas["SAFRA"])),
    )
    area_selecionada = st.multiselect(
        "Área / Setor",
        sorted(paradas["Área / Setor"].dropna().unique().tolist()),
    )
    tipo_selecionado = st.multiselect(
        "Tipo de Parada",
        sorted(paradas["Tipo de Parada"].dropna().unique().tolist()),
    )
    equipamento_selecionado = st.multiselect(
        "Equipamento (Localização)",
        sorted(paradas["Localização"].dropna().unique().tolist()),
    )
    incluir_programadas = st.checkbox("Incluir paradas programadas como falha", value=True)
    excluir_externas = st.checkbox(
        "Excluir paradas externas (clima, incêndio acidental, Frente de Colheita e área Agrícola)", value=True
    )
    periodo = st.date_input("Período", value=(data_min, data_max), min_value=data_min, max_value=data_max)

if len(periodo) == 2:
    data_inicial, data_final = periodo
else:
    data_inicial, data_final = data_min, data_max

data_inicial = pd.Timestamp(data_inicial)
data_final = pd.Timestamp(data_final)

# Tempo operado: depende apenas de período e safra (é a moagem da indústria inteira)
disp_f = disp[(disp["Data"] >= data_inicial) & (disp["Data"] <= data_final)]
if safra_selecionada:
    disp_f = disp_f[disp_f["SAFRA"].isin(safra_selecionada)]

# Falhas: período, safra e demais filtros
paradas_f = paradas[
    (paradas["DATA_CONVERTIDA"] >= data_inicial) & (paradas["DATA_CONVERTIDA"] <= data_final)
]
if safra_selecionada:
    paradas_f = paradas_f[paradas_f["SAFRA"].isin(safra_selecionada)]
if area_selecionada:
    paradas_f = paradas_f[paradas_f["Área / Setor"].isin(area_selecionada)]
if equipamento_selecionado:
    paradas_f = paradas_f[paradas_f["Localização"].isin(equipamento_selecionado)]

# Exclusão de externas: vale para falhas E para paradas programadas
if excluir_externas:
    paradas_f = paradas_f[
        ~paradas_f["Tipo de Parada"].isin(TIPOS_EXTERNOS)
        & ~paradas_f["Localização"].str.upper().isin(LOCAIS_EXTERNOS)
        & ~paradas_f["AREA"].str.upper().isin(AREAS_EXTERNAS)
    ]

# Paradas programadas: respeitam período, safra, área, equipamento e externas (não o filtro de tipo)
paradas_programadas = paradas_f[paradas_f["Tipo de Parada"] == TIPO_PROGRAMADA]

if tipo_selecionado:
    paradas_f = paradas_f[paradas_f["Tipo de Parada"].isin(tipo_selecionado)]

# "falhas" obedece a TODOS os filtros, inclusive "Incluir paradas programadas como falha"
falhas = paradas_f if incluir_programadas else paradas_f[paradas_f["Tipo de Parada"] != TIPO_PROGRAMADA]

if disp_f.empty:
    st.info("Sem dados de moagem para os filtros selecionados.")
    st.stop()


# _______________ Geração de Informações ________________________

horas_operadas = disp_f["HORAS_OPERADAS"].sum()
dias_moagem = disp_f["DIAS_MOAGEM"].sum()
dias_calendario = disp_f["Data"].nunique()
total_falhas = len(falhas)
horas_parada = falhas["DURACAO_H"].sum()
horas_programadas = paradas_programadas["DURACAO_H"].sum()

mtbf = horas_operadas / total_falhas if total_falhas > 0 else None
mttr = horas_parada / total_falhas if total_falhas > 0 else None
taxa_falhas = 1 / mtbf if mtbf else None  # lambda (falhas por hora)
disponibilidade_moagem = dias_moagem / dias_calendario * 100 if dias_calendario > 0 else 0
disponibilidade_inerente = (
    mtbf / (mtbf + mttr) * 100 if (mtbf is not None and (mtbf + mttr) > 0) else None
)


def evolucao_por(chave):
    """MTBF, MTTR e falhas agrupados por SAFRA, MES, SEMANA ou Data (eixo X dos gráficos)."""
    op = disp_f.groupby(chave)["HORAS_OPERADAS"].sum()
    t = op.to_frame("HORAS_OPERADAS")
    if falhas.empty:
        t["Falhas"], t["Horas_Parada"] = 0.0, 0.0
    else:
        fl = falhas.groupby(chave)["DURACAO_H"].agg(["size", "sum"]).rename(
            columns={"size": "Falhas", "sum": "Horas_Parada"}
        )
        t["Falhas"] = fl["Falhas"].reindex(t.index).fillna(0)
        t["Horas_Parada"] = fl["Horas_Parada"].reindex(t.index).fillna(0)
    t["MTBF"] = (t["HORAS_OPERADAS"] / t["Falhas"]).where(t["Falhas"] > 0)
    t["MTTR"] = (t["Horas_Parada"] / t["Falhas"]).where(t["Falhas"] > 0)
    t = t.reset_index().sort_values(chave)
    if chave in ("MES", "SEMANA", "Data"):
        t["Período"] = t[chave].dt.strftime("%m/%Y" if chave == "MES" else "%d/%m/%Y")
    else:
        t["Período"] = t[chave].astype(str)
    return t


def tabela_mtbf(df_falhas, coluna, nome):
    """MTBF por grupo = horas operadas da indústria / falhas do grupo."""
    t = (
        df_falhas.groupby(coluna)
        .agg(Falhas=("DURACAO_H", "size"), Horas_Parada=("DURACAO_H", "sum"))
        .reset_index()
        .rename(columns={coluna: nome})
    )
    t["MTBF (h)"] = horas_operadas / t["Falhas"]
    t["MTTR (h)"] = t["Horas_Parada"] / t["Falhas"]
    t["λ (falhas/h)"] = 1 / t["MTBF (h)"]
    return t.sort_values("Falhas", ascending=False)


def histograma_referencias(valores, rotulo_x, media):
    """Histograma com linhas de média, mediana e percentil 90 (os valores aparecem na legenda)."""
    v = np.asarray(valores, dtype=float)
    v = v[~np.isnan(v)]
    if len(v) < 5:
        st.info("Poucas ocorrências para montar o histograma.")
        return
    mediana, p90, corte = np.percentile(v, 50), np.percentile(v, 90), np.percentile(v, 99)
    dentro = v[v <= corte]
    contagem, bordas = np.histogram(dentro, bins=40, range=(0, corte))
    centros = (bordas[:-1] + bordas[1:]) / 2
    ymax = contagem.max() * 1.08
    fig = go.Figure(go.Bar(
        x=centros, y=contagem, width=(bordas[1] - bordas[0]) * 0.95, marker_color=COR["MTBF"],
        customdata=np.c_[bordas[:-1], bordas[1:]], showlegend=False,
        hovertemplate="%{customdata[0]:.1f} a %{customdata[1]:.1f} h<br>%{y} ocorrências<extra></extra>",
    ))
    for nome, valor, cor, tracado in [("Média", media, "#EF553B", "dash"), ("Mediana", mediana, "#00CC96", "dot"),
                                      ("P90", p90, "#FFA15A", "dashdot")]:
        fig.add_trace(go.Scatter(x=[valor, valor], y=[0, ymax], mode="lines", name=f"{nome}: {fmt(valor, 1)} h",
                                 line=dict(color=cor, dash=tracado, width=3)))
    fig.update_xaxes(range=[0, max(corte, media * 1.05)])
    fig.update_layout(xaxis_title=rotulo_x, yaxis_title="Ocorrências")
    mostrar(fig, 340)
    fora = len(v) - len(dentro)
    if fora > 0:
        st.caption(f"{fora} ocorrência(s) acima de {fmt(corte, 0)} h (percentil 99) ficam fora do gráfico, mas entram nas estatísticas.")


# _________________ Contexto (linha abaixo do título) ___________________

with contexto_ph:
    txt_safra = ", ".join(safra_selecionada) if safra_selecionada else "todas as safras"
    txt_prog = "com paradas programadas" if incluir_programadas else "sem paradas programadas"
    txt_ext = "sem paradas externas" if excluir_externas else "com paradas externas"
    st.markdown(
        f'<div class="contexto">{txt_safra} · '
        f'{data_inicial.strftime("%d/%m/%Y")} a {data_final.strftime("%d/%m/%Y")} · '
        f'{txt_prog} · {txt_ext}</div>',
        unsafe_allow_html=True,
    )


# _________________ Os 4 números que importam ___________________

h1, h2, h3, h4 = st.columns([1.35, 1, 1, 1])

with h1:
    with st.container(border=True):
        st.metric("MTBF", fmt(mtbf, 2, " h"))
        st.caption(f"λ = {fmt(taxa_falhas, 4)} falhas/h" if taxa_falhas is not None else "Sem falhas no período")
        with st.popover("ⓘ"):
            st.write("""
            MTBF = Horas Operadas ÷ Número de Falhas

            Horas Operadas = Σ (Aproveitamento do tempo de moagem ÷ 100 × 24) no período.
            Fonte: planilha Desempenho, coluna "Aproveit. tempo Moagem (%)" (indústria inteira).

            Número de Falhas = paradas registradas no período, de acordo com os filtros.
            Fonte: Paradas. Por padrão, as paradas programadas contam como falha
            (desmarque o filtro para excluí-las) e as paradas externas (clima, incêndio
            acidental, Frente de Colheita e área Agrícola) ficam de fora.

            Quando se filtra por área, tipo ou equipamento, o tempo operado continua sendo o da indústria inteira.

            Taxa de falhas: λ = 1 ÷ MTBF (falhas por hora operada).
            """)

with h2:
    with st.container(border=True):
        st.metric("MTTR", fmt(mttr, 2, " h"))
        st.caption(f"{fmt(total_falhas, 0)} falhas · {fmt(horas_parada, 1)} h paradas")
        with st.popover("ⓘ"):
            st.write("""
            MTTR = Soma das Durações das Paradas ÷ Número de Falhas

            A duração é a coluna "Duração (Horas)" da planilha. Se estiver vazia ou inválida,
            usa Fim − Início da parada.
            """)

with h3:
    with st.container(border=True):
        st.metric("Disponibilidade Inerente", fmt(disponibilidade_inerente, 2, "%"))
        st.caption(f"Efetividade de moagem: {fmt(disponibilidade_moagem, 1)}%")
        with st.popover("ⓘ"):
            st.write("""
            Disponibilidade Inerente = MTBF ÷ (MTBF + MTTR)

            Efetividade de moagem = Σ dias efetivos de moagem ÷ dias do período
            """)

with h4:
    with st.container(border=True):
        st.metric("Horas Operadas", fmt(horas_operadas, 0, " h"))
        st.caption(f"{fmt(dias_moagem, 1)} dias efetivos em {fmt(dias_calendario, 0)} dias")
        with st.popover("ⓘ"):
            st.write("""
            Σ (Aproveitamento do tempo de moagem ÷ 100 × 24) de cada dia do período.
            Fonte: planilha Desempenho (indústria inteira), respeitando período e safra.
            """)


# _________________ Evolução e onde param ___________________

col_ev, col_ar = st.columns([3, 2])

with col_ev:
    st.markdown("#### Como o MTBF evoluiu")
    agrupamento = st.radio("Agrupar por", ["Safra", "Mês", "Semana", "Dia"], index=1, horizontal=True,
                           label_visibility="collapsed")
    chave = {"Mês": "MES", "Semana": "SEMANA", "Safra": "SAFRA", "Dia": "Data"}[agrupamento]
    evolucao = evolucao_por(chave)
    poucos = len(evolucao) <= 14

    fig = go.Figure()
    fig.add_bar(x=evolucao["Período"], y=evolucao["Falhas"], name="Falhas", yaxis="y2",
                marker_color=COR["Falhas"], opacity=0.35)
    fig.add_trace(go.Scatter(
        x=evolucao["Período"], y=evolucao["MTBF"], name="MTBF (h)", mode="lines+markers+text" if poucos else "lines+markers",
        line=dict(color=COR["MTBF"], width=3),
        text=[fmt(v, 1) for v in evolucao["MTBF"]] if poucos else None, textposition="top center",
    ))
    if mtbf is not None:
        fig.add_hline(y=mtbf, line_dash="dot", line_color="gray",
                      annotation_text=f"MTBF do período {fmt(mtbf, 1)} h", annotation_position="top left")
    fig.update_layout(
        xaxis_title=None,
        yaxis=dict(title="MTBF (h)"),
        yaxis2=dict(title="Nº de Falhas", overlaying="y", side="right", showgrid=False),
    )
    fig.update_xaxes(type="category")
    mostrar(fig, 400)
    st.caption("O agrupamento escolhido vale para todos os gráficos de evolução desta página.")

with col_ar:
    st.markdown("#### Onde param")
    if falhas.empty:
        st.info("Sem paradas para os filtros selecionados.")
    else:
        t_area = tabela_mtbf(falhas, "AREA", "Área").sort_values("Horas_Parada")
        fig = px.bar(
            t_area, x="Horas_Parada", y="Área", orientation="h",
            text=[fmt(v, 0) for v in t_area["Horas_Parada"]],
            hover_data={"Falhas": True, "MTBF (h)": ":.1f", "MTTR (h)": ":.2f"},
            labels={"Horas_Parada": "Horas de parada (h)"},
        )
        fig.update_traces(textposition="outside", marker_color=COR["MTTR"])
        fig.update_layout(yaxis_title=None)
        mostrar(fig, 400)
        st.caption("Horas de parada por macro-área.")


# _________________ Aprofundar (um assunto por aba) ___________________

st.markdown("#### Aprofundar")
aba_o, aba_f, aba_e, aba_p, aba_t = st.tabs(
    ["Operação", "Falhas e reparo", "Equipamentos e tipos", "Paradas programadas", "Detalhes técnicos"]
)

with aba_o:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Horas Operadas", fmt(horas_operadas, 0, " h"))
    c2.metric("Horas de Parada (falhas)", fmt(horas_parada, 1, " h"),
              help="Inclui as paradas programadas." if incluir_programadas else None)
    c3.metric("Horas de Parada (programada)", fmt(horas_programadas, 1, " h"),
              help=f"{len(paradas_programadas)} parada(s) programada(s).")
    c4.metric("Total de Falhas", fmt(total_falhas, 0))

    st.markdown("##### Horas operadas e horas de parada")
    fig = go.Figure()
    fig.add_bar(x=evolucao["Período"], y=evolucao["HORAS_OPERADAS"], name="Horas operadas",
                marker_color=COR["Disponibilidade"])
    fig.add_bar(x=evolucao["Período"], y=evolucao["Horas_Parada"], name="Horas de parada (falhas)",
                marker_color=COR["MTTR"])
    fig.update_layout(barmode="group", yaxis_title="Horas")
    fig.update_xaxes(type="category")
    mostrar(fig, 340)

with aba_f:
    if falhas.empty:
        st.info("Sem paradas para os filtros selecionados.")
    else:
        st.markdown("##### MTTR")
        fig = go.Figure(go.Bar(
            x=evolucao["Período"], y=evolucao["MTTR"], marker_color=COR["MTTR"],
            text=[fmt(v, 2) for v in evolucao["MTTR"]] if poucos else None, textposition="outside",
        ))
        fig.update_layout(yaxis_title="MTTR (h)", showlegend=False)
        fig.update_xaxes(type="category")
        mostrar(fig, 320)

        st.markdown("##### Horas de parada por tipo")
        rotulo = dict(zip(evolucao[chave], evolucao["Período"]))
        por_tipo = falhas.groupby([chave, "Tipo de Parada"])["DURACAO_H"].sum().reset_index()
        por_tipo["Período"] = por_tipo[chave].map(rotulo)
        por_tipo = por_tipo.dropna(subset=["Período"])
        fig = px.bar(
            por_tipo, x="Período", y="DURACAO_H", color="Tipo de Parada",
            category_orders={"Período": evolucao["Período"].tolist()},
            labels={"DURACAO_H": "Horas de parada (h)"},
        )
        fig.update_layout(barmode="stack", xaxis_title=None)
        fig.update_xaxes(type="category")
        mostrar(fig, 360)

        st.markdown("##### Duração das paradas")
        histograma_referencias(falhas["DURACAO_H"], "Duração da parada (h)", mttr)

with aba_e:
    if falhas.empty:
        st.info("Sem paradas para os filtros selecionados.")
    else:
        st.markdown("##### Pareto - 15 equipamentos com mais horas de parada")
        pareto = (
            falhas.groupby("Localização")
            .agg(Falhas=("DURACAO_H", "size"), Horas_Parada=("DURACAO_H", "sum"))
            .reset_index()
            .sort_values("Horas_Parada", ascending=False)
        )
        total_h = pareto["Horas_Parada"].sum()
        pareto["Acumulado (%)"] = pareto["Horas_Parada"].cumsum() / total_h * 100 if total_h > 0 else 0
        pareto["MTBF (h)"] = horas_operadas / pareto["Falhas"]
        pareto = pareto.head(15)

        fig = go.Figure()
        fig.add_bar(
            x=pareto["Localização"], y=pareto["Horas_Parada"], name="Horas de parada",
            marker_color=COR["MTTR"],
            customdata=pareto[["Falhas", "MTBF (h)"]],
            hovertemplate="%{x}<br>Horas: %{y:.1f}<br>Falhas: %{customdata[0]}<br>MTBF: %{customdata[1]:.1f} h<extra></extra>",
        )
        fig.add_trace(go.Scatter(
            x=pareto["Localização"], y=pareto["Acumulado (%)"], name="Acumulado (%)",
            yaxis="y2", mode="lines+markers", line=dict(color=COR["MTBF"]),
        ))
        fig.update_layout(
            yaxis=dict(title="Horas de parada"),
            yaxis2=dict(title="Acumulado (%)", overlaying="y", side="right", range=[0, 105], showgrid=False),
        )
        mostrar(fig, 400)

        tc1, tc2 = st.columns(2)
        with tc1:
            st.markdown("##### MTBF por tipo de parada (h)")
            t_tipo = tabela_mtbf(falhas, "Tipo de Parada", "Tipo de Parada")
            fig = px.bar(
                t_tipo, x="Tipo de Parada", y="MTBF (h)", text=[fmt(v, 1) for v in t_tipo["MTBF (h)"]],
                hover_data=["Falhas", "MTTR (h)"],
            )
            fig.update_traces(textposition="outside", marker_color=COR["MTBF"])
            fig.update_layout(xaxis_title=None)
            mostrar(fig, 340)
        with tc2:
            st.markdown("##### Falhas por área")
            t_area = tabela_mtbf(falhas, "AREA", "Área")
            fig = px.bar(
                t_area, x="Área", y="Falhas", text="Falhas",
                hover_data=["MTBF (h)", "MTTR (h)", "Horas_Parada"],
            )
            fig.update_traces(textposition="outside", marker_color=COR["Falhas"])
            fig.update_layout(xaxis_title=None)
            mostrar(fig, 340)

with aba_p:
    if paradas_programadas.empty:
        st.info("Nenhuma parada programada no período e filtros selecionados.")
    else:
        pc1, pc2, pc3 = st.columns(3)
        pc1.metric("Quantidade", fmt(len(paradas_programadas), 0))
        pc2.metric("Horas paradas", fmt(horas_programadas, 1, " h"))
        pc3.metric("Duração média", fmt(paradas_programadas["DURACAO_H"].mean(), 1, " h"))

        tabela_prog = paradas_programadas[
            ["INICIO", "FIM", "Localização", "Área / Setor", "DURACAO_H", "Descrição da Ocorrência"]
        ].rename(columns={
            "INICIO": "Início", "FIM": "Fim", "Localização": "Equipamento",
            "DURACAO_H": "Duração (h)", "Descrição da Ocorrência": "Descrição",
        })
        tabela_prog["Duração (h)"] = tabela_prog["Duração (h)"].round(2)
        st.dataframe(tabela_prog, hide_index=True, height=400)
        st.caption(
            "Estas paradas são planejadas e só entram no MTBF se o filtro "
            "'Incluir paradas programadas como falha' estiver marcado (padrão). "
            "Paradas externas são removidas quando o filtro de externas está ativo."
        )

with aba_t:
    # Mesma base dos indicadores: obedece a todos os filtros
    st.subheader("Paradas (Falhas) Filtradas")
    st.dataframe(falhas, height=400, hide_index=True)
    st.caption(
        f"{fmt(len(falhas), 0)} parada(s) | "
        f"Soma da duração: {fmt(falhas['DURACAO_H'].sum(), 1, ' h')}"
    )

    st.subheader("Aproveitamento do Tempo de Moagem (Dias Efetivos) no Período")
    st.dataframe(disp_f, height=400, hide_index=True)

    st.subheader("MTBF por Equipamento")
    if falhas.empty:
        st.info("Sem paradas para os filtros selecionados.")
    else:
        st.dataframe(tabela_mtbf(falhas, "Localização", "Equipamento"), height=400, hide_index=True)

    st.subheader(f"Evolução por {agrupamento}")
    st.dataframe(evolucao.drop(columns=[chave]), height=300, hide_index=True)
