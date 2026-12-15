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
# Planilhas no Drive (mesmo padrão do indicadores_manutencao):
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

# Colunas da planilha de paradas usadas nos gráficos por equipamento (preenchidas manualmente, podem ter vazios)
COLUNAS_EQUIPAMENTO = ["Equipamento", "Localização_Real"]


# _________________________ Funções auxiliares ______________________________

def fmt(valor, casas=1, sufixo=""):
    """Formata no padrão brasileiro: 8.417,1 h"""
    if valor is None or pd.isna(valor):
        return "-"
    txt = f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{txt}{sufixo}"


def mostrar(fig):
    """Gráficos com separadores brasileiros (decimal = vírgula, milhar = ponto)."""
    fig.update_layout(separators=",.")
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


def _limpar_texto(serie):
    """Texto em maiúsculas, sem espaços sobrando; células vazias viram NaN (ficam fora dos gráficos)."""
    s = serie.astype(str).str.strip().str.replace(r"\s+", " ", regex=True).str.upper()
    return s.where(~s.isin(["", "NAN", "NONE", "<NA>", "NAT"]))


def unir_paradas_divididas(df):
    """Une lançamentos de uma MESMA parada dividida à meia-noite: um lançamento termina às 23:59 e o
    seguinte começa às 00:00 do dia seguinte, com a mesma Localização e o mesmo Tipo de Parada.
    Pode encadear vários dias. A parada unida começa no primeiro lançamento, termina no último e soma as
    durações. Colunas de texto ficam com o primeiro valor preenchido. Coluna LANCAMENTOS = nº de linhas unidas."""
    d = df.sort_values("INICIO").reset_index(drop=True)
    if d.empty:
        d["LANCAMENTOS"] = 1
        return d
    chave = (d["Localização"].astype(str).str.upper() + "|" + d["Tipo de Parada"].astype(str)).to_numpy()
    termina_2359 = ((d["FIM"].dt.hour == 23) & (d["FIM"].dt.minute == 59)).to_numpy()
    comeca_0000 = ((d["INICIO"].dt.hour == 0) & (d["INICIO"].dt.minute == 0)).to_numpy()
    dia_inicio = d["INICIO"].dt.normalize().to_numpy()
    dia_fim = d["FIM"].dt.normalize().to_numpy()

    candidatas = {}
    for j in np.flatnonzero(comeca_0000):
        candidatas.setdefault((chave[j], dia_inicio[j]), []).append(j)

    proximo, usados = {}, set()
    for i in np.flatnonzero(termina_2359):
        dia_seguinte = dia_fim[i] + np.timedelta64(1, "D")
        for j in candidatas.get((chave[i], dia_seguinte), []):
            if j not in usados and j != i:
                proximo[i] = j
                usados.add(j)
                break

    grupo = np.arange(len(d))
    for cabeca in range(len(d)):
        if cabeca in usados:
            continue
        atual = cabeca
        while atual in proximo:
            atual = proximo[atual]
            grupo[atual] = grupo[cabeca]
    d["_grupo"] = grupo

    texto = [c for c in d.columns
             if c not in ("INICIO", "FIM") and (d[c].dtype == object or pd.api.types.is_string_dtype(d[c]))]
    d[texto] = d[texto].replace(r"^\s*$", np.nan, regex=True)   # vazio não pode "ganhar" do texto preenchido
    agg = {c: "first" for c in d.columns if c not in ("_grupo", "INICIO", "FIM", "DURACAO_H")}
    agg.update({"INICIO": "min", "FIM": "max", "DURACAO_H": "sum"})
    g = d.groupby("_grupo", sort=False)
    unido = g.agg(agg)
    unido["LANCAMENTOS"] = g.size()
    if "Descrição da Ocorrência" in unido.columns:
        unido["Descrição da Ocorrência"] = unido["Descrição da Ocorrência"].fillna("")
    return unido.reset_index(drop=True)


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

    # Colunas de equipamento (preenchidas manualmente): vazios viram NaN e ficam fora dos gráficos
    for col in COLUNAS_EQUIPAMENTO:
        df[col] = _limpar_texto(df[col]) if col in df.columns else np.nan

    # Usa a coluna "Duração (Horas)" da planilha (aceita 0,42 / 0.42 / 1.234,5).
    # Se estiver vazia/inválida, usa Fim − Início como reserva.
    dur_calc = (df["FIM"] - df["INICIO"]).dt.total_seconds() / 3600
    if "Duração (Horas)" in df.columns:
        df["DURACAO_H"] = _para_float(df["Duração (Horas)"]).fillna(dur_calc)
    else:
        df["DURACAO_H"] = dur_calc
    df = df[df["DURACAO_H"] > 0]

    # Uma parada que atravessa a meia-noite é lançada em duas (ou mais) linhas: une em uma só parada.
    # Vale para todos os indicadores e gráficos (nº de falhas, MTBF, MTTR, equipamentos...).
    df = unir_paradas_divididas(df)

    # Mantém as colunas de data/duração iguais ao que é usado nos indicadores. As colunas de data e
    # hora separadas e a duração em HH:MM deixam de valer para paradas unidas, por isso saem da tabela.
    df["Início (Data/Hora)"] = df["INICIO"]
    df["Fim (Data/Hora)"] = df["FIM"]
    df["Duração (Horas)"] = df["DURACAO_H"]
    df = df.drop(columns=[c for c in ["Data Início", "Hora Início", "Data Fim", "Hora Fim", "Duração (HH:MM)"]
                          if c in df.columns])

    df["DATA_CONVERTIDA"] = df["INICIO"].dt.normalize()
    df["ANO"] = df["INICIO"].dt.year
    df["MES"] = df["INICIO"].dt.to_period("M").dt.to_timestamp()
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
    df["ANO"] = df["Data"].dt.year
    df["MES"] = df["Data"].dt.to_period("M").dt.to_timestamp()
    return df.reset_index(drop=True)


