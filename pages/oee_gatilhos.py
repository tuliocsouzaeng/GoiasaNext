"""Gatilhos de análise de falha a partir das variáveis do GPI."""
import json
import numbers
import os
import re

import gspread
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# _________________________ Checa se login foi feito ______________________________
if not st.session_state.get("authenticated", False):
    st.warning("Você precisa fazer login para acessar esta página.")
    st.switch_page("index.py")


# _________________________ Importação dos Dados ______________________________
# "Dados" (exportação do GPI, 1ª aba) e "Cadastros_OEE" (abas Variavel, Limite, Regra)
@st.cache_resource
def get_gspread_client():
    creds = os.getenv("GOOGLE_REDE_CREDS")
    info = json.loads(creds) if isinstance(creds, str) else creds
    return gspread.service_account_from_dict(info)


@st.cache_data(ttl=300)
def carregar_aba(planilha, aba=None):
    arq = get_gspread_client().open(planilha)
    ws = arq.worksheet(aba) if aba else arq.sheet1
    v = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    return pd.DataFrame(v[1:], columns=v[0])


PADRAO_GPI = re.compile(r"^\s*(?:\d{4}\s+)?(\d+)\s*-")  # código do GPI no cabeçalho


@st.cache_data(ttl=300, max_entries=1, show_spinner="Carregando dados do GPI...")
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
    df["minimo"] = df["maximo"] = float("nan")
    for r in lim.itertuples():
        m = (df.id_gpi == r.id_gpi) & (df.data >= r.vigencia_inicio)
        if pd.notna(r.vigencia_fim):
            m &= df.data <= r.vigencia_fim
        df.loc[m, ["minimo", "maximo"]] = r.minimo, r.maximo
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
    achados, atual = [], []
    anterior = None
    for r in serie.itertuples():
        salto = anterior is not None and (r.data - anterior).days > 1
        if salto or not r.fora:
            if len(atual) >= n:
                achados.append(atual)
            atual = []
        if r.fora:
            atual.append(r)
        anterior = r.data
    if len(atual) >= n:
        achados.append(atual)
    ultimo = serie.data.max()
    return [{"inicio": e[0].data, "fim": e[-1].data,
             "disparo": e[n - 1].data,
             "duracao": len(e), "unidade_duracao": "dias" if por_dia else "leituras",
             "situacao": "Aberto" if e[-1].data == ultimo else "Encerrado"}
            for e in achados]


def calcular_eventos(leit, diario, lim, regras, var) -> pd.DataFrame:
    linhas = []
    for r in regras.itertuples():
        if r.agregacao == "leitura":
            s = aplicar_limites(leit[leit.id_gpi == r.id_gpi], lim)
            s["fora"] = fora(s.valor, s)
        else:
            s = diario[diario.id_gpi == r.id_gpi].copy()
            s["fora"] = fora(s[r.agregacao], s)
        if s.empty:
            continue
        for e in eventos(s, int(r.n_consecutivos), r.agregacao != "leitura"):
            linhas.append({"id_gpi": r.id_gpi, "nivel": r.nivel,
                           "regra": r.agregacao, **e})
    ev = pd.DataFrame(linhas)
    if ev.empty:
        return ev
    return ev.merge(var[["id_gpi", "nome"]], on="id_gpi").sort_values(
        "disparo", ascending=False)


# _________________________ Dados ______________________________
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

# _________________________ Cabeçalho e filtros ______________________________
st.markdown("""
<style>
[data-testid="stMetricValue"] { font-size: 2.2rem; font-weight: 700; }
.contexto { opacity: 0.65; font-size: 0.9rem; margin-bottom: 0.6rem; }
</style>
""", unsafe_allow_html=True)
st.title("Gatilhos de Análise de Falha")
contexto_ph = st.empty()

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
        help="Filtra os eventos e o calendário. Vazio = todas.")
p0, p1 = map(pd.Timestamp, periodo if len(periodo) == 2 else (data_min, data_max))
contexto_ph.markdown(
    f'<div class="contexto">{", ".join(safras) or "todas as safras"} · {produto.lower()} · '
    f'{p0:%d/%m/%Y} a {p1:%d/%m/%Y}</div>', unsafe_allow_html=True)

