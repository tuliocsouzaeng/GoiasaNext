"""Gatilhos de análise de falha a partir das variáveis do GPI."""
import json
import numbers
import os
import re

import gspread
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# _________________________ Checa se login foi feito ______________________________
if not st.session_state.get("authenticated", False):
    st.warning("Você precisa fazer login para acessar esta página.")
    st.switch_page("index.py")


# _________________________ Parâmetros do gatilho em janela móvel ______________________________
# substitui as regras "mediana" da aba Regra; as regras "leitura" seguem como cadastradas
JANELA_DIAS = 7               # dias operacionais (moagem positiva)
LIMITE_JUSTIFICATIVA = 0.10   # percentual fora ACIMA disto abre evento
LIMITE_ANALISE = 0.30
LIMITE_CRONICO = 0.50
COBERTURA_MINIMA = 0.80       # fração dos dias da janela com leitura válida e limite vigente
ID_MOAGEM = 12777             # cana/hora efetiva: define o dia operacional
NIVEIS = {1: "justificativa", 2: "análise", 3: "desvio crônico"}


# _________________________ Importação dos Dados ______________________________
# "Dados" (exportação do GPI, 1ª aba) e "Cadastros_OEE" (abas Variavel, Limite, Regra)
@st.cache_resource
def get_gspread_client():
    creds = os.getenv("GOOGLE_REDE_CREDS")
    info = json.loads(creds) if isinstance(creds, str) else creds
    return gspread.service_account_from_dict(info)


def carregar_aba(planilha, aba=None):
    arq = get_gspread_client().open(planilha)
    ws = arq.worksheet(aba) if aba else arq.sheet1
    v = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    return pd.DataFrame(v[1:], columns=v[0])


PADRAO_GPI = re.compile(r"^\s*(?:\d{4}\s+)?(\d+)\s*-")  # código do GPI no cabeçalho


def carregar_dados(codigos, bloco=3000):
    """Lê "Dados" em blocos, só com as colunas do cadastro e sem linhas vazias."""
    ws = get_gspread_client().open("Dados").sheet1
    cab = ws.row_values(1)
    usar = [0, 1] + [i for i, c in enumerate(cab)
                     if i > 1 and (m := PADRAO_GPI.search(c)) and int(m.group(1)) in codigos]
    ultima_col = gspread.utils.rowcol_to_a1(1, len(cab)).rstrip("1")
    linhas = []
    for ini in range(2, ws.row_count + 1, bloco):
        fim = min(ini + bloco - 1, ws.row_count)
        for row in ws.get(f"A{ini}:{ultima_col}{fim}", value_render_option="UNFORMATTED_VALUE"):
            sel = [row[i] if i < len(row) else "" for i in usar]  # a API corta vazios no fim
            if any(v != "" for v in sel[2:]):
                linhas.append(sel)
    return pd.DataFrame(linhas, columns=[cab[i] for i in usar])


def _para_float(serie):
    """Aceita 0,42 / 0.42 / 1.234,5 e números já numéricos."""
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    s = serie.astype(str).str.strip()
    virg = s.str.contains(",", regex=False)
    s = s.where(~virg, s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    return pd.to_numeric(s, errors="coerce")


def _parse_data(serie):
    """Número de série do Sheets, AAAA-MM-DD ou DD/MM/AA(AA)."""
    def conv(x):
        if isinstance(x, numbers.Number):  # inclui inteiros do numpy
            return pd.to_datetime(x, unit="D", origin="1899-12-30", errors="coerce")
        x = str(x).strip()
        if re.match(r"\d{4}-", x):
            return pd.to_datetime(x, errors="coerce")
        fmt_ = "%d/%m/%y" if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2}", x) else "%d/%m/%Y"
        return pd.to_datetime(x, format=fmt_, errors="coerce")
    return pd.to_datetime(serie.map({x: conv(x) for x in serie.unique()})).dt.normalize()