paradas = carregar_paradas()
disp = carregar_disponibilidade()


# _________________________ Classificações ______________________________

def classificar_safra(data):
    # Safra = ano civil. Ex.: qualquer data de 2025 = Safra 25
    return f"Safra {str(data.year)[-2:]}"


paradas["SAFRA"] = paradas["INICIO"].apply(classificar_safra)
disp["SAFRA"] = disp["Data"].apply(classificar_safra)

# Chaves extras para o eixo X dos gráficos (semana começa na segunda, termina no domingo)
paradas["SEMANA"] = paradas["DATA_CONVERTIDA"].dt.to_period("W-SUN").dt.start_time
disp["SEMANA"] = disp["Data"].dt.to_period("W-SUN").dt.start_time
paradas["DIA"] = paradas["DATA_CONVERTIDA"]
disp["DIA"] = disp["Data"]

# "Área / Setor" -> macro-área (antes da barra) para um gráfico mais limpo
paradas["AREA"] = paradas["Área / Setor"].str.split("/").str[0].str.strip()
paradas.loc[paradas["AREA"].str.startswith("UTIL"), "AREA"] = "UTILIDADES"
paradas.loc[paradas["AREA"].str.startswith("PRODU"), "AREA"] = "PRODUÇÃO"


# _________________________ Aplicação de Filtros _____________________________

data_min = min(disp["Data"].min(), paradas["DATA_CONVERTIDA"].min()).date()
data_max = max(disp["Data"].max(), paradas["DATA_CONVERTIDA"].max()).date()

with st.expander("Abrir Filtros"):
    safra_selecionada = st.multiselect(
        "Selecione a Safra",
        sorted(set(disp["SAFRA"]) | set(paradas["SAFRA"])),
    )
    area_selecionada = st.multiselect(
        "Selecione a Área / Setor",
        sorted(paradas["Área / Setor"].dropna().unique().tolist()),
    )
    tipo_selecionado = st.multiselect(
        "Selecione o Tipo de Parada",
        sorted(paradas["Tipo de Parada"].dropna().unique().tolist()),
    )
    equipamento_selecionado = st.multiselect(
        "Selecione o Equipamento (Localização)",
        sorted(paradas["Localização"].dropna().unique().tolist()),
    )
    equip_col_selecionado = st.multiselect(
        "Selecione o Equipamento (coluna Equipamento)",
        sorted(paradas["Equipamento"].dropna().unique().tolist()),
    )
    localreal_selecionado = st.multiselect(
        "Selecione a Localização Real (coluna Localização_Real)",
        sorted(paradas["Localização_Real"].dropna().unique().tolist()),
    )
    incluir_programadas = st.checkbox(
        "Incluir paradas programadas como falha", value=True
    )
    excluir_externas = st.checkbox(
        "Excluir paradas externas (clima, incêndio acidental, Frente de Colheita e área Agrícola)", value=True
    )
    periodo = st.date_input(
        "Período",
        value=(data_min, data_max),
        min_value=data_min,
        max_value=data_max,
    )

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
if equip_col_selecionado:
    paradas_f = paradas_f[paradas_f["Equipamento"].isin(equip_col_selecionado)]
