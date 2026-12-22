import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import os
import json
import ast
import re
import unicodedata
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
SEM_RASTREIO = "(Sem rastreio)"

# Ordem das etapas da coluna RASTREIO no gráfico, do início à conclusão.
# Preencha com os nomes exatos, ex.: ["Aberta", "Em análise", "Em execução", "Concluída"].
# Vazia (ou com etapas faltando): as demais aparecem da mais frequente para a menos frequente.
ORDEM_RASTREIO = []

# Meta de ações concluídas dentro do prazo (%)
meta_no_prazo = 80

# Quantidade padrão de executantes exibidos no gráfico (ajustável pelo slider)
TOP_EXECUTANTES_PADRAO = 15

# Vínculo Ações x Paradas (por ID da Análise)
PLANILHA_PARADAS = "Paradas_25_26"

COL_ID_ANALISE = "ID_ANÁLISE"          # na planilha Acoes: lista de IDs, ex.: ['202611221819']
COL_DESC_PARADA = "Descrição da Ocorrência"
COL_AREA = "Área / Setor"
COL_TIPO = "Tipo de Parada"
COL_LOC = "Localização_Real"
COL_EQUIP = "Equipamento"
SEM_LOCALIZACAO = "(Sem localização)"
SEM_EQUIPAMENTO = "(Sem equipamento)"

ICONE_STATUS = {
    "CONCLUÍDO": "✅",
    "NO PRAZO": "🔵",
    "ATRASADO": "🔴",
    "CANCELADA": "⚪",
}

# Ordem das ações na lista de ações vinculadas (o que exige ação vem primeiro)
ORDEM_STATUS = ["ATRASADO", "NO PRAZO", "CONCLUÍDO", "CANCELADA"]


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


def id_texto(valor):
    """ID da ação como texto sem casas decimais (1.0 -> '1'); vazio vira ''."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    try:
        return f"{float(valor):.0f}"
    except (TypeError, ValueError):
        return str(valor).strip()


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

    # ID da ação em texto (usado no filtro)
    df["ID_TXT"] = df["ID"].map(id_texto) if "ID" in df.columns else ""

    # Origem e Executante padronizados
    df["ORIGEM_N"] = normalizar_categoria(df["ORIGEM"], SEM_ORIGEM)

    # Na planilha, ações canceladas trazem "CANCELADA" no campo EXECUTANTE
    executante = df["EXECUTANTE"].astype(str).str.strip()
    executante = executante.where(executante.str.upper() != "CANCELADA", "")
    df["EXECUTANTE_N"] = normalizar_categoria(executante, SEM_EXECUTANTE)

    # Fluxo (OS, Não se aplica, Gestão de Mudanças) padronizado
    fluxo = df["FLUXO"] if "FLUXO" in df.columns else pd.Series("", index=df.index)
    df["FLUXO_N"] = normalizar_categoria(fluxo, SEM_FLUXO)

    # Rastreio (etapa da ação, do início à conclusão) padronizado
    rastreio = df["RASTREIO"] if "RASTREIO" in df.columns else pd.Series("", index=df.index)
    df["RASTREIO_N"] = normalizar_categoria(rastreio, SEM_RASTREIO)

    # Campos calculados
    hoje = pd.Timestamp.today().normalize()
    concluida = df["STATUS"] == STATUS_CONCLUIDO

    df["DIAS_CICLO"] = (df["DATA_FECHAMENTO"] - df["DATA_ABERTURA"]).dt.days
    df["DESVIO_PRAZO_DIAS"] = (df["DATA_FECHAMENTO"] - df["DATA_PRAZO"]).dt.days
    df["CONCLUIDA_NO_PRAZO"] = concluida & (df["DESVIO_PRAZO_DIAS"] <= 0)
    df["DIAS_EM_ATRASO"] = (hoje - df["DATA_PRAZO"]).dt.days.where(df["STATUS"] == "ATRASADO")
    df["DIAS_PARA_VENCER"] = (df["DATA_PRAZO"] - hoje).dt.days.where(df["STATUS"] == "NO PRAZO")

    return df


# _________________ Vínculo Ações x Paradas (por ID da Análise) _________________

def normalizar_texto(valor):
    """Minúsculas, sem acentos, sem pontuação e com espaços únicos (só para comparar/buscar)."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^\w\s]", " ", texto.casefold())
    return re.sub(r"\s+", " ", texto).strip()


def limpar_id(valor):
    return re.sub(r"\.0$", "", str(valor).strip())