lim = lim[lim["produto"].isin(["ambos", produto.lower()])]
# os eventos são calculados sobre a base completa e só depois filtrados
diario = resumo_diario(leit, lim)
ev = calcular_eventos(leit, diario, lim, regras, var)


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
            Um evento é uma sequência fora do limite, conforme a aba **Regra**:

            - **mediana**: mediana diária fora por N dias seguidos;
            - **leitura**: N leituras seguidas fora.

            O evento é datado pelo dia em que a regra disparou.
            """)
with h2:
    with st.container(border=True):
        st.metric("Abertos no último dado", 0 if ev.empty else int((ev.situacao == "Aberto").sum()))
        with st.popover("ⓘ"):
            st.write("""
            Eventos cuja sequência fora do limite continua no **último dia com dado** da variável.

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

# _________________________ Aprofundar ______________________________
aba_e, aba_v, aba_t = st.tabs(["Eventos", "Variável", "Detalhes técnicos"])

with aba_e:
    if ev.empty:
        st.info("Nenhum evento para os filtros selecionados.")
    else:
        st.markdown("##### Eventos por variável")
        cont = ev.nome.value_counts().sort_values()
        total = len(cont)
        if total > 1:
            n_top = st.slider("Variáveis no gráfico (mais eventos primeiro)", 1, total, min(10, total))
            cont = cont.tail(n_top)  # ordem crescente: o fim são as que têm mais eventos
        fig = px.bar(x=cont.values, y=cont.index, orientation="h", text=cont.values,
                     labels={"x": "Eventos", "y": ""})
        fig.update_traces(textposition="outside", textfont_size=14, cliponaxis=False)
        fig.update_yaxes(tickfont_size=13, dtick=1, automargin=True)
        mostrar(fig, max(300, 80 + 32 * len(cont)))  # cresce com o nº de variáveis
        with st.expander("Lista de eventos"):
            st.dataframe(
                ev[["disparo", "nome", "nivel", "regra", "inicio", "fim",
                    "duracao", "unidade_duracao", "situacao"]],
                hide_index=True,
                column_config={c: st.column_config.DateColumn(format="DD/MM/YYYY")
                               for c in ["disparo", "inicio", "fim"]})

    st.markdown("##### Calendário: dias fora do limite")
    c = recortar(diario[diario.id_gpi.isin(regras.id_gpi)], "data")
    c = c[c.minimo.notna() | c.maximo.notna()].copy()
    if sel_vars:
        c = c[c.id_gpi.isin(sel_vars)]
    if not c.empty:
        # mesma base da regra: mediana do dia ou, nas regras por leitura, os extremos do dia
        por_leitura = c.id_gpi.isin(regras[regras.agregacao == "leitura"].id_gpi)
        c["fora"] = fora(c.mediana, c)
        c.loc[por_leitura, "fora"] = ((c.minimo_lido < c.minimo) | (c.maximo_lido > c.maximo))[por_leitura]
        c["nome"] = c.id_gpi.map(var.set_index("id_gpi").nome)
        m = c.pivot_table(index="nome", columns="data", values="fora", aggfunc="max")
        m = m.astype(float).reindex(columns=pd.date_range(c.data.min(), c.data.max()))
        fig = go.Figure(go.Heatmap(
            z=m.values, x=m.columns, y=m.index, zmin=0, zmax=1, showscale=False, ygap=2,
            colorscale=[[0, "#00CC96"], [0.5, "#00CC96"], [0.5, "#EF553B"], [1, "#EF553B"]],
            hovertemplate="%{y}<br>%{x|%d/%m/%Y}<extra></extra>"))
        mostrar(fig, 80 + 35 * len(m))
        st.caption("Vermelho: fora do limite. Verde: dentro. Em branco: sem dado ou sem limite.")

with aba_v:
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

with aba_t:
    sem_dados = var[~var.id_gpi.isin(leit.id_gpi)].nome.tolist()
    if sem_dados:
        st.info("Sem dados na exportação: " + ", ".join(sem_dados))
    st.markdown(f"##### Valores negativos descartados ({len(negativos)})")
    st.dataframe(negativos, hide_index=True)
    st.markdown("##### Resumo diário")
    st.dataframe(recortar(diario, "data"), hide_index=True)