if localreal_selecionado:
    paradas_f = paradas_f[paradas_f["Localização_Real"].isin(localreal_selecionado)]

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

# Eixo X dos gráficos de evolução (padrão: Safra)
OPCOES_EIXO = {"Safra": "SAFRA", "Mês": "MES", "Semana": "SEMANA", "Dia": "DIA"}


def evolucao_por(chave):
    """Horas operadas, falhas, MTBF e MTTR agrupados por SAFRA, MES, SEMANA ou DIA."""
    op = disp_f.groupby(chave)["HORAS_OPERADAS"].sum().reset_index()
    if falhas.empty:
        t = op.copy()
        t["Falhas"], t["Horas_Parada"] = 0, 0.0
    else:
        fl = (
            falhas.groupby(chave)
            .agg(Falhas=("DURACAO_H", "size"), Horas_Parada=("DURACAO_H", "sum"))
            .reset_index()
        )
        t = op.merge(fl, on=chave, how="left").fillna({"Falhas": 0, "Horas_Parada": 0})
    t = t.sort_values(chave).reset_index(drop=True)
    t["MTBF"] = t.apply(lambda r: r["HORAS_OPERADAS"] / r["Falhas"] if r["Falhas"] > 0 else None, axis=1)
    t["MTTR"] = t.apply(lambda r: r["Horas_Parada"] / r["Falhas"] if r["Falhas"] > 0 else None, axis=1)
    if chave == "SAFRA":
        t["Período"] = t[chave].astype(str)
    else:
        t["Período"] = t[chave].dt.strftime("%m/%Y" if chave == "MES" else "%d/%m/%Y")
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


# _________________ Criação da Página ___________________________
st.title("MTBF - Mean Time Between Failures")

# Linha 1
l1c1, l1c2, l1c3, l1c4 = st.columns(4)

# Linha 2
l2c1, l2c2, l2c3, l2c4 = st.columns(4)

# Seletor do período dos gráficos
leixo = st.columns(1)[0]

# Linha 3 em diante
l3c1 = st.columns(1)[0]
l3bc1 = st.columns(1)[0]
l5c1 = st.columns(1)[0]
l5sel = st.columns(1)[0]
l5bc1 = st.columns(1)[0]
l6c1 = st.columns(1)[0]
l7c1, l7c2 = st.columns(2)
l8c1 = st.columns(1)[0]
l9c1 = st.columns(1)[0]

# __________________ Visualização das Informações ______________

with l1c1:
    st.metric("MTBF", fmt(mtbf, 2, " h"))

    with st.popover("Como é calculado?"):
        st.write("""
        MTBF = Horas Operadas ÷ Número de Falhas

        Horas Operadas = Σ (Aproveitamento do tempo de moagem ÷ 100 × 24) no período.
        Fonte: planilha Desempenho, coluna "Aproveit. tempo Moagem (%)" (indústria inteira).

        Número de Falhas = paradas registradas no período, de acordo com os filtros.
        Fonte: Paradas. Por padrão, as paradas programadas contam como falha
        (desmarque o filtro para excluí-las) e as paradas externas (clima, incêndio
        acidental, Frente de Colheita e área Agrícola) ficam de fora.

        Uma parada lançada em duas ou mais linhas por atravessar a meia-noite (uma até 23:59 e a
        seguinte a partir de 00:00) conta como UMA falha.

        Quando se filtra por área, tipo ou equipamento, o tempo operado continua sendo o da indústria inteira.
        """)

with l1c2:
    st.metric("MTTR", fmt(mttr, 2, " h"))

    with st.popover("Como é calculado?"):
        st.write("""
        MTTR = Soma das Durações das Paradas ÷ Número de Falhas

        A duração é a coluna "Duração (Horas)" da planilha. Se estiver vazia ou inválida,
        usa Fim − Início da parada. Em paradas lançadas em mais de uma linha (virada de dia),
        somam-se as durações das linhas.
        """)