def parse_ids(valor):
    """Lê a coluna ID_ANÁLISE. Aceita lista Python (['2026...', '2026...']),
    números separados por vírgula/ponto e vírgula ou um ID isolado."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return []
    texto = str(valor).strip()
    if not texto or texto.lower() in ("nan", "none"):
        return []
    # O Excel costuma trocar aspas retas por aspas curvas
    texto = texto.translate(str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'}))
    try:
        obj = ast.literal_eval(texto)
    except (ValueError, SyntaxError):
        return list(dict.fromkeys(re.findall(r"\d{12}", texto)))
    itens = obj if isinstance(obj, (list, tuple, set)) else [obj]
    ids = [limpar_id(i) for i in itens]
    return list(dict.fromkeys(i for i in ids if i))


def consolidar_paradas(df):
    """Uma parada que atravessa a meia-noite ocupa duas (ou mais) linhas: a segunda
    começa às 00:00, a anterior termina às 23:59 e a descrição é a mesma.
    Essas linhas são unidas sob o ID da primeira (PARADA_ID)."""
    df = df.copy()
    df["DESC_CHAVE"] = df[COL_DESC_PARADA].map(normalizar_texto)
    df = df.sort_values(["INICIO", "ID_LINHA"])

    abertas = {}   # (descrição, dia em que a linha terminou às 23:59) -> PARADA_ID
    raizes = []
    for r in df.itertuples():
        id_raiz = r.ID_LINHA
        if r.INICIO.hour == 0 and r.INICIO.minute == 0:
            dia_anterior = r.INICIO.normalize() - pd.Timedelta(days=1)
            id_raiz = abertas.get((r.DESC_CHAVE, dia_anterior), r.ID_LINHA)
        if pd.notna(r.FIM) and r.FIM.hour == 23 and r.FIM.minute >= 58:
            abertas[(r.DESC_CHAVE, r.FIM.normalize())] = id_raiz
        raizes.append(id_raiz)

    df["PARADA_ID"] = raizes
    return df


def parse_datahora(serie):
    """Lê datas/horas em 'dd/mm/aaaa hh:mm' (Google Sheets) ou 'aaaa-mm-dd hh:mm' (ISO).
    Não dá para usar dayfirst=True direto: ele troca dia e mês das datas ISO."""
    s = serie.astype(str).str.strip()
    eh_iso = s.str.match(r"^\d{4}-\d{2}-\d{2}")
    iso = pd.to_datetime(s.where(eh_iso), errors="coerce")
    resto = s.where(~eh_iso)
    try:
        br = pd.to_datetime(resto, dayfirst=True, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        br = pd.to_datetime(resto, dayfirst=True, errors="coerce")
    return iso.fillna(br)


@st.cache_data(ttl=300)
def carregar_paradas():
    gc = get_gspread_client()
    planilha = gc.open(PLANILHA_PARADAS)
    try:
        aba = planilha.worksheet(PLANILHA_PARADAS)
    except gspread.WorksheetNotFound:
        aba = planilha.sheet1
    df = pd.DataFrame(aba.get_all_records())

    for coluna in (COL_AREA, COL_TIPO, COL_LOC, COL_EQUIP, COL_DESC_PARADA):
        if coluna not in df.columns:
            df[coluna] = ""
        df[coluna] = df[coluna].fillna("").astype(str).str.strip()

    df["INICIO"] = parse_datahora(df["Início (Data/Hora)"])
    df["FIM"] = parse_datahora(df["Fim (Data/Hora)"])
    df["DURACAO_H"] = pd.to_numeric(
        df["Duração (Horas)"].astype(str).str.replace(",", ".", regex=False),
        errors="coerce",
    )

    # ID da planilha (AAAAMMDDHHMM); se faltar, é calculado pelo início
    if "ID" in df.columns:
        id_planilha = df["ID"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    else:
        id_planilha = pd.Series("", index=df.index)
    id_calculado = df["INICIO"].dt.strftime("%Y%m%d%H%M")
    df["ID_LINHA"] = id_planilha.where(id_planilha.str.fullmatch(r"\d{12}"), id_calculado)

    df = df.dropna(subset=["ID_LINHA", "INICIO"])
    return consolidar_paradas(df)


def resumir_paradas(linhas):
    """Uma linha por parada (já com as continuações unidas)."""
    resumo = linhas.groupby("PARADA_ID").agg(
        INICIO=("INICIO", "min"),
        FIM=("FIM", "max"),
        DURACAO_H=("DURACAO_H", "sum"),
        DESCRICAO=(COL_DESC_PARADA, "first"),
        AREA=(COL_AREA, "first"),
        TIPO=(COL_TIPO, "first"),
        LOCALIZACAO=(COL_LOC, "first"),
        EQUIPAMENTO=(COL_EQUIP, "first"),
    ).reset_index()

    resumo["LOCALIZACAO"] = normalizar_categoria(resumo["LOCALIZACAO"], SEM_LOCALIZACAO)
    resumo["EQUIPAMENTO"] = normalizar_categoria(resumo["EQUIPAMENTO"], SEM_EQUIPAMENTO)

    resumo["FALHA_CHAVE"] = resumo["DESCRICAO"].map(normalizar_texto)
    grafia = (
        resumo[resumo["FALHA_CHAVE"] != ""]
        .groupby("FALHA_CHAVE")["DESCRICAO"]
        .agg(lambda s: s.value_counts().idxmax())
    )
    resumo["FALHA"] = resumo["FALHA_CHAVE"].map(grafia).fillna("(Sem descrição)")
    return resumo.sort_values("INICIO", ascending=False).reset_index(drop=True)


@st.cache_data(ttl=300)
def carregar_resumo_paradas():
    """Resumo por parada, calculado uma vez e guardado junto com a carga da planilha."""
    return resumir_paradas(carregar_paradas())


def montar_vinculos(acoes_ref, id_para_raiz):
    """Tabela N x N (ação, parada) a partir da coluna ID_ANÁLISE.
    Também devolve os IDs citados que não existem na planilha de paradas."""
    vinculos, invalidos = [], []
    for idx, valor in acoes_ref[COL_ID_ANALISE].items():
        for id_ in parse_ids(valor):
            raiz = id_para_raiz.get(id_)
            if raiz is None:
                invalidos.append({"ID da ação": acoes_ref.at[idx, "ID"], "ID_ANÁLISE citado": id_})
            else:
                vinculos.append({"IDX_ACAO": idx, "PARADA_ID": raiz})
    vinc = pd.DataFrame(vinculos, columns=["IDX_ACAO", "PARADA_ID"]).drop_duplicates()
    inval = pd.DataFrame(invalidos, columns=["ID da ação", "ID_ANÁLISE citado"])
    return vinc, inval


def agrupar_por(campo, paradas_tab, vinculos, acoes_ref):
    """Resumo por Equipamento, Localização ou Falha: paradas, horas e status das ações
    (cada ação conta uma vez por grupo, mesmo que atenda várias paradas dele)."""
    paradas_grupo = paradas_tab.groupby(campo).agg(
        Paradas=("PARADA_ID", "size"),
        Horas=("DURACAO_H", "sum"),
        Ultima=("INICIO", "max"),
    )

    colunas_acoes = ["Acoes", "Em_Aberto", "Atrasadas", "Concluidas"]
    if vinculos.empty:
        acoes_grupo = pd.DataFrame(columns=colunas_acoes)
    else:
        por_acao = (
            vinculos.merge(paradas_tab[["PARADA_ID", campo]], on="PARADA_ID")
            .drop_duplicates([campo, "IDX_ACAO"])
            .merge(acoes_ref[["STATUS"]], left_on="IDX_ACAO", right_index=True)
        )
        por_acao = por_acao.assign(
            _aberta=por_acao["STATUS"].isin(STATUS_ABERTOS),
            _atrasada=por_acao["STATUS"] == "ATRASADO",
            _concluida=por_acao["STATUS"] == STATUS_CONCLUIDO,
        )
        acoes_grupo = por_acao.groupby(campo).agg(
            Acoes=("IDX_ACAO", "nunique"),
            Em_Aberto=("_aberta", "sum"),
            Atrasadas=("_atrasada", "sum"),
            Concluidas=("_concluida", "sum"),
        )

    tabela = paradas_grupo.join(acoes_grupo)
    tabela[colunas_acoes] = tabela[colunas_acoes].fillna(0).astype(int)
    tabela["Horas"] = tabela["Horas"].round(1)
    return (
        tabela.reset_index()
        .sort_values(["Horas", "Paradas"], ascending=False)
        .reset_index(drop=True)
    )


def truncar_texto(texto, limite):
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= limite else texto[: limite - 3] + "..."


def formatar_data(valor):
    return valor.strftime("%d/%m/%Y") if pd.notna(valor) else "—"


def mostrar_acao(acao, ids_paradas):
    """Expander com os dados de uma ação."""
    icone = ICONE_STATUS.get(acao["STATUS"], "⚫")
    titulo = truncar_texto(acao["AÇÃO"], 110)
    titulo = re.sub(r"([\\`*_{}\[\]()#+!~|<>:$])", r"\\\1", titulo)   # evita que o texto vire markdown
    with st.expander(f"{icone} {acao['STATUS']} — {titulo}"):
        st.markdown(f"**Ação:** {acao['AÇÃO']}")
        d1, d2, d3, d4, d5 = st.columns(5)
        d1.write(f"**Executante**\n\n{acao['EXECUTANTE_N']}")
        d2.write(f"**Fluxo**\n\n{acao.get('FLUXO_N', '—')}")
        d3.write(f"**Abertura**\n\n{formatar_data(acao['DATA_ABERTURA'])}")
        d4.write(f"**Prazo**\n\n{formatar_data(acao['DATA_PRAZO'])}")
        d5.write(f"**Fechamento**\n\n{formatar_data(acao['DATA_FECHAMENTO'])}")
        if pd.notna(acao["DIAS_EM_ATRASO"]):
            st.warning(f"Em atraso há {int(acao['DIAS_EM_ATRASO'])} dias.")
        andamento = str(acao.get("ANDAMENTO", "")).strip()
        if andamento and andamento.lower() != "nan":
            st.markdown(f"**Andamento:** {andamento}")
        try:
            id_acao = f"{float(acao['ID']):.0f}"
        except (TypeError, ValueError):
            id_acao = str(acao["ID"]) or "—"
        st.caption(f"ID da ação: {id_acao} · Atende {len(ids_paradas)} parada(s): {', '.join(ids_paradas)}")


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
    ids_disponiveis = sorted(
        {i for i in acoes["ID_TXT"].unique() if i},
        key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else 0, x),
    )
    id_selecionado = st.multiselect(
        "Selecione o ID da Ação",
        ids_disponiveis,
        help="Digite para buscar. Aceita mais de um ID.",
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

if id_selecionado:
    acoes_filtradas = acoes_filtradas[acoes_filtradas["ID_TXT"].isin(id_selecionado)]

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
l_rastreio = tab_geral.container()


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


# Gráfico 9 - Ações por etapa do Rastreio
with l_rastreio:
    rastreio_count = (
        acoes_filtradas["RASTREIO_N"]
        .value_counts()
        .reset_index()
    )
    rastreio_count.columns = ["Rastreio", "Quantidade"]

    ordem_rastreio = [r for r in ORDEM_RASTREIO if r in rastreio_count["Rastreio"].values]
    ordem_rastreio += [r for r in rastreio_count["Rastreio"] if r not in ordem_rastreio]

    fig = px.bar(
        rastreio_count,
        x="Rastreio",
        y="Quantidade",
        text="Quantidade",
        category_orders={"Rastreio": ordem_rastreio},
        title="Ações por Rastreio",
    )
    fig.update_traces(textposition="outside", marker_color="#3B82F6")
    fig.update_layout(showlegend=False)

    st.plotly_chart(fig, use_container_width=True)


# __________________ Ações por Parada (aba) ______________

with tab_paradas:
    st.subheader("Ações por Parada")

    if COL_ID_ANALISE not in acoes_filtradas.columns:
        st.warning(f"A coluna '{COL_ID_ANALISE}' não foi encontrada na planilha de Ações.")
    else:
        try:
            linhas_paradas = carregar_paradas()
        except Exception as erro:
            st.error(f"Não foi possível carregar a planilha de paradas: {erro}")
            linhas_paradas = None

        if linhas_paradas is not None:
            paradas_tab = carregar_resumo_paradas()
            id_para_raiz = dict(zip(linhas_paradas["ID_LINHA"], linhas_paradas["PARADA_ID"]))
            acoes_ref = acoes_filtradas
            vinculos, ids_invalidos = montar_vinculos(acoes_ref, id_para_raiz)
            horas_parada = paradas_tab.set_index("PARADA_ID")["DURACAO_H"]
            paradas_por_acao = vinculos.groupby("IDX_ACAO")["PARADA_ID"].apply(list)

            st.caption(
                "As ações são ligadas às paradas pelos IDs da coluna ID_ANÁLISE (relação N para N). "
                "Paradas que atravessam a meia-noite contam como uma só. "
                "Os filtros do topo da página também valem aqui."
            )

            if vinculos.empty:
                st.info("Nenhuma ação com ID_ANÁLISE válido no filtro selecionado.")
            else:
                # ---------------- Consulta por Equipamento / Localização / Falha ----------------
                visao = st.radio(
                    "Consultar por",
                    ["Equipamento", "Localização", "Falha"],
                    horizontal=True,
                    key="visao_pp",
                )
                campo = {"Equipamento": "EQUIPAMENTO", "Localização": "LOCALIZACAO", "Falha": "FALHA"}[visao]
                tabela = agrupar_por(campo, paradas_tab, vinculos, acoes_ref)

                cb1, cb2 = st.columns([3, 2])
                busca = cb1.text_input(f"Buscar {visao.lower()}", key=f"busca_{campo}_pp")
                so_com_acoes = cb2.checkbox(
                    "Mostrar só com ações vinculadas", value=True, key=f"so_acoes_{campo}_pp"
                )

                visiveis = tabela
                if so_com_acoes:
                    visiveis = visiveis[visiveis["Acoes"] > 0]
                if busca.strip():
                    termo = normalizar_texto(busca)
                    visiveis = visiveis[
                        visiveis[campo].map(normalizar_texto).str.contains(termo, regex=False)
                    ]
                visiveis = visiveis.reset_index(drop=True)

                if visiveis.empty:
                    st.info(f"Nenhum(a) {visao.lower()} encontrado(a).")
                else:
                    st.markdown(f"**Selecione um(a) {visao.lower()}** (clique na linha) para ver as ações vinculadas:")
                    exibicao = visiveis[
                        [campo, "Paradas", "Horas", "Ultima", "Acoes", "Em_Aberto", "Atrasadas", "Concluidas"]
                    ].rename(columns={
                        campo: visao,
                        "Horas": "Horas paradas",
                        "Ultima": "Última parada",
                        "Acoes": "Ações",
                        "Em_Aberto": "Em aberto",
                        "Concluidas": "Concluídas",
                    })
                    config_colunas = {
                        visao: st.column_config.TextColumn(width="large"),
                        "Última parada": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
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
                            key=f"tabela_{campo}_pp",
                        )
                        if evento.selection.rows:
                            linha_escolhida = evento.selection.rows[0]
                    except TypeError:
                        # Versões antigas do Streamlit (sem seleção em tabela): usa lista suspensa
                        st.dataframe(exibicao, hide_index=True, height=350, column_config=config_colunas)
                        linha_escolhida = st.selectbox(
                            visao,
                            [None] + list(range(len(visiveis))),
                            format_func=lambda i: "Selecione..." if i is None else str(visiveis.loc[i, campo])[:120],
                            key=f"select_{campo}_pp",
                        )

                    # ---------------- Painel do item selecionado ----------------
                    if linha_escolhida is None or linha_escolhida >= len(visiveis):
                        st.info(f"Selecione um(a) {visao.lower()} na tabela para abrir o painel de ações.")
                    else:
                        item = visiveis.iloc[linha_escolhida]
                        paradas_g = paradas_tab[paradas_tab[campo] == item[campo]]
                        vinc_g = vinculos[vinculos["PARADA_ID"].isin(paradas_g["PARADA_ID"])]
                        acoes_g = acoes_ref.loc[vinc_g["IDX_ACAO"].unique()].sort_values("DATA_PRAZO")

                        with st.container(border=True):
                            st.markdown(f"### 🔧 {item[campo]}")
                            st.caption(visao)

                            pc1, pc2, pc3, pc4 = st.columns(4)
                            pc1.metric("Paradas", int(item["Paradas"]))
                            pc2.metric("Horas paradas", f"{item['Horas']:.1f} h")
                            pc3.metric("Ações vinculadas", int(item["Acoes"]))
                            pc4.metric("Em aberto / Atrasadas", f"{int(item['Em_Aberto'])} / {int(item['Atrasadas'])}")

                            aba_acoes, aba_paradas = st.tabs(["Ações vinculadas", "Paradas"])

                            with aba_acoes:
                                if acoes_g.empty:
                                    st.info("Nenhuma ação vinculada às paradas deste item.")

                                # Ordem por status (sem títulos); status fora da lista vão para o fim
                                ordem_status = ORDEM_STATUS + [
                                    s for s in acoes_g["STATUS"].unique() if s not in ORDEM_STATUS
                                ]
                                grupos = []
                                for status in ordem_status:
                                    grupo = acoes_g[acoes_g["STATUS"] == status]
                                    if grupo.empty:
                                        continue
                                    if status == STATUS_CONCLUIDO:
                                        grupo = grupo.sort_values("DATA_FECHAMENTO", ascending=False)
                                    grupos.append(grupo)
                                acoes_ordenadas = pd.concat(grupos) if grupos else acoes_g

                                for idx, acao in acoes_ordenadas.iterrows():
                                    mostrar_acao(acao, paradas_por_acao.get(idx, []))

                            with aba_paradas:
                                acoes_por_parada = vinculos.groupby("PARADA_ID")["IDX_ACAO"].nunique()
                                detalhe_paradas = (
                                    paradas_g.assign(
                                        Acoes=paradas_g["PARADA_ID"].map(acoes_por_parada).fillna(0).astype(int)
                                    )[["PARADA_ID", "INICIO", "FIM", "DURACAO_H", "LOCALIZACAO",
                                       "EQUIPAMENTO", "DESCRICAO", "Acoes"]]
                                    .rename(columns={
                                        "PARADA_ID": "ID",
                                        "INICIO": "Início",
                                        "FIM": "Fim",
                                        "DURACAO_H": "Duração (h)",
                                        "LOCALIZACAO": "Localização",
                                        "EQUIPAMENTO": "Equipamento",
                                        "DESCRICAO": "Descrição da Ocorrência",
                                        "Acoes": "Ações",
                                    })
                                )
                                st.dataframe(
                                    detalhe_paradas,
                                    hide_index=True,
                                    height=300,
                                    column_config={
                                        "Início": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                                        "Fim": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                                        "Duração (h)": st.column_config.NumberColumn(format="%.2f"),
                                    },
                                )

                # ---------------- Visão gerencial ----------------
                st.divider()
                st.markdown("### Visão gerencial")

                por_acao_all = (
                    vinculos.assign(Horas=vinculos["PARADA_ID"].map(horas_parada))
                    .groupby("IDX_ACAO")
                    .agg(Paradas=("PARADA_ID", "nunique"), Horas=("Horas", "sum"))
                )
                acoes_vinc = acoes_ref.join(por_acao_all, how="inner")

                ids_paradas_cobertas = vinculos["PARADA_ID"].unique()
                horas_cobertas = float(horas_parada.reindex(ids_paradas_cobertas).sum())

                atrasadas_vinc = acoes_vinc[acoes_vinc["STATUS"] == "ATRASADO"].sort_values("Horas", ascending=False)
                qtd_abertas_vinc = int(acoes_vinc["STATUS"].isin(STATUS_ABERTOS).sum())
                qtd_atrasadas_vinc = len(atrasadas_vinc)

                ids_paradas_risco = vinculos[vinculos["IDX_ACAO"].isin(atrasadas_vinc.index)]["PARADA_ID"].unique()
                horas_risco = float(horas_parada.reindex(ids_paradas_risco).sum())
                pct_risco = horas_risco / horas_cobertas * 100 if horas_cobertas > 0 else 0

                tab_falha = tabela if campo == "FALHA" else agrupar_por("FALHA", paradas_tab, vinculos, acoes_ref)
                reincidentes = tab_falha[(tab_falha["Paradas"] >= 2) & (tab_falha["Em_Aberto"] > 0)]
                compartilhadas = acoes_vinc[acoes_vinc["Paradas"] > 1].sort_values(
                    ["Paradas", "Horas"], ascending=False
                )

                # 1) A mensagem principal, em uma frase
                if qtd_atrasadas_vinc > 0:
                    st.markdown(
                        f"#### 📌 {horas_risco:,.0f} h de parada ({pct_risco:.0f}%) dependem de ações atrasadas"
                        .replace(",", ".")
                    )
                elif qtd_abertas_vinc > 0:
                    st.markdown("#### 📌 Nenhuma ação atrasada: as ações em andamento estão dentro do prazo")
                else:
                    st.markdown("#### 📌 Todas as ações vinculadas às paradas estão concluídas")
                st.caption(
                    f"{len(acoes_vinc)} ações acompanham {len(ids_paradas_cobertas)} paradas "
                    f"({horas_cobertas:,.0f} h)".replace(",", ".")
                    + f" · {qtd_abertas_vinc} em aberto · {len(compartilhadas)} resolvem mais de uma parada."
                )

                # 2) Cards
                g1, g2, g3, g4 = st.columns(4)
                g1.metric("Horas de parada acompanhadas", f"{horas_cobertas:,.0f} h".replace(",", "."))
                g2.metric("Ações em aberto", qtd_abertas_vinc)
                g3.metric(
                    "Ações atrasadas",
                    qtd_atrasadas_vinc,
                    delta=f"{qtd_atrasadas_vinc / qtd_abertas_vinc * 100:.0f}% das abertas" if qtd_abertas_vinc else None,
                    delta_color="inverse",
                )
                g4.metric(
                    "Horas em risco",
                    f"{horas_risco:,.0f} h".replace(",", "."),
                    help="Horas das paradas que dependem de pelo menos uma ação atrasada.",
                )

                # 3) Gráfico: onde estão as horas e como está a resposta
                sem_info = (SEM_LOCALIZACAO, SEM_EQUIPAMENTO)
                topo = tabela[(tabela["Acoes"] > 0) & (~tabela[campo].isin(sem_info))].head(10).copy()
                qtd_sem_info = int(
                    tabela[(tabela["Acoes"] > 0) & (tabela[campo].isin(sem_info))]["Paradas"].sum()
                )
                if topo.empty:
                    st.caption(f"Nenhum(a) {visao.lower()} informado(a) nas paradas com ação vinculada.")
                else:
                    def situacao_acoes(linha):
                        if linha["Atrasadas"] > 0:
                            return "Tem ação atrasada"
                        if linha["Em_Aberto"] > 0:
                            return "Ações em andamento"
                        return "Todas concluídas"

                    topo["Situação"] = topo.apply(situacao_acoes, axis=1)
                    topo["Rótulo"] = topo[campo].map(lambda t: truncar_texto(t, 55))
                    ordem_y = topo["Rótulo"].tolist()

                    lider = topo.iloc[0]
                    st.markdown(
                        f"**{truncar_texto(lider[campo], 90)}** é o(a) {visao.lower()} com mais horas paradas "
                        f"entre os que têm ação vinculada ({lider['Horas']:.0f} h)."
                    )

                    fig = px.bar(
                        topo,
                        y="Rótulo",
                        x="Horas",
                        orientation="h",
                        color="Situação",
                        color_discrete_map={
                            "Tem ação atrasada": CORES_STATUS["ATRASADO"],
                            "Ações em andamento": CORES_STATUS["NO PRAZO"],
                            "Todas concluídas": CORES_STATUS["CONCLUÍDO"],
                        },
                        category_orders={
                            "Rótulo": ordem_y,
                            "Situação": ["Tem ação atrasada", "Ações em andamento", "Todas concluídas"],
                        },
                        hover_name=campo,
                        hover_data={"Rótulo": False, "Paradas": True, "Acoes": True, "Atrasadas": True},
                        title=f"Top 10 por {visao.lower()}: horas paradas e situação das ações",
                        labels={"Horas": "Horas paradas", "Rótulo": visao, "Acoes": "Ações"},
                    )
                    fig.update_yaxes(autorange="reversed", title=None)
                    fig.update_xaxes(title="Horas paradas")
                    fig.update_traces(texttemplate="%{x:.0f} h", textposition="outside", cliponaxis=False)
                    fig.update_layout(
                        legend_title_text="",
                        legend=dict(orientation="h", y=-0.2),
                        height=max(380, 42 * len(topo) + 160),
                    )
                    st.plotly_chart(fig, use_container_width=True)
                    if qtd_sem_info:
                        st.caption(
                            f"{qtd_sem_info} parada(s) sem {visao.lower()} informado(a) ficam fora do gráfico."
                        )

                # 4) O que fazer: três destaques
                st.markdown("#### 🎯 Onde agir primeiro")
                d1, d2, d3 = st.columns(3)

                with d1:
                    with st.container(border=True):
                        st.markdown("**🔴 Ação atrasada de maior impacto**")
                        if atrasadas_vinc.empty:
                            st.caption("Nenhuma ação atrasada vinculada.")
                        else:
                            a = atrasadas_vinc.iloc[0]
                            st.write(truncar_texto(a["AÇÃO"], 140))
                            dias = f"{int(a['DIAS_EM_ATRASO'])} dias de atraso · " if pd.notna(a["DIAS_EM_ATRASO"]) else ""
                            st.caption(
                                f"{a['EXECUTANTE_N']} · {dias}resolve {int(a['Paradas'])} parada(s), {a['Horas']:.0f} h"
                            )

                with d2:
                    with st.container(border=True):
                        st.markdown("**🔁 Falha que se repete e segue aberta**")
                        if reincidentes.empty:
                            st.caption("Nenhuma falha com 2 ou mais paradas e ações em aberto.")
                        else:
                            f = reincidentes.iloc[0]
                            st.write(truncar_texto(f["FALHA"], 140))
                            st.caption(
                                f"{int(f['Paradas'])} paradas · {f['Horas']:.0f} h · "
                                f"{int(f['Em_Aberto'])} ação(ões) em aberto ({int(f['Atrasadas'])} atrasada(s))"
                            )

                with d3:
                    with st.container(border=True):
                        st.markdown("**🔗 Ação que resolve mais paradas**")
                        if compartilhadas.empty:
                            st.caption("Nenhuma ação vinculada a mais de uma parada.")
                        else:
                            c = compartilhadas.iloc[0]
                            st.write(truncar_texto(c["AÇÃO"], 140))
                            st.caption(
                                f"{c['STATUS'].capitalize()} · resolve {int(c['Paradas'])} paradas ({c['Horas']:.0f} h)"
                            )

                # 5) Detalhes, escondidos
                with st.expander("Ver detalhes: ações atrasadas de maior impacto"):
                    if atrasadas_vinc.empty:
                        st.caption("Nenhuma ação atrasada vinculada.")
                    else:
                        st.dataframe(
                            atrasadas_vinc.head(15)[
                                ["ID", "AÇÃO", "EXECUTANTE_N", "DATA_PRAZO", "DIAS_EM_ATRASO", "Paradas", "Horas"]
                            ].rename(columns={
                                "EXECUTANTE_N": "EXECUTANTE",
                                "DATA_PRAZO": "PRAZO",
                                "DIAS_EM_ATRASO": "DIAS EM ATRASO",
                                "Horas": "HORAS PARADAS",
                            }),
                            hide_index=True,
                            column_config={
                                "AÇÃO": st.column_config.TextColumn(width="large"),
                                "PRAZO": st.column_config.DateColumn(format="DD/MM/YYYY"),
                                "HORAS PARADAS": st.column_config.NumberColumn(format="%.1f"),
                            },
                        )

                with st.expander("Ver detalhes: falhas que se repetem e ainda têm ações em aberto"):
                    if reincidentes.empty:
                        st.caption("Nenhuma falha com 2 ou mais paradas e ações em aberto.")
                    else:
                        st.dataframe(
                            reincidentes[["FALHA", "Paradas", "Horas", "Em_Aberto", "Atrasadas", "Acoes"]].rename(columns={
                                "FALHA": "Falha", "Horas": "Horas paradas", "Em_Aberto": "Em aberto", "Acoes": "Ações",
                            }),
                            hide_index=True,
                            height=300,
                            column_config={"Falha": st.column_config.TextColumn(width="large")},
                        )

                with st.expander("Ver detalhes: ações que resolvem mais de uma parada"):
                    if compartilhadas.empty:
                        st.caption("Nenhuma ação vinculada a mais de uma parada.")
                    else:
                        st.dataframe(
                            compartilhadas.head(15)[["ID", "AÇÃO", "STATUS", "EXECUTANTE_N", "Paradas", "Horas"]].rename(
                                columns={"EXECUTANTE_N": "EXECUTANTE", "Horas": "HORAS PARADAS"}
                            ),
                            hide_index=True,
                            column_config={"AÇÃO": st.column_config.TextColumn(width="large")},
                        )

            # ---------------- Qualidade dos dados ----------------
            with st.expander("Qualidade dos dados (conferência dos IDs)"):
                consolidadas = len(linhas_paradas) - len(paradas_tab)
                st.caption(
                    f"{consolidadas} linha(s) de continuação (parada que atravessou a meia-noite) "
                    "foram unidas à parada original."
                )

                st.markdown("**IDs citados nas ações que não existem em Paradas**")
                if ids_invalidos.empty:
                    st.caption("Nenhum.")
                else:
                    st.dataframe(ids_invalidos, hide_index=True, height=250)

                st.markdown(f"**Ações sem {COL_ID_ANALISE}**")
                sem_id = acoes_ref[acoes_ref[COL_ID_ANALISE].map(lambda v: len(parse_ids(v)) == 0)]
                st.caption(f"{len(sem_id)} de {len(acoes_ref)} ações no filtro atual.")
                if not sem_id.empty:
                    st.dataframe(
                        sem_id[["ID", "ORIGEM_N", "AÇÃO", "STATUS"]].rename(columns={"ORIGEM_N": "ORIGEM"}),
                        hide_index=True,
                        height=250,
                    )

                st.markdown("**IDs repetidos na planilha de paradas** (paradas diferentes com o mesmo início)")
                repetidos = linhas_paradas[linhas_paradas.duplicated("ID_LINHA", keep=False)]
                if repetidos.empty:
                    st.caption("Nenhum.")
                else:
                    st.dataframe(
                        repetidos.sort_values("ID_LINHA")[["ID_LINHA", COL_LOC, COL_EQUIP, COL_DESC_PARADA]],
                        hide_index=True,
                        height=250,
                    )

            # ---------------- Dados brutos: relação Ações x Paradas ----------------
            with st.expander("Dados brutos: relação Ações x Paradas"):
                st.caption(
                    "Uma linha por par (ação, parada): as colunas da ação vêm da planilha Acoes e as da "
                    "parada, de Paradas_25_26. Uma ação ligada a várias paradas aparece em várias linhas."
                )
                incluir_sem_vinculo = st.checkbox(
                    "Incluir ações sem parada vinculada", value=False, key="incluir_sem_vinculo_pp"
                )

                colunas_acao = [
                    "ID", COL_ID_ANALISE, "ORIGEM_N", "AÇÃO", "EXECUTANTE_N", "FLUXO_N",
                    "DATA_ABERTURA", "DATA_PRAZO", "DATA_FECHAMENTO", "STATUS", "DIAS_EM_ATRASO", "ANDAMENTO",
                ]
                acoes_rel = acoes_ref[[c for c in colunas_acao if c in acoes_ref.columns]].rename(columns={
                    "ID": "ID_AÇÃO",
                    "ORIGEM_N": "ORIGEM",
                    "EXECUTANTE_N": "EXECUTANTE",
                    "FLUXO_N": "FLUXO",
                    "DATA_ABERTURA": "ABERTURA",
                    "DATA_PRAZO": "PRAZO",
                    "DATA_FECHAMENTO": "FECHAMENTO",
                })
                paradas_rel = paradas_tab.rename(columns={
                    "PARADA_ID": "ID_PARADA",
                    "INICIO": "INÍCIO DA PARADA",
                    "FIM": "FIM DA PARADA",
                    "DURACAO_H": "DURAÇÃO (h)",
                    "AREA": "ÁREA / SETOR",
                    "TIPO": "TIPO DE PARADA",
                    "LOCALIZACAO": "LOCALIZAÇÃO",
                    "DESCRICAO": "DESCRIÇÃO DA PARADA",
                })[[
                    "ID_PARADA", "INÍCIO DA PARADA", "FIM DA PARADA", "DURAÇÃO (h)", "ÁREA / SETOR",
                    "TIPO DE PARADA", "LOCALIZAÇÃO", "EQUIPAMENTO", "DESCRIÇÃO DA PARADA",
                ]]

                relacao = (
                    acoes_rel.merge(
                        vinculos.rename(columns={"PARADA_ID": "ID_PARADA"}),
                        left_index=True,
                        right_on="IDX_ACAO",
                        how="left" if incluir_sem_vinculo else "inner",
                    )
                    .merge(paradas_rel, on="ID_PARADA", how="left")
                    .drop(columns="IDX_ACAO")
                    .sort_values(["ID_AÇÃO", "INÍCIO DA PARADA"], ascending=[True, False])
                    .reset_index(drop=True)
                )
                relacao["ID_AÇÃO"] = pd.to_numeric(relacao["ID_AÇÃO"], errors="coerce").astype("Int64")

                st.caption(
                    f"{len(relacao)} linha(s) · {relacao['ID_AÇÃO'].nunique()} ação(ões) · "
                    f"{relacao['ID_PARADA'].nunique()} parada(s)"
                )
                st.dataframe(
                    relacao,
                    height=400,
                    hide_index=True,
                    column_config={
                        "ABERTURA": st.column_config.DateColumn(format="DD/MM/YYYY"),
                        "PRAZO": st.column_config.DateColumn(format="DD/MM/YYYY"),
                        "FECHAMENTO": st.column_config.DateColumn(format="DD/MM/YYYY"),
                        "INÍCIO DA PARADA": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                        "FIM DA PARADA": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
                        "DURAÇÃO (h)": st.column_config.NumberColumn(format="%.2f"),
                    },
                )

                relacao_csv = relacao.copy()
                for coluna in ("ABERTURA", "PRAZO", "FECHAMENTO"):
                    relacao_csv[coluna] = relacao_csv[coluna].dt.strftime("%d/%m/%Y")
                for coluna in ("INÍCIO DA PARADA", "FIM DA PARADA"):
                    relacao_csv[coluna] = relacao_csv[coluna].dt.strftime("%d/%m/%Y %H:%M")

                st.download_button(
                    "Baixar relação Ações x Paradas (CSV)",
                    data=relacao_csv.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                    file_name="relacao_acoes_paradas.csv",
                    mime="text/csv",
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
        if COL_ID_ANALISE in acoes_filtradas.columns:
            colunas_detalhe.insert(1, COL_ID_ANALISE)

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