def fmt(valor, casas=1):
    if valor is None or pd.isna(valor):
        return "-"
    return f"{valor:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def mostrar(fig, altura=380):
    fig.update_layout(separators=",.", height=altura, margin=dict(t=20, b=10, l=10, r=10), title=None,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0))
    try:
        st.plotly_chart(fig, width="stretch")
    except TypeError:
        st.plotly_chart(fig, use_container_width=True)


# _________________________ Motor de regras ______________________________
def para_longo(dados: pd.DataFrame) -> pd.DataFrame:
    col_data, col_bat = dados.columns[:2]
    partes = []
    for col in dados.columns[2:]:
        m = PADRAO_GPI.search(col)
        if not m:
            continue
        valor = _para_float(dados[col])
        tem = valor.notna()  # filtra antes de montar, para poupar memória
        partes.append(pd.DataFrame({
            "data": dados.loc[tem, col_data], "batelada": dados.loc[tem, col_bat],
            "id_gpi": int(m.group(1)), "valor": valor[tem]}))
    if not partes:
        return pd.DataFrame(columns=["data", "batelada", "id_gpi", "valor"])
    longo = pd.concat(partes, ignore_index=True)
    longo["batelada"] = _para_float(longo["batelada"])
    longo["data"] = _parse_data(longo["data"])
    return longo.dropna(subset=["data"]).sort_values(["id_gpi", "data", "batelada"])