with l1c3:
    st.metric("Taxa de Falhas (λ)", fmt(taxa_falhas, 4, " falhas/h"))
    if taxa_falhas is not None:
        st.caption(f"≈ {fmt(taxa_falhas * 1000, 1)} falhas a cada 1.000 h operadas")

    with st.popover("Como é calculada?"):
        st.write("""
        λ = 1 ÷ MTBF

        Equivale a Número de Falhas ÷ Horas Operadas.
        Representa a taxa média de falhas por hora de operação.
        """)

with l1c4:
    st.metric("Total de Falhas", fmt(total_falhas, 0))
    n_unidas = int((falhas["LANCAMENTOS"] > 1).sum())
    if n_unidas > 0:
        st.caption(f"{fmt(n_unidas, 0)} falha(s) lançada(s) em mais de uma linha (virada de dia) contada(s) uma vez.")

    with st.popover("Como é calculado?"):
        st.write("""
        Quantidade de paradas no período, de acordo com os filtros.

        Por padrão, inclui as paradas programadas (desmarque o filtro para excluí-las)
        e exclui as paradas externas (clima, incêndio acidental, Frente de Colheita
        e área Agrícola).

        Uma parada lançada em duas ou mais linhas por atravessar a meia-noite (uma até 23:59 e a
        seguinte a partir de 00:00, mesma localização e mesmo tipo) conta como uma só.
        """)

with l2c1:
    st.metric("Horas Operadas", fmt(horas_operadas, 0, " h"))
    st.caption(
        f"{fmt(dias_moagem, 1)} dias efetivos de moagem "
        f"em {fmt(dias_calendario, 0)} dias do período"
    )

with l2c2:
    st.metric("Horas de Parada (falhas)", fmt(horas_parada, 1, " h"))
    if incluir_programadas:
        st.caption("Inclui as paradas programadas.")
    if excluir_externas:
        st.caption("Exclui clima, incêndio acidental, Frente de Colheita e área Agrícola.")

with l2c3:
    st.metric("Horas de Parada (programada)", fmt(horas_programadas, 1, " h"))
    st.caption(f"{len(paradas_programadas)} parada(s) programada(s) - detalhes na seção abaixo.")

with l2c4:
    st.metric(
        "Disponibilidade Inerente",
        fmt(disponibilidade_inerente, 2, "%"),
    )
    st.caption(f"Efetividade de moagem no período: {fmt(disponibilidade_moagem, 1)}%")

    with st.popover("Como é calculada?"):
        st.write("""
        Disponibilidade Inerente = MTBF ÷ (MTBF + MTTR)

        Efetividade de moagem = Σ dias efetivos de moagem ÷ dias do período
        """)

with leixo:
    eixo_label = st.radio(
        "Período dos Gráficos",
        list(OPCOES_EIXO.keys()),
        index=0,  # Safra
        horizontal=True,
    )
    chave = OPCOES_EIXO[eixo_label]
    evolucao = evolucao_por(chave)
    poucos_pontos = len(evolucao) <= 14

with l3c1:
    # Detalhamento das horas de parada por tipo, mostrado ao passar o mouse sobre a barra
    def detalhe_periodo(valor):
        if falhas.empty:
            return ""
        g = (
            falhas[falhas[chave] == valor]
            .groupby("Tipo de Parada")["DURACAO_H"]
            .sum()
            .sort_values(ascending=False)
        )
        return "<br>".join(f"{tipo}: {fmt(h, 1)} h" for tipo, h in g.items())

    detalhes = [detalhe_periodo(v) for v in evolucao[chave]]

    fig = go.Figure()
    fig.add_bar(
        x=evolucao["Período"],
        y=evolucao["MTBF"],
        name="MTBF (h)",
        marker_color="#636EFA",
        text=[fmt(v, 1) for v in evolucao["MTBF"]] if poucos_pontos else None,
        textposition="outside",
    )
    fig.add_bar(
        x=evolucao["Período"],
        y=evolucao["Horas_Parada"],
        name="Horas de parada (h)",
        marker_color="#EF553B",
        visible="legendonly",
        customdata=detalhes,
        hovertemplate="<b>%{x}</b><br>Horas de parada: %{y:,.1f} h<br><br>%{customdata}<extra></extra>",
    )
    fig.add_bar(
        x=evolucao["Período"],
        y=evolucao["HORAS_OPERADAS"],
        name="Horas operadas (h)",
        marker_color="#00CC96",
        visible="legendonly",
    )
    if mtbf is not None:
        fig.add_hline(y=mtbf, line_dash="dash", annotation_text=f"MTBF do período: {fmt(mtbf, 1)} h")
    fig.update_layout(
        title=f"Evolução do MTBF por {eixo_label}",
        xaxis_title=eixo_label,
        yaxis_title="MTBF (h)",
        barmode="group",
        legend=dict(orientation="h"),
    )
    fig.update_xaxes(type="category")
    mostrar(fig)
    st.caption("Clique na legenda para exibir as horas de parada e as horas operadas.")

with l3bc1:
    fig = px.bar(
        evolucao,
        x="Período",
        y="MTTR",
        text=evolucao["MTTR"].round(2) if poucos_pontos else None,
        title=f"Evolução do MTTR (h) por {eixo_label}",
        labels={"Período": eixo_label},
    )
    fig.update_traces(textposition="outside")
    fig.update_xaxes(type="category")
    fig.update_layout(yaxis_title="MTTR (h)")
    mostrar(fig)

with l5c1:
    t_area = tabela_mtbf(falhas, "AREA", "Área")
    fig = px.bar(
        t_area,
        x="Área",
        y="Falhas",
        text="Falhas",
        hover_data=["MTBF (h)", "MTTR (h)", "Horas_Parada"],
        title="Falhas por Área",
    )
    fig.update_traces(textposition="outside")
    mostrar(fig)

with l5sel:
    sel_c1, sel_c2 = st.columns([1, 1])
    with sel_c1:
        col_equip = st.radio(
            "Coluna dos gráficos de equipamento",
            COLUNAS_EQUIPAMENTO,
            index=0,  # Equipamento
            horizontal=True,
        )
    with sel_c2:
        top_n = st.slider("Quantidade de itens nos gráficos", min_value=5, max_value=50, value=15, step=1)

# Paradas com a coluna escolhida preenchida (as vazias ficam fora dos dois gráficos de equipamento)
falhas_equip = falhas.dropna(subset=[col_equip])


def legenda_cobertura():
    st.caption(
        f"{fmt(len(falhas_equip), 0)} de {fmt(len(falhas), 0)} paradas têm '{col_equip}' preenchido "
        f"({fmt(len(falhas_equip) / len(falhas) * 100 if len(falhas) else 0, 1)}%). "
        "As demais ficam fora deste gráfico."
    )


with l5bc1:
    if falhas_equip.empty:
        st.info(f"Nenhuma parada com '{col_equip}' preenchido para os filtros selecionados.")
    else:
        por_equip = (
            falhas_equip.groupby(col_equip)
            .agg(Paradas=("DURACAO_H", "size"), Horas_Parada=("DURACAO_H", "sum"))
            .reset_index()
            .sort_values(["Paradas", "Horas_Parada"], ascending=False)
            .head(top_n)
        )
        por_equip["MTBF (h)"] = horas_operadas / por_equip["Paradas"]
        por_equip["MTTR (h)"] = por_equip["Horas_Parada"] / por_equip["Paradas"]
        fig = px.bar(
            por_equip,
            x=col_equip,
            y="Paradas",
            text="Paradas",
            hover_data=["Horas_Parada", "MTBF (h)", "MTTR (h)"],
            title=f"Número de paradas por {col_equip}",
        )
        fig.update_traces(textposition="outside")
        fig.update_layout(xaxis_title=col_equip, yaxis_title="Número de paradas")
        mostrar(fig)
        legenda_cobertura()