def aplicar_limites(df: pd.DataFrame, lim: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    minimo = np.full(len(df), np.nan)
    maximo = np.full(len(df), np.nan)
    linhas_por_id = df.groupby("id_gpi").indices  # evita varrer a base a cada limite
    datas = df["data"].to_numpy()
    for r in lim.itertuples():
        idx = linhas_por_id.get(r.id_gpi)
        if idx is None or pd.isna(r.vigencia_inicio):
            continue
        m = datas[idx] >= r.vigencia_inicio.to_datetime64()
        if pd.notna(r.vigencia_fim):
            m &= datas[idx] <= r.vigencia_fim.to_datetime64()
        minimo[idx[m]] = r.minimo
        maximo[idx[m]] = r.maximo
    df["minimo"], df["maximo"] = minimo, maximo
    return df


def fora(valor, df):
    return (valor < df.minimo) | (valor > df.maximo)


def resumo_diario(leit: pd.DataFrame, lim: pd.DataFrame) -> pd.DataFrame:
    d = (leit.groupby(["id_gpi", "data"])["valor"]
         .agg(n="count", mediana="median", media="mean", desvio="std",
              minimo_lido="min", maximo_lido="max")
         .reset_index())
    return aplicar_limites(d, lim)


def eventos(serie: pd.DataFrame, n: int, por_dia: bool) -> list[dict]:
    """Sequências de n ou mais pontos fora. Dia sem dado quebra a sequência."""
    marca = serie["fora"].astype(bool)
    salto = serie["data"].diff().dt.days > 1
    grupo = (marca.ne(marca.shift()) | salto).cumsum()
    f = pd.DataFrame({"data": serie["data"], "g": grupo})[marca]
    if f.empty:
        return []
    r = f.groupby("g")["data"].agg(inicio="first", fim="last", duracao="size")
    r = r[r.duracao >= n]
    disparo = f[f.groupby("g").cumcount() == n - 1].set_index("g")["data"]
    ultimo = serie["data"].max()
    unidade = "dias" if por_dia else "leituras"
    return [{"inicio": e.inicio, "fim": e.fim, "disparo": disparo[e.Index],
             "duracao": e.duracao, "unidade_duracao": unidade,
             "situacao": "Aberto" if e.fim == ultimo else "Encerrado"}
            for e in r.itertuples()]


def janelas_moveis(leit, lim, ids) -> pd.DataFrame:
    """% de leituras fora na janela móvel, por variável, safra e dia operacional."""
    dias = pd.DatetimeIndex(np.sort(leit.loc[leit.id_gpi == ID_MOAGEM, "data"].unique()))
    x = aplicar_limites(leit.loc[leit.id_gpi.isin(ids), ["id_gpi", "data", "valor"]], lim)
    x = x[(x.minimo.notna() | x.maximo.notna()) & x.data.isin(dias)]
    if x.empty:
        return pd.DataFrame(columns=["id_gpi", "safra", "data", "pos", "pct", "valida"])
    cont = x.assign(fora=fora(x.valor, x)).groupby(["data", "id_gpi"])["fora"].agg(["size", "sum"])
    total = cont["size"].unstack(fill_value=0).reindex(dias, fill_value=0)
    ruins = cont["sum"].unstack(fill_value=0).reindex(dias, fill_value=0)
    minimo_dias = int(np.ceil(COBERTURA_MINIMA * JANELA_DIAS - 1e-9))
    partes = []
    for safra in dias.year.unique():  # a janela nunca mistura safras
        d = dias[dias.year == safra]
        t = total.loc[d]
        soma = t.rolling(JANELA_DIAS).sum()  # incompleta = NaN
        pct = ruins.loc[d].rolling(JANELA_DIAS).sum() / soma.where(soma > 0)
        valida = (t > 0).rolling(JANELA_DIAS).sum() >= minimo_dias
        partes.append(pd.DataFrame({
            "id_gpi": np.repeat(t.columns.to_numpy(), len(d)), "safra": safra,
            "data": np.tile(d.to_numpy(), t.shape[1]), "pos": np.tile(np.arange(len(d)), t.shape[1]),
            "pct": pct.to_numpy().ravel(order="F"), "valida": valida.to_numpy().ravel(order="F")}))
    return (pd.concat(partes, ignore_index=True)
            .sort_values(["id_gpi", "safra", "data"], ignore_index=True))


def consolidar(j: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Um evento ativo por variável: abre acima de 10%, só sobe de nível e encerra em <= 10%.

    Janelas inválidas são ignoradas (não abrem, não escalonam, não encerram).
    Devolve os eventos e o nível vigente em cada dia (0 = normal), para o calendário.
    """
    chave = ["id_gpi", "safra"]
    v = j[j.valida.astype(bool)].copy()
    v["nivel"] = sum((v.pct > lim_).astype(int)
                     for lim_ in (LIMITE_JUSTIFICATIVA, LIMITE_ANALISE, LIMITE_CRONICO))
    ativo = v.nivel > 0
    v["g"] = (ativo.ne(ativo.shift()) | v.id_gpi.ne(v.id_gpi.shift())
              | v.safra.ne(v.safra.shift())).cumsum()
    # próxima janela válida: depois da última ativa do grupo, é a que encerra
    prox = v.groupby(chave)[["data", "pos"]].shift(-1)
    v["data_prox"], v["pos_prox"] = prox["data"], prox["pos"]

    a = v[ativo]
    r = a.groupby("g").agg(id_gpi=("id_gpi", "first"), disparo=("data", "first"),
                           pos_ini=("pos", "first"), maior=("nivel", "max"))
    ult = a.drop_duplicates("g", keep="last").set_index("g")
    encerrado = ult.data_prox.notna()
    r["inicio"] = r.disparo
    r["fim"] = ult.data_prox.where(encerrado, ult.data)
    r["duracao"] = (ult.pos_prox.where(encerrado, ult.pos) - r.pos_ini + 1).astype(int)
    r["unidade_duracao"] = "dias operacionais"
    r["situacao"] = np.where(encerrado, "Encerrado", "Aberto")
    r["nivel"] = r.maior.map(NIVEIS)

    estado = j[["id_gpi", "safra", "data", "valida"]].copy()
    estado["nivel"] = v.groupby("g").nivel.cummax()
    estado["nivel"] = estado.groupby(chave).nivel.ffill()
    estado = estado[estado.valida.astype(bool) | (estado.nivel > 0)]
    cols = ["id_gpi", "nivel", "inicio", "fim", "disparo", "duracao", "unidade_duracao", "situacao"]
    return r[cols].reset_index(drop=True), estado[["id_gpi", "data", "nivel"]]


def calcular_eventos(leit, diario, lim, regras, var) -> tuple[pd.DataFrame, pd.DataFrame]:
    linhas = []
    leituras = dict(tuple(leit.groupby("id_gpi")))
    for r in regras[regras.agregacao == "leitura"].itertuples():
        s = aplicar_limites(leituras.get(r.id_gpi, leit.iloc[:0]), lim)
        s["fora"] = fora(s.valor, s)
        if s.empty:
            continue
        for e in eventos(s, int(r.n_consecutivos), False):
            linhas.append({"id_gpi": r.id_gpi, "nivel": r.nivel,
                           "regra": r.agregacao, **e})
    ids_janela = regras.loc[regras.agregacao == "mediana", "id_gpi"].unique()
    ev_janela, estado = consolidar(janelas_moveis(leit, lim, ids_janela))
    ev_janela["regra"] = f"janela de {JANELA_DIAS} dias"
    partes = [p for p in (pd.DataFrame(linhas), ev_janela) if not p.empty]
    if not partes:
        return pd.DataFrame(), estado
    ev = pd.concat(partes, ignore_index=True)
    return ev.merge(var[["id_gpi", "nome"]], on="id_gpi").sort_values(
        "disparo", ascending=False), estado


# _________________________ Dados (processados uma vez e guardados em cache) ______________
@st.cache_data(ttl=1800, max_entries=1, show_spinner="Carregando dados do GPI...")
def preparar():
    var = carregar_aba("Cadastros_OEE", "Variavel").copy()
    lim = carregar_aba("Cadastros_OEE", "Limite").copy()
    regras = carregar_aba("Cadastros_OEE", "Regra").copy()

    var["id_gpi"] = _para_float(var["id_gpi"])
    for c in ["id_gpi", "minimo", "maximo"]:
        lim[c] = _para_float(lim[c])
    for c in ["vigencia_inicio", "vigencia_fim"]:
        lim[c] = _parse_data(lim[c])
    for c in ["id_gpi", "n_consecutivos"]:
        regras[c] = _para_float(regras[c])
    regras = regras[regras["ativo"].astype(str).str.strip().str.lower() == "sim"]

    unidades = {g: str(u).strip() for g, u in zip(var.id_gpi, var.unidade)
                if pd.notna(u) and str(u).strip()}

    codigos = tuple(sorted(int(i) for i in var.id_gpi.dropna()))
    leit = para_longo(carregar_dados(codigos))
    leit = leit[leit.id_gpi.isin(var.id_gpi)]
    negativos = leit[leit.valor < 0]
    leit = leit[leit.valor >= 0]
    # moagem zero é parada (conta na Disponibilidade), não perda de Desempenho
    leit = leit[~((leit.id_gpi == 12777) & (leit.valor == 0))]
    return var, lim, regras, unidades, leit, negativos


@st.cache_data(ttl=1800, max_entries=2, show_spinner="Calculando eventos...")
def calcular(produto):
    var, lim, regras, _, leit, _ = preparar()
    lim = lim[lim["produto"].isin(["ambos", produto])]
    diario = resumo_diario(leit, lim)
    ev, estado = calcular_eventos(leit, diario, lim, regras, var)
    return lim, diario, ev, estado


var, lim, regras, unidades, leit, negativos = preparar()

# _________________________ Cabeçalho e filtros ______________________________
st.markdown("""
<style>
[data-testid="stMetricValue"] { font-size: 2.2rem; font-weight: 700; }
.contexto { opacity: 0.65; font-size: 0.9rem; margin-bottom: 0.6rem; }
</style>
""", unsafe_allow_html=True)
st.title("Gatilhos de Análise de Falha")
contexto_ph = st.empty()
if st.button("Atualizar dados", help="Relê as planilhas. Sem isso, os dados são relidos a cada 30 min."):
    preparar.clear()
    calcular.clear()
    st.rerun()

if leit.empty:
    st.info("Nenhuma variável do cadastro foi encontrada nos dados.")
    st.stop()

data_min, data_max = leit.data.min().date(), leit.data.max().date()
with st.expander("Filtros"):
    safras = st.multiselect("Safra", sorted({f"Safra {d.year % 100:02d}" for d in leit.data}))
    produto = st.selectbox("Produto (limites)", ["Convencional", "Orgânico"])
    periodo = st.date_input("Período", value=(data_min, data_max), min_value=data_min,
                            max_value=data_max, format="DD/MM/YYYY")
    nomes_var = var.dropna(subset=["id_gpi"]).set_index("id_gpi").nome.to_dict()
    sel_vars = st.multiselect(
        "Variável (nome ou ID GPI)", sorted(nomes_var, key=nomes_var.get),
        format_func=lambda i: f"{int(i)} - {nomes_var[i]}",
        help="Filtra o gráfico, os eventos e o calendário. Vazio = todas.")
p0, p1 = map(pd.Timestamp, periodo if len(periodo) == 2 else (data_min, data_max))
contexto_ph.markdown(
    f'<div class="contexto">{", ".join(safras) or "todas as safras"} · {produto.lower()} · '
    f'{p0:%d/%m/%Y} a {p1:%d/%m/%Y}</div>', unsafe_allow_html=True)

# os eventos são calculados sobre a base completa e só depois filtrados
lim, diario, ev, estado = calcular(produto.lower())


def recortar(t, col):
    t = t[t[col].between(p0, p1)]
    if safras:
        t = t[t[col].map(lambda d: f"Safra {d.year % 100:02d}").isin(safras)]
    return t


if not ev.empty:
    ev = recortar(ev, "disparo")
    if sel_vars:
        ev = ev[ev.id_gpi.isin(sel_vars)]

# _________________________ Cards ______________________________
h1, h2, h3 = st.columns(3)
with h1:
    with st.container(border=True):
        st.metric("Eventos disparados", len(ev))
        with st.popover("ⓘ"):
            st.write("""
            Conforme a aba **Regra**:

            - **mediana** (agora janela de 7 dias): % das leituras fora do limite nos últimos 7 dias
              operacionais. Até 10%: normal; acima de 10%: justificativa;
              acima de 30%: análise de falha; acima de 50%: desvio crônico;
            - **leitura**: N leituras seguidas fora.

            Na janela, há um só evento por variável até voltar a 10% ou menos, e ele mantém o maior
            nível atingido. A janela exige leitura em pelo menos 6 dos 7 dias.

            O evento é datado pelo dia em que a regra disparou.
            """)
with h2:
    with st.container(border=True):
        st.metric("Abertos no último dado", 0 if ev.empty else int((ev.situacao == "Aberto").sum()))
        with st.popover("ⓘ"):
            st.write("""
            Na janela de 7 dias: eventos ainda não encerrados por uma janela válida com 10% ou menos.
            Nas regras por leitura: a sequência fora continua no **último dia com dado** da variável.

            Só entram os eventos que dispararam dentro do período e da safra filtrados.
            "Aberto" não indica se a análise foi feita.
            """)
with h3:
    with st.container(border=True):
        st.metric("Variáveis com evento", 0 if ev.empty else ev.id_gpi.nunique())
        with st.popover("ⓘ"):
            st.write("""
            Quantidade de variáveis diferentes com **pelo menos um evento** no período e na safra filtrados.

            Uma variável com vários eventos conta uma vez só.
            """)

st.markdown("##### Eventos por classe")
niveis_ev = pd.Series(dtype=str) if ev.empty else ev.nivel.astype(str).str.strip().str.lower()
classes = {"justificativa": "Justificativa", "análise": "Análise de falha",
           "desvio crônico": "Desvio crônico"}
for col, (chave, rotulo) in zip(st.columns(len(classes)), classes.items()):
    with col:
        with st.container(border=True):
            st.metric(rotulo, int((niveis_ev == chave).sum()))
st.caption("Cada evento conta uma vez, na classe mais alta que atingiu.")
outros = niveis_ev[~niveis_ev.isin(classes)].value_counts()
if not outros.empty:
    st.caption("Outras classes (aba Regra): " + ", ".join(f"{k}: {v}" for k, v in outros.items()))

# _________________________ Aprofundar ______________________________
visao = st.radio("Visão", ["Eventos", "Variável", "Detalhes técnicos"], horizontal=True,
                 label_visibility="collapsed")

if visao == "Eventos":
    st.markdown("##### Leituras fora da meta por variável")
    base = recortar(leit, "data")
    if sel_vars:
        base = base[base.id_gpi.isin(sel_vars)]
    base = aplicar_limites(base, lim)
    base = base[base.minimo.notna() | base.maximo.notna()]

    if base.empty:
        st.info("Sem leituras com limite cadastrado para os filtros selecionados.")
    else:
        resumo = (base.assign(fora=fora(base.valor, base))
                  .groupby("id_gpi")["fora"].agg(["sum", "size"]))
        resumo["pct"] = resumo["sum"] / resumo["size"] * 100
        resumo["nome"] = resumo.index.map(nomes_var)
        resumo = resumo.sort_values(["pct", "sum"])

        total = len(resumo)
        if total > 1:
            n_top = st.slider("Variáveis no gráfico (maior % fora primeiro)",
                              1, total, min(10, total))
            resumo = resumo.tail(n_top)  # ordem crescente: o fim são as piores

        fig = go.Figure(go.Bar(
            x=resumo.pct, y=resumo.nome, orientation="h",
            text=[f"{fmt(v)}%" for v in resumo.pct],
            textposition="outside", textfont_size=14, cliponaxis=False,
            customdata=resumo[["sum", "size"]].to_numpy(),
            hovertemplate="%{y}<br>%{x:.1f}% fora<br>"
                          "%{customdata[0]} de %{customdata[1]} leituras<extra></extra>"))
        fig.update_xaxes(title_text="Leituras fora da meta (%)", range=[0, 115])
        fig.update_yaxes(type="category", tickfont_size=13, dtick=1, automargin=True)
        mostrar(fig, max(300, 80 + 32 * len(resumo)))  # cresce com o nº de variáveis
        st.caption("Considera apenas leituras com limite cadastrado.")

    if ev.empty:
        st.info("Nenhum evento para os filtros selecionados.")
    else:
        with st.expander("Lista de eventos"):
            st.dataframe(
                ev[["disparo", "nome", "nivel", "regra", "inicio", "fim",
                    "duracao", "unidade_duracao", "situacao"]],
                hide_index=True,
                column_config={c: st.column_config.DateColumn(format="DD/MM/YYYY")
                               for c in ["disparo", "inicio", "fim"]})

    st.markdown("##### Calendário: situação por dia")
    por_leitura = regras[regras.agregacao == "leitura"].id_gpi
    c = diario[diario.id_gpi.isin(por_leitura)]
    c = c[c.minimo.notna() | c.maximo.notna()]
    # regras por leitura: extremos do dia (0 = dentro, 3 = fora); janela: nível do evento no dia
    c = pd.concat([
        c[["id_gpi", "data"]].assign(
            nivel=np.where((c.minimo_lido < c.minimo) | (c.maximo_lido > c.maximo), 3, 0),
            texto=np.where((c.minimo_lido < c.minimo) | (c.maximo_lido > c.maximo), "fora do limite", "dentro")),
        estado.assign(texto=estado.nivel.map({0: "normal", **NIVEIS})),
    ], ignore_index=True)
    c = recortar(c, "data")
    if sel_vars:
        c = c[c.id_gpi.isin(sel_vars)]
    if not c.empty:
        c = c.assign(nome=c.id_gpi.map(var.set_index("id_gpi").nome))
        datas = pd.date_range(c.data.min(), c.data.max())
        m = c.pivot_table(index="nome", columns="data", values="nivel", aggfunc="max")
        m = m.astype(float).reindex(columns=datas)
        textos = c.pivot_table(index="nome", columns="data", values="texto", aggfunc="first")
        textos = textos.reindex(index=m.index, columns=datas).fillna("")
        cores = ["#00CC96", "#FECB52", "#FFA15A", "#EF553B"]
        fig = go.Figure(go.Heatmap(
            z=m.values, x=m.columns, y=m.index, zmin=-0.5, zmax=3.5, showscale=False, ygap=2,
            colorscale=[[p / 4, cor] for i, cor in enumerate(cores) for p in (i, i + 1)],
            customdata=textos.values,
            hovertemplate="%{y}<br>%{x|%d/%m/%Y}<br>%{customdata}<extra></extra>"))
        mostrar(fig, 80 + 35 * len(m))
        st.caption("Verde: normal. Amarelo: justificativa. Laranja: análise de falha. Vermelho: desvio crônico "
                   "(nas regras por leitura, vermelho = fora do limite). Em branco: sem avaliação.")

# fragmento: trocar de variável redesenha só este trecho
@getattr(st, "fragment", lambda f: f)
def visao_variavel():
    nomes = var[var.id_gpi.isin(leit.id_gpi)].set_index("id_gpi").nome.to_dict()
    gpi = st.selectbox("Variável", list(nomes), format_func=lambda i: f"{int(i)} - {nomes[i]}")
    unid = unidades.get(gpi, "")
    sufixo = f" ({unid})" if unid else ""
    st.caption(f"Unidade de medida: {unid or 'não cadastrada'} · Código GPI: {int(gpi)}")
    r = recortar(aplicar_limites(leit[leit.id_gpi == gpi], lim), "data")
    x = r.valor
    com_lim = r[r.minimo.notna() | r.maximo.notna()]
    p_fora = fora(com_lim.valor, com_lim).mean() * 100 if len(com_lim) else float("nan")
    for col, rotulo, valor, casas in zip(
            st.columns(5), [f"Mediana{sufixo}", f"Média{sufixo}", f"Desvio padrão{sufixo}", "Leituras", "Fora do limite (%)"],
            [x.median(), x.mean(), x.std(), len(x), p_fora], [3, 3, 3, 0, 1]):
        col.metric(rotulo, fmt(valor, casas))
    if r.empty:
        st.info("Sem dados para os filtros selecionados.")
    else:
        corte = x.quantile(0.99)
        acima = int((x > corte).sum())

        st.markdown("##### Distribuição das leituras")
        fig = go.Figure(go.Histogram(x=x[x <= corte], nbinsx=40, showlegend=False))
        linhas = [("Média", x.mean(), "#FFA15A", "dash"), ("Mediana", x.median(), "#00CC96", "dot")]
        # linha de limite só quando é o mesmo em todo o período
        for col, nome in [("minimo", "Limite mínimo"), ("maximo", "Limite máximo")]:
            unicos = com_lim[col].dropna().unique()
            if len(unicos) == 1:
                linhas.append((nome, unicos[0], "#EF553B", "solid"))
            elif len(unicos) > 1:
                st.caption(f"{nome} varia no período: veja o gráfico mensal.")
        for nome, v, cor, traco in linhas:
            fig.add_vline(x=v, line_color=cor, line_dash=traco, line_width=3)
            fig.add_scatter(x=[None], y=[None], mode="lines", name=f"{nome}: {fmt(v, 3)}{sufixo}",
                            line=dict(color=cor, dash=traco, width=3))
        fig.update_layout(xaxis_title=f"{nomes[gpi]}{sufixo}", yaxis_title="Leituras")
        mostrar(fig)
        if acima:
            st.caption(f"{acima} leitura(s) acima de {fmt(corte, 2)}{sufixo} (percentil 99) ficam fora dos gráficos, "
                       "mas entram nas estatísticas.")

        st.markdown("##### Comparativo: leituras fora do limite")
        agrupar = st.radio("Comparar por", ["Ano", "Mês", "Semana"], index=0, horizontal=True)
        if com_lim.empty:
            st.info("Sem limite cadastrado para esta variável no período.")
        else:
            freq, formato = {"Ano": ("Y", "%Y"), "Mês": ("M", "%m/%Y"),
                             "Semana": ("W-SUN", "%d/%m/%y")}[agrupar]
            comp = (pd.DataFrame({"periodo": com_lim.data.dt.to_period(freq).dt.start_time,
                                  "fora": fora(com_lim.valor, com_lim)})
                    .groupby("periodo")["fora"].agg(["mean", "sum", "size"]).reset_index())
            comp["pct"] = comp["mean"] * 100
            fig = go.Figure(go.Bar(
                x=comp.periodo.dt.strftime(formato), y=comp.pct, marker_color="#EF553B",
                text=[fmt(v, 1) for v in comp.pct] if len(comp) <= 16 else None, textposition="outside",
                customdata=comp[["sum", "size"]].to_numpy(), cliponaxis=False,
                hovertemplate="%{x}<br>%{y:.1f}% fora<br>%{customdata[0]} de %{customdata[1]} leituras<extra></extra>"))
            fig.update_xaxes(type="category",
                             title_text="Semana (início na segunda-feira)" if agrupar == "Semana" else None)
            fig.update_yaxes(title_text="Fora do limite (%)", range=[0, 110])
            mostrar(fig, 340)

        st.markdown("##### Evolução mensal")
        r = r.assign(mes=r.data.dt.strftime("%m/%Y"))
        fig = go.Figure(go.Box(x=r.mes, y=r.valor, name="Leituras", boxpoints=False))
        lm = r.groupby("mes", sort=False)[["minimo", "maximo"]].last()
        for col, nome in [("minimo", "Limite mínimo"), ("maximo", "Limite máximo")]:
            if lm[col].notna().any():
                fig.add_scatter(x=lm.index, y=lm[col], name=nome, mode="markers",
                                marker=dict(symbol="line-ew", size=40, color="#EF553B",
                                            line=dict(width=3, color="#EF553B")))
        topo = max(v for v in [corte, lm.maximo.max(), lm.minimo.max()] if pd.notna(v))
        base_y = min(v for v in [x.min(), lm.minimo.min(), lm.maximo.min()] if pd.notna(v))
        folga = (topo - base_y) * 0.05 or 1
        fig.update_yaxes(range=[base_y - folga, topo + folga], title_text=unid or None)
        fig.update_xaxes(type="category")
        mostrar(fig)

        with st.expander("Mais detalhes"):
            t = r.sort_values(["data", "batelada"], ascending=False)
            sem_limite = t.minimo.isna() & t.maximo.isna()
            t = t.assign(situacao=np.select([sem_limite, fora(t.valor, t)], ["Sem limite", "Fora"], "Dentro"))
            st.caption(f"{len(t)} leituras usadas nos indicadores e gráficos acima.")
            st.dataframe(
                t[["data", "batelada", "valor", "minimo", "maximo", "situacao"]], hide_index=True,
                column_config={
                    "data": st.column_config.DateColumn("Data", format="DD/MM/YYYY"),
                    "batelada": "Batelada",
                    "valor": f"Valor{sufixo}",
                    "minimo": f"Limite mínimo{sufixo}",
                    "maximo": f"Limite máximo{sufixo}",
                    "situacao": "Situação",
                })


if visao == "Variável":
    visao_variavel()

if visao == "Detalhes técnicos":
    sem_dados = var[~var.id_gpi.isin(leit.id_gpi)].nome.tolist()
    if sem_dados:
        st.info("Sem dados na exportação: " + ", ".join(sem_dados))
    st.markdown(f"##### Valores negativos descartados ({len(negativos)})")
    st.dataframe(negativos, hide_index=True)
    st.markdown("##### Resumo diário")
    st.dataframe(recortar(diario, "data"), hide_index=True)