with l6c1:
    # Pareto por equipamento (horas de parada)
    if falhas_equip.empty:
        st.info(f"Nenhuma parada com '{col_equip}' preenchido para os filtros selecionados.")
    else:
        pareto = (
            falhas_equip.groupby(col_equip)
            .agg(Falhas=("DURACAO_H", "size"), Horas_Parada=("DURACAO_H", "sum"))
            .reset_index()
            .sort_values("Horas_Parada", ascending=False)
            .head(top_n)
        )
        pareto["MTBF (h)"] = horas_operadas / pareto["Falhas"]
        total_h = falhas_equip["DURACAO_H"].sum()
        pareto["Acumulado (%)"] = pareto["Horas_Parada"].cumsum() / total_h * 100 if total_h > 0 else 0

        fig = go.Figure()
        fig.add_bar(
            x=pareto[col_equip],
            y=pareto["Horas_Parada"],
            name="Horas de parada",
            customdata=pareto[["Falhas", "MTBF (h)"]],
            hovertemplate="%{x}<br>Horas: %{y:.1f}<br>Falhas: %{customdata[0]}<br>MTBF: %{customdata[1]:.1f} h<extra></extra>",
        )
        fig.add_trace(
            go.Scatter(
                x=pareto[col_equip],
                y=pareto["Acumulado (%)"],
                name="Acumulado (%)",
                yaxis="y2",
                mode="lines+markers",
            )
        )
        fig.update_layout(
            title=f"Horas de paradas por {col_equip}",
            yaxis=dict(title="Horas de parada"),
            yaxis2=dict(title="Acumulado (%)", overlaying="y", side="right", range=[0, 105]),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        )
        mostrar(fig)
        legenda_cobertura()

with l7c1:
    t_tipo = tabela_mtbf(falhas, "Tipo de Parada", "Tipo de Parada").sort_values("MTBF (h)", ascending=False)
    fig = px.bar(
        t_tipo,
        x="Tipo de Parada",
        y="MTBF (h)",
        text=t_tipo["MTBF (h)"].round(1),
        hover_data=["Falhas", "MTTR (h)"],
        title="MTBF por Tipo de Parada (h)",
    )
    fig.update_traces(textposition="outside")
    mostrar(fig)

with l7c2:
    fig = px.histogram(
        falhas,
        x="DURACAO_H",
        nbins=30,
        title="Distribuição da Duração das Paradas",
        labels={"DURACAO_H": "Duração (h)"},
    )
    fig.update_layout(yaxis_title="Quantidade de paradas")
    mostrar(fig)

with l8c1:
    st.subheader("Paradas Programadas")
    if paradas_programadas.empty:
        st.info("Nenhuma parada programada no período e filtros selecionados.")
    else:
        pc1, pc2, pc3 = st.columns(3)
        pc1.metric("Quantidade", len(paradas_programadas))
        pc2.metric("Horas paradas", fmt(horas_programadas, 1, " h"))
        pc3.metric("Duração média", fmt(paradas_programadas["DURACAO_H"].mean(), 1, " h"))

        tabela_prog = paradas_programadas[
            ["INICIO", "FIM", "Localização", "Área / Setor", "DURACAO_H", "Descrição da Ocorrência"]
        ].rename(
            columns={
                "INICIO": "Início",
                "FIM": "Fim",
                "Localização": "Equipamento",
                "DURACAO_H": "Duração (h)",
                "Descrição da Ocorrência": "Descrição",
            }
        )
        tabela_prog["Duração (h)"] = tabela_prog["Duração (h)"].round(2)
        st.dataframe(tabela_prog, hide_index=True, use_container_width=True)
        st.caption(
            "Estas paradas são planejadas e só entram no MTBF se o filtro "
            "'Incluir paradas programadas como falha' estiver marcado (padrão). "
            "Paradas externas são removidas quando o filtro de externas está ativo."
        )

with l9c1:
    with st.expander("Mais Detalhes - Dados Brutos"):
        # Mesma base dos indicadores: obedece a todos os filtros
        # (período, safra, área, tipo, equipamento, externas e programadas como falha)
        st.subheader("Paradas (Falhas) Filtradas")
        st.dataframe(falhas, height=400)
        st.caption(
            f"{fmt(len(falhas), 0)} parada(s) | "
            f"Soma da duração: {fmt(falhas['DURACAO_H'].sum(), 1, ' h')} | "
            f"Coluna LANCAMENTOS = nº de linhas da planilha unidas em cada parada (virada de dia)"
        )

        st.subheader("Aproveitamento do Tempo de Moagem (Dias Efetivos) no Período")
        st.dataframe(disp_f, height=400)

        st.subheader(f"MTBF por Equipamento ({col_equip})")
        st.dataframe(tabela_mtbf(falhas_equip, col_equip, "Equipamento"), height=400)
