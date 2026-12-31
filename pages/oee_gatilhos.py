"""Gestão de desvios do GPI. Página Streamlit, somente leitura. Versão 1.0."""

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
    st.stop()


# _________________________ Importação dos Dados ______________________________
# "Dados" (exportação do GPI, 1ª aba) e "Cadastros_OEE" (abas Variavel, Limite, Regra)
@st.cache_resource
def get_gspread_client():
    creds = os.getenv("GOOGLE_REDE_CREDS")
    info = json.loads(creds) if isinstance(creds, str) else creds
    if not info:
        raise ValueError("Variável GOOGLE_REDE_CREDS não configurada.")
    return gspread.service_account_from_dict(info)


def carregar_aba(planilha, aba=None):
    arq = get_gspread_client().open(planilha)
    ws = arq.worksheet(aba) if aba else arq.sheet1
    v = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
    if not v:
        raise ValueError(f"Aba {aba} vazia.")
    return pd.DataFrame(v[1:], columns=v[0])


PADRAO_GPI = re.compile(r"^\s*(?:\d{4}\s+)?(\d+)\s*-")  # código do GPI no cabeçalho


def carregar_dados(codigos, bloco=3000):
    """Lê "Dados" em blocos, só com as colunas do cadastro e sem linhas vazias."""
    ws = get_gspread_client().open("Dados").sheet1
    cab = ws.row_values(1)
    usar = [0, 1] + [
        i
        for i, c in enumerate(cab)
        if i > 1 and (m := PADRAO_GPI.search(str(c))) and int(m.group(1)) in codigos
    ]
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
        if pd.isna(x) or str(x).strip() == "":
            return pd.NaT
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
    fig.update_layout(
        separators=",.",
        height=altura,
        margin=dict(t=20, b=10, l=10, r=10),
        title=None,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
    )
    try:
        st.plotly_chart(fig, width="stretch")
    except TypeError:
        st.plotly_chart(fig, use_container_width=True)


# Parâmetros de gestão para validação com a engenharia. Percentuais em escala 0 a 100.
JANELA, COBERTURA = 7, 80
JUST, ANALISE, CRONICO = 5, 20, 50
NIVEIS = ("Monitoramento", "Justificativa", "Análise de falha", "Desvio crônico")
CHAVES = ["id_gpi", "data"]
# Unidades e grandezas que exigem confirmação na exportação recebida.
REVISAR = {
    **{
        i: "Dados em L e mapa em m³. Confirmar período da meta e conversão."
        for i in (15907, 15908, 17026, 18568)
    },
    1404: "Dados em kg e mapa em t/dia. Confirmar período da meta e conversão.",
    19847: "Confirmar escala. Limite em exp e resultado em notação científica.",
    19851: "Confirmar escala. Limite em exp e resultado em notação científica.",
    17965: "Confirmar unidade de turbidez (U.I. no GPI, NTU no cadastro).",
}


def texto(s):
    return (
        s.astype(object)
        .where(s.notna(), "")
        .astype(str)
        .str.strip()
        .str.lower()
        .str.normalize("NFKD")
        .str.encode("ascii", errors="ignore")
        .str.decode("ascii")
    )


def para_longo(dados):
    partes = []
    datas = _parse_data(dados.iloc[:, 0])
    bat = _para_float(dados.iloc[:, 1])
    for j in range(2, len(dados.columns)):
        m = PADRAO_GPI.search(str(dados.columns[j]))
        if not m:
            continue
        g = int(m[1])
        bruto = dados.iloc[:, j].dropna()
        bruto = bruto[bruto.astype(str).str.strip().ne("")]
        if bruto.empty:
            continue
        t = (
            bruto.astype(str)
            .str.strip()
            .str.lower()
            .str.replace("≤", "<=", regex=False)
            .str.replace("≥", ">=", regex=False)
            .str.replace("ê", "e", regex=False)
        )
        op = t.str.extract(r"^(<=|>=|<|>)", expand=False).fillna("")
        val = _para_float(t.str.replace(r"^[<>]=?\s*", "", regex=True))
        if g in (17063, 17064):
            val = val.mask(t.eq("ausencia"), 0.0)
            # Presença indica contagem positiva, mas não uma quantidade conhecida.
            op = op.mask(t.eq("presenca"), ">")
            val = val.mask(t.eq("presenca"), 0.0)
        partes.append(
            pd.DataFrame(
                dict(
                    id_gpi=g,
                    data=datas.loc[t.index],
                    batelada=bat.loc[t.index],
                    original=bruto.astype(str),
                    op=op,
                    referencia=val,
                    valor=val.where(op.eq("")),
                )
            )
        )
    if not partes:
        return pd.DataFrame(columns=CHAVES + ["batelada", "original", "op", "referencia", "valor"])
    return (
        pd.concat(partes, ignore_index=True)
        .sort_values(CHAVES + ["batelada"], kind="stable")
        .reset_index(drop=True)
    )


def preparar_tabelas(var, lim, regras):
    avisos = []
    for t in (var, lim, regras):
        t.columns = t.columns.str.strip().str.lower()
        t["id_gpi"] = _para_float(t.id_gpi)
        t.dropna(subset=["id_gpi"], inplace=True)
        t["id_gpi"] = t.id_gpi.astype(int)
    if var.id_gpi.duplicated().any():
        raise ValueError("Há códigos repetidos na aba Variavel. Corrija o cadastro.")
    var["nome"] = var.nome.fillna("").astype(str).str.strip()
    lim["produto"] = texto(lim.produto)
    erro = ~lim.produto.isin(["ambos", "convencional", "organico"])
    for c in ["vigencia_inicio", "vigencia_fim", "minimo", "maximo"]:
        preenchido = texto(lim[c]).ne("")
        lim[c] = _parse_data(lim[c]) if c.startswith("vigencia") else _para_float(lim[c])
        erro |= preenchido & lim[c].isna()
    erro |= (
        lim.vigencia_inicio.isna()
        | (lim.vigencia_fim < lim.vigencia_inicio)
        | (lim.minimo > lim.maximo)
        | (lim.minimo.isna() & lim.maximo.isna())
    )
    for a in lim[erro].itertuples():
        avisos.append(
            f"GPI {a.id_gpi} · limite {a.id_limite} ignorado por vigência, produto ou faixa inválida."
        )
    lim = lim[~erro].copy()
    lim["dias"] = (lim.vigencia_fim - lim.vigencia_inicio).dt.days.fillna(10**6)
    for g, t in lim.groupby(["id_gpi", "produto"]):
        t = t.sort_values("vigencia_inicio")
        if (t.vigencia_inicio <= t.vigencia_fim.fillna(pd.Timestamp.max).cummax().shift()).any():
            avisos.append(
                f"GPI {g[0]} · limites sobrepostos. Prevalece a vigência mais curta. Empates conflitantes ficam sem avaliação."
            )
    regras = regras[texto(regras.ativo).isin(["sim", "1", "true"])].copy()
    for i in sorted(set(regras.id_gpi) - set(var.id_gpi)):
        avisos.append(f"GPI {i} · regra ativa sem correspondência na aba Variavel.")
    for i in sorted(set(lim.id_gpi) - set(var.id_gpi)):
        avisos.append(f"GPI {i} · limite sem correspondência na aba Variavel.")
    if regras.id_gpi.duplicated().any():
        raise ValueError("Use apenas uma regra ativa por GPI. A janela e o gatilho pontual já atuam juntos.")
    regras["agregacao"] = texto(regras.agregacao)
    for c in ("n_consecutivos", "coletas_dia"):
        regras[c] = _para_float(regras.get(c, pd.Series(np.nan, index=regras.index)))
    # O cadastro legado 'mediana' habilita a janela. N só se aplica a 'leitura'.
    plano = var.merge(
        regras[["id_gpi", "agregacao", "n_consecutivos", "coletas_dia", "nivel"]], how="left", on="id_gpi"
    )
    func = texto(plano.funcao)
    agg = plano.agregacao
    hab = agg.isin(["mediana", "leitura", "janela", "ocorrencia"])
    crit = func.isin(["risco a caldeira", "conformidade etanol", "conformidade acucar"])
    plano["pontual"] = np.where(crit, 2.0, 0.0)
    plano.loc[agg.eq("leitura"), "pontual"] = plano.n_consecutivos.fillna(2).clip(lower=1)
    plano.loc[func.eq("potabilidade") | agg.eq("ocorrencia"), "pontual"] = 1
    plano.loc[agg.eq("janela"), "pontual"] = 0
    for i in plano.loc[
        agg.eq("leitura")
        & (plano.n_consecutivos.isna() | (plano.n_consecutivos < 1) | (plano.n_consecutivos % 1 != 0)),
        "id_gpi",
    ]:
        plano.loc[plano.id_gpi.eq(i), "pontual"] = 2
        avisos.append(f"GPI {i} · quantidade de leituras inválida. Aplicado N = 2.")
    plano["pontual"] = plano.pontual.astype(int)
    plano["motivo"] = np.select(
        [agg.isna(), ~hab, ~plano.id_gpi.isin(lim.id_gpi)],
        ["Sem regra ativa", "Agregação desconhecida", "Sem limite válido"],
        "",
    )
    for i, obs in REVISAR.items():
        plano.loc[plano.id_gpi.eq(i) & hab, "motivo"] = obs
    plano["ativo"] = plano.motivo.eq("")
    plano.loc[~plano.ativo, "pontual"] = 0
    plano["coletas_dia"] = plano.coletas_dia.where(plano.coletas_dia.gt(0))
    for a in plano[agg.eq("leitura") & ~texto(plano.nivel).isin(["analise", "justificativa"])].itertuples():
        avisos.append(f"GPI {a.id_gpi} · nível de leitura inválido. Aplicado nível Análise de falha.")
    plano["grau_ponto"] = np.where(agg.eq("leitura") & texto(plano.nivel).eq("justificativa"), 1, 2)
    return plano, lim, avisos


@st.cache_data(ttl=1800, max_entries=1, show_spinner="Carregando dados do GPI...")
def preparar():
    plano, lim, avisos = preparar_tabelas(
        *(carregar_aba("Cadastros_OEE", a) for a in ("Variavel", "Limite", "Regra"))
    )
    base = para_longo(carregar_dados(set(plano.id_gpi)))
    if base.empty:
        raise ValueError("Nenhum resultado para os códigos de Variavel.")
    if base.data.isna().any():
        avisos.append(f"{base.data.isna().sum()} registro(s) sem data válida foram excluídos.")
    base = base.dropna(subset=["data"]).copy()
    if base.empty:
        raise ValueError("Nenhuma data válida na exportação.")
    return plano, lim, avisos, base, pd.Timestamp.now().value


def regime_diario(base):
    # 12723 em sacas de 50 kg e 6181 em kg. Só classificar dias inequívocos.
    a = base[base.id_gpi.isin([12723, 6181])]
    if a.empty:
        return pd.Series(dtype=object)
    z = a.groupby(["data", "id_gpi"]).valor.agg(["sum", "count", "size"]).unstack()

    def campo(nome, g):
        return z.get((nome, g), pd.Series(np.nan, index=z.index))

    conv, total = campo("sum", 12723) * 50, campo("sum", 6181)
    ok = (
        (total > 0)
        & (campo("count", 12723) == campo("count", 6181))
        & (campo("count", 12723) == campo("size", 12723))
        & (campo("count", 6181) == campo("size", 6181))
    )
    return pd.Series(
        np.select(
            [ok & (conv > 0) & ((total - conv).abs() <= 2), ok & conv.eq(0)],
            ["convencional", "organico"],
            "indefinido",
        ),
        index=z.index,
    )


def aplicar_limites(base, lim, produto, plano):
    d = base.copy().reset_index(drop=True)
    fixos = lim[lim.produto != "ambos"].groupby("id_gpi").produto.agg(["first", "nunique"])
    reg = d.id_gpi.map(fixos["first"]).astype(object).fillna("ambos")
    duplo = d.id_gpi.isin(fixos.index[fixos["nunique"] > 1])
    reg.loc[duplo] = (
        d.loc[duplo, "data"].map(regime_diario(d)).fillna("indefinido") if produto == "auto" else produto
    )
    d["produto"] = reg
    d["dois_produtos"] = duplo
    lo, hi = np.full(len(d), np.nan), np.full(len(d), np.nan)
    chave = np.full(len(d), np.inf)
    conflito = np.zeros(len(d), dtype=bool)
    grupos = d.groupby("id_gpi").indices
    dt, pr = d.data.to_numpy(), reg.to_numpy()
    for r in lim.itertuples():
        ix = grupos.get(r.id_gpi)
        if ix is None:
            continue
        mascara = dt[ix] >= r.vigencia_inicio.to_datetime64()
        if pd.notna(r.vigencia_fim):
            mascara &= dt[ix] <= r.vigencia_fim.to_datetime64()
        if r.produto != "ambos":
            mascara &= pr[ix] == r.produto
        ix = ix[mascara]
        rank = r.dias + (2e6 if r.produto == "ambos" else 0)
        iguais = ix[chave[ix] == rank]
        conflito[iguais] |= ~(
            np.isclose(lo[iguais], r.minimo, equal_nan=True)
            & np.isclose(hi[iguais], r.maximo, equal_nan=True)
        )
        ix = ix[chave[ix] > rank]
        lo[ix], hi[ix], chave[ix], conflito[ix] = r.minimo, r.maximo, rank, False
    bloqueio = d.id_gpi.isin(REVISAR)
    lo[conflito | bloqueio], hi[conflito | bloqueio] = np.nan, np.nan
    d["minimo"], d["maximo"] = lo, hi
    x, op = d.referencia, d.op
    # Dados censurados só entram na taxa se a relação permitir decisão inequívoca.
    exato = op.eq("")
    menor, maior = op.str.startswith("<"), op.str.startswith(">")
    baixo = ((exato | menor) & (x < lo)) | (op.eq("<") & (x == lo))
    alto = ((exato | maior) & (x > hi)) | (op.eq(">") & (x == hi))
    dentro = exato | (menor & np.isnan(lo) & (x <= hi)) | (maior & np.isnan(hi) & (x >= lo))
    duplicado = d.duplicated(CHAVES + ["batelada"], keep=False)
    d["situacao"] = np.select(
        [
            duplicado,
            ~np.isfinite(x),
            x.lt(0),
            d.id_gpi.eq(12777) & x.eq(0),
            bloqueio,
            conflito,
            reg.eq("indefinido"),
            np.isnan(lo) & np.isnan(hi),
            baixo,
            alto,
            dentro,
        ],
        [
            "Batelada duplicada",
            "Resultado inválido",
            "Negativo",
            "Parada",
            "Revisar escala/unidade",
            "Limites conflitantes",
            "Regime incerto",
            "Sem limite",
            "Abaixo",
            "Acima",
            "Dentro",
        ],
        "Inconclusivo",
    )
    d["avaliada"] = d.situacao.isin(["Abaixo", "Acima", "Dentro"])
    d["fora"] = d.situacao.isin(["Abaixo", "Acima"])
    d["desvio"] = np.where(d.fora, np.fmax(lo - d.valor, d.valor - hi), np.nan)
    # Uma lacuna, leitura inválida, mudança de lado ou de produto interrompe o par.
    ns = plano.set_index("id_gpi").pontual
    n = d.id_gpi.map(ns).fillna(0)
    quebra = (
        d.id_gpi.ne(d.id_gpi.shift())
        | d.produto.ne(d.produto.shift())
        | d.situacao.ne(d.situacao.shift())
        | d.data.diff().dt.days.gt(1)
        | d.data.dt.year.ne(d.data.dt.year.shift())
        | d.batelada.isna()
        | d.batelada.shift().isna()
    )
    d["sequencia"] = (d.groupby(quebra.cumsum()).cumcount() + 1).where(d.fora, 0)
    d["disparo"] = n.gt(0) & d.sequencia.eq(n)
    d["alerta"] = n.gt(0) & d.sequencia.eq(1)
    return d


def resumir(d, plano, produto):
    obs = (
        d.groupby(CHAVES, sort=True)
        .agg(
            recebidas=("original", "size"),
            n=("avaliada", "sum"),
            fora=("fora", "sum"),
            alertas=("alerta", "sum"),
            disparos=("disparo", "sum"),
            pico=("desvio", "max"),
            media=("valor", "mean"),
            mediana=("valor", "median"),
            minimo=("minimo", "first"),
            maximo=("maximo", "first"),
            regime=("produto", "first"),
        )
        .reset_index()
    )
    # Calendário completo, inclusive dias operacionais com coletas faltantes.
    op = d.loc[d.id_gpi.eq(12777) & d.valor.gt(0), "data"].drop_duplicates().sort_values()
    idx = pd.MultiIndex.from_product([plano.loc[plano.ativo, "id_gpi"], op], names=CHAVES)
    a = obs.set_index(CHAVES)
    a = a.reindex(a.index.union(idx)).reset_index().sort_values(CHAVES).reset_index(drop=True)
    for c in ("recebidas", "n", "fora", "alertas", "disparos"):
        a[c] = a[c].fillna(0).astype(int)
    a["ano"] = a.data.dt.year
    a["operacao"] = a.data.isin(op)
    a["pct_dia"] = 100 * a.fora / a.n.replace(0, np.nan)
    a["previstas"] = a.id_gpi.map(plano.set_index("id_gpi").coletas_dia)
    a["estimada"] = a.previstas.isna()
    a["habilitada"] = a.id_gpi.isin(plano.loc[plano.ativo, "id_gpi"])
    # Evita combinar produtos distintos na janela. Mudança ou ambiguidade reinicia a série.
    a["bloco"] = 0
    if produto == "auto":
        regimes = op.map(regime_diario(d)).fillna("indefinido")
        blocos = pd.Series(regimes.ne(regimes.shift()).cumsum().values, index=op)
        duplos = d.loc[d.dois_produtos, "id_gpi"].unique()
        a.loc[a.id_gpi.isin(duplos), "bloco"] = a.data.map(blocos).fillna(-1).astype(int)
    a["grau"] = 0
    a["elegivel"] = False
    for k in (JANELA, 30):
        for nome in ("pct", "amostras", "falhas", "cobertura"):
            a[f"{nome}_{k}"] = np.nan
    a["inicio_7"] = pd.NaT
    b = a[a.operacao & a.habilitada].copy()
    if not b.empty:
        grupos = [b.id_gpi, b.ano, b.bloco]
        # Mediana expansiva de coletas observadas, sem consultar dias futuros.
        est = (
            b.recebidas.where(b.recebidas > 0)
            .groupby(grupos)
            .expanding()
            .median()
            .droplevel([0, 1, 2])
            .reindex(b.index)
            .fillna(1)
        )
        b["previstas"] = b.previstas.fillna(np.ceil(est))
        a.loc[b.index, "previstas"] = b.previstas
        b["coberta"] = np.minimum(b.n, b.previstas)
        b["dia_ok"] = b.n.gt(0).astype(int)
        a.loc[b.index, "inicio_7"] = b.groupby(["id_gpi", "ano", "bloco"]).data.shift(JANELA - 1)
        for k in (JANELA, 30):
            somas = (
                b.groupby(["id_gpi", "ano", "bloco"])[["n", "fora", "coberta", "previstas", "dia_ok"]]
                .rolling(k, min_periods=k)
                .sum()
                .droplevel([0, 1, 2])
                .reindex(b.index)
            )
            cob = 100 * somas.coberta / somas.previstas
            pct = 100 * somas.fora / somas.n.replace(0, np.nan)
            a.loc[b.index, f"cobertura_{k}"] = cob
            a.loc[b.index, f"amostras_{k}"] = somas.n
            a.loc[b.index, f"falhas_{k}"] = somas.fora
            a.loc[b.index, f"pct_{k}"] = pct
            if k == JANELA:
                ok = cob.ge(COBERTURA) & somas.dia_ok.ge(np.ceil(k * COBERTURA / 100)) & b.n.gt(0)
                a.loc[b.index, "elegivel"] = ok
                a.loc[b.index, "grau"] = np.select(
                    [ok & pct.gt(CRONICO), ok & pct.gt(ANALISE), ok & pct.gt(JUST)], [3, 2, 1], 0
                )
    a["janela"] = np.select(
        [~a.habilitada, ~a.operacao, ~a.elegivel],
        ["Inativa", "Fora do calendário", "Dados insuficientes"],
        a.grau.map(dict(enumerate(NIVEIS))),
    )
    return a


COL_EV = [
    "id_gpi",
    "nome",
    "setor",
    "inicio",
    "disparo",
    "nivel",
    "origem",
    "ultima_fora",
    "recuperacao",
    "situacao",
    "reincidencia",
    "pior_7",
    "pico",
    "dias",
    "ultima_avaliacao",
]


def consolidar(d, diario, plano):
    """Reconstitui episódios até a data de corte. Não grava ordens ou aprovações."""
    saida = []
    pontos = {}
    for x in d[d.id_gpi.isin(plano.loc[plano.pontual.gt(0), "id_gpi"])].itertuples():
        if x.avaliada:
            pontos.setdefault((x.id_gpi, x.data), []).append(x)
    ultima_data = d.data.max()
    for g, a in diario[diario.habilitada].groupby("id_gpi"):
        cfg = plano.loc[plano.id_gpi.eq(g)].iloc[0]
        atual = None
        anterior = False
        ano = None

        def abrir(dia, grau, origem, inicio):
            return dict(
                id_gpi=g,
                nome=cfg.nome,
                setor=cfg.setor,
                inicio=inicio,
                disparo=dia,
                grau=grau,
                origem=origem,
                ultima_fora=dia,
                recuperacao=pd.NaT,
                situacao="Aberto",
                reincidencia=anterior,
                pior_7=np.nan,
                pico=np.nan,
                ultima_avaliacao=dia,
            )

        for r in a.itertuples():
            if ano != r.ano:
                if atual is not None:
                    atual["situacao"] = "Sem confirmação"
                ano, atual, anterior = r.ano, None, False
                inicio_seq = None
                pico_seq = np.nan
            # As bateladas são avaliadas em ordem antes do fechamento do dia.
            for x in pontos.get((g, r.data), ()):
                if x.sequencia == 1:
                    inicio_seq, pico_seq = x.data, x.desvio
                pico_seq = np.fmax(pico_seq, x.desvio)
                if x.disparo:
                    if atual is None:
                        atual = abrir(r.data, cfg.grau_ponto, "Pontual", inicio_seq)
                        saida.append(atual)
                    elif atual["origem"] == "Janela":
                        atual["origem"] = "Ambos"
                    atual["grau"] = max(atual["grau"], cfg.grau_ponto)
                    atual["pico"] = np.fmax(atual["pico"], pico_seq)
                if atual is not None:
                    atual["ultima_avaliacao"] = r.data
                    if x.fora:
                        atual["ultima_fora"] = r.data
                        atual["pico"] = np.fmax(atual["pico"], x.desvio)
                    elif atual["origem"] == "Pontual" and not r.grau:
                        atual.update(recuperacao=r.data, situacao="Normalizado")
                        atual, anterior = None, True
            if r.grau:
                if atual is None:
                    atual = abrir(r.data, r.grau, "Janela", r.inicio_7)
                    # Localiza o último desvio e a magnitude desde o início da janela.
                    w = a[a.data.between(r.inicio_7, r.data) & a.operacao & a.fora.gt(0)]
                    atual.update(inicio=w.data.min(), ultima_fora=w.data.max(), pico=w.pico.max())
                    saida.append(atual)
                elif atual["origem"] == "Pontual":
                    atual["origem"] = "Ambos"
                if r.grau == 3 and atual["grau"] < 3:
                    atual["cronico_desde"] = r.data
                atual["grau"] = max(atual["grau"], r.grau)
            if atual is None:
                continue
            if r.n:
                atual["ultima_avaliacao"] = r.data
            if r.fora:
                atual["ultima_fora"] = r.data
                atual["pico"] = np.fmax(atual["pico"], r.pico)
            if r.elegivel:
                atual["pior_7"] = np.fmax(atual["pior_7"], r.pct_7)
                recuperado = (
                    r.pct_7 <= JUST
                    and not r.fora
                    and (atual["grau"] < 3 or r.inicio_7 > atual.get("cronico_desde", atual["disparo"]))
                )
                if recuperado and atual["origem"] != "Pontual":
                    atual.update(recuperacao=r.data, situacao="Normalizado")
                    atual, anterior = None, True
        if atual is not None:
            ult = a.iloc[-1]
            if not ult.n or (atual["origem"] != "Pontual" and not ult.elegivel) or ult.data < ultima_data:
                atual["situacao"] = "Sem confirmação"
    for ev in saida:
        ev["nivel"] = NIVEIS[ev["grau"]]
        fim = ev["recuperacao"] if pd.notna(ev["recuperacao"]) else ev["ultima_avaliacao"]
        ev["dias"] = (fim - ev["disparo"]).days + 1
    eventos = pd.DataFrame(saida, columns=COL_EV)
    for coluna in ("inicio", "disparo", "ultima_fora", "recuperacao", "ultima_avaliacao"):
        eventos[coluna] = pd.to_datetime(eventos[coluna])
    return eventos.sort_values("disparo", ascending=False, kind="stable")


@st.cache_data(ttl=1800, max_entries=2, show_spinner="Calculando desvios e reincidências...")
def calcular(produto, corte, versao):
    plano, lim, _, base, _ = preparar()
    d = aplicar_limites(base[base.data <= corte], lim, produto, plano)
    a = resumir(d, plano, produto)
    return d, a, consolidar(d, a, plano)


# INTERFACE
st.markdown(
    """
<style>
[data-testid="stMetricValue"] {font-size:1.9rem;font-weight:700;}
</style>""",
    unsafe_allow_html=True,
)
st.title("Gatilhos de Análise de Falha")
if st.button("Atualizar dados", help="Relê Dados e Cadastros_OEE. Cache de 30 minutos."):
    preparar.clear()
    calcular.clear()
    st.rerun()

try:
    plano, lim, avisos, base, versao = preparar()
except (ValueError, KeyError, gspread.exceptions.GSpreadException) as exc:
    st.error("Confira a conexão, as permissões e as colunas das abas Dados, Variavel, Limite e Regra.")
    if isinstance(exc, (KeyError, ValueError)) and not isinstance(exc, json.JSONDecodeError):
        st.caption(str(exc))
    st.stop()

nomes = plano.set_index("id_gpi").nome.to_dict()
unidades = plano.set_index("id_gpi").unidade.fillna("").to_dict()
d0, d1 = base.data.min().date(), base.data.max().date()
anos = sorted(base.data.dt.year.unique().tolist())
with st.expander("Filtros"):
    esq, dir_ = st.columns(2)
    anos_sel = esq.multiselect("Safra", anos, format_func=lambda i: f"Safra {i}")
    intervalo = dir_.date_input("Período", (d0, d1), min_value=d0, max_value=d1, format="DD/MM/YYYY")
    setores = esq.multiselect("Setor", sorted(plano.setor.dropna().unique()))
    produto = dir_.selectbox(
        "Regime dos códigos com dois produtos",
        ["auto", "convencional", "organico"],
        format_func=lambda s: {
            "auto": "Automático por dia",
            "convencional": "Simular convencional",
            "organico": "Simular orgânico",
        }[s],
    )
    ids = plano[plano.setor.isin(setores) if setores else plano.id_gpi.notna()].id_gpi.tolist()
    sel = st.multiselect("Variável (nome ou GPI)", ids, format_func=lambda i: f"{i} · {nomes[i]}")
    ids = sel or ids
if len(intervalo) != 2:
    st.info("Selecione também o fim do período.")
    st.stop()
p0, p1 = map(pd.Timestamp, intervalo)
safras = [y for y in (anos_sel or anos) if p0.year <= y <= p1.year]
if not safras:
    st.info("Nenhuma safra corresponde ao período selecionado.")
    st.stop()
p1 = min(p1, pd.Timestamp(max(safras), 12, 31))
st.caption(
    f"{p0:%d/%m/%Y} a {p1:%d/%m/%Y}  ·  {len(ids)} variáveis  ·  "
    f"{'Regime estimado por dia' if produto=='auto' else 'Simulação de limites por produto'}"
)
if produto != "auto":
    st.warning("Simulação aplicada a todo o histórico dos códigos com limites para dois produtos.")
# Um novo carregamento invalida o cálculo, inclusive quando os últimos valores foram corrigidos.
leit, diario, eventos = calcular(produto, p1, versao)


def recortar(t, col="data"):
    return t[t.id_gpi.isin(ids) & t[col].between(p0, p1) & t[col].dt.year.isin(safras)].copy()


def tabela(t, download=None):
    datas = {
        c: st.column_config.DateColumn(format="DD/MM/YYYY")
        for c in t
        if pd.api.types.is_datetime64_any_dtype(t[c])
    }
    st.dataframe(t, hide_index=True, column_config=datas)
    if download and len(t):
        st.download_button(
            "Baixar CSV",
            t.to_csv(index=False, sep=";", decimal=",", date_format="%d/%m/%Y").encode("utf-8-sig"),
            download + ".csv",
            "text/csv",
            key=download,
        )


amostra, dias = recortar(leit), recortar(diario)
ev = eventos.copy()
if not ev.empty:
    ev = ev[
        ev.id_gpi.isin(ids)
        & ev.disparo.dt.year.isin(safras)
        & (ev.recuperacao.isna() | ev.recuperacao.ge(p0))
    ].copy()
abertos = ev.situacao.ne("Normalizado")
for col, nome, numero in zip(
    st.columns(4),
    ["Eventos no período", "Sem normalização", "Crônicos no período", "GPI com evento"],
    [len(ev), abertos.sum(), ev.nivel.eq(NIVEIS[3]).sum(), ev.id_gpi.nunique()],
):
    with col.container(border=True):
        st.metric(nome, int(numero))
st.caption(
    "Inclui eventos anteriores ainda pendentes na janela da mesma safra. "
    "O nível mostra a maior gravidade atingida até o corte. Normalização é um sinal do processo. "
    "A conclusão da análise e a eficácia da ação exigem validação da equipe."
)
with st.expander("Critérios de disparo e interpretação"):
    st.markdown("""
**Janela móvel** · Percentual de resultados fora entre os avaliáveis nos últimos 7 dias com moagem
positiva (GPI 12777), por ano de safra. A cada leitura aplica-se o limite vigente. Até 5% há
monitoramento, acima de 5% há justificativa, acima de 20% há análise e acima de 50% há desvio crônico.
É preciso ter amostra avaliável no dia, em pelo menos 6 dos 7 dias e cobertura de 80% das coletas.
O percentual de 30 dias é informativo. Os filtros de início preservam o histórico anterior.

**Cobertura estimada** · A coluna opcional `coletas_dia` em Regra aceita o plano diário por GPI.
Sem plano, usamos a mediana arredondada para cima das quantidades recebidas nos dias com coleta
até a data de cálculo. O excedente de um dia não compensa uma falta em outro. A estimativa pode
subestimar faltas. Janelas insuficientes não disparam nem normalizam eventos.

**Pontual** · Na primeira leitura fora há alerta nos códigos com gatilho pontual. Para
`leitura`, valem N e o nível do cadastro. Para regras antigas de mediana, caldeira e
conformidade de açúcar ou etanol usam duas leituras consecutivas do mesmo lado. Potabilidade
usa uma ocorrência. Uma lacuna de mais de um dia interrompe a sequência. A ordem é a de
Batelada/Horas. A página depende das atualizações do Sheets e não substitui as rotinas operacionais.

**Regra** · A antiga agregação `mediana` habilita a janela e os padrões acima. Use `janela`
para somente a janela, `ocorrencia` para análise na primeira leitura mais janela, ou `leitura`
para configurar N mais janela. A mediana permanece descritiva. Somente regras ativas disparam.

**Eventos** · O mesmo GPI acumula gravidade em um evento por vez. Um desvio só pontual normaliza
com leitura conforme. Um evento de janela exige janela válida de até 5% e dia sem desvios.
Para crônicos, a janela inteira deve ser posterior à primeira classificação crônica.
Sem confirmação indica falta de dados recentes ou cobertura insuficiente. Uma nova ocorrência
após normalização conta como reincidência do GPI na safra, sem inferir causa comum.

**Produto** · Para códigos com dois limites, a estimativa diária compara 12723 × 50 kg com
6181. Total positivo com convencional zero sugere orgânico. Igualdade positiva com tolerância
de 2 kg sugere convencional. Dias mistos ou indefinidos ficam fora da comparação automática.
Códigos exclusivos de um produto usam o próprio limite. Em sobreposições prevalece primeiro
o produto específico e depois a vigência mais curta.
""")
em_revisao = plano[plano.id_gpi.isin(ids) & plano.id_gpi.isin(REVISAR)]
if not em_revisao.empty:
    with st.expander(f"{len(em_revisao)} variáveis aguardam confirmação de unidade ou escala"):
        st.caption("Estas leituras permanecem disponíveis, sem comparação automática com o mapa.")
        tabela(em_revisao[["id_gpi", "nome", "motivo"]])
st.caption("Critérios em validação · Veja regras, exceções e dados não avaliados em Detalhes técnicos.")
visao = st.radio(
    "Visão",
    ["Eventos", "Indicadores", "Variável", "Detalhes técnicos"],
    horizontal=True,
    label_visibility="collapsed",
)
if visao == "Eventos":
    e1, e2 = st.columns(2)
    niveis = e1.multiselect("Nível", NIVEIS[1:])
    sit = e2.multiselect("Situação", ["Aberto", "Sem confirmação", "Normalizado"])
    lista = ev.copy()
    if niveis:
        lista = lista[lista.nivel.isin(niveis)]
    if sit:
        lista = lista[lista.situacao.isin(sit)]
    if lista.empty:
        st.info("Nenhum evento para os filtros selecionados. Consulte a cobertura em Indicadores.")
    else:
        st.markdown("##### Eventos por variável")
        cont = lista.nome.value_counts()
        if len(cont) > 1:
            cont = cont.head(st.slider("Variáveis no gráfico", 1, len(cont), min(10, len(cont))))
        cont = cont.sort_values()
        fig = px.bar(
            x=cont.values, y=cont.index, orientation="h", text=cont.values, labels={"x": "Eventos", "y": ""}
        )
        fig.update_traces(textposition="outside", cliponaxis=False)
        fig.update_yaxes(dtick=1, automargin=True)
        mostrar(fig, max(290, 80 + 32 * len(cont)))
        st.markdown("##### Lista de eventos")
        st.caption(
            "O evento começa no disparo. A janela pode conter desvios de referência de dias anteriores. "
            "Dias corridos desde o disparo até a normalização ou última avaliação. "
            "O pico é a maior distância medida além da faixa, na unidade da variável."
        )
        tabela(
            lista.round({"pior_7": 2, "pico": 6}).rename(
                columns={
                    "id_gpi": "GPI",
                    "nome": "Variável",
                    "disparo": "Disparo",
                    "nivel": "Nível",
                    "origem": "Gatilho",
                    "inicio": "1º desvio de referência",
                    "ultima_fora": "Último desvio",
                    "recuperacao": "Normalização",
                    "situacao": "Situação",
                    "reincidencia": "Reincidência",
                    "pior_7": "Pior 7d (%)",
                    "pico": "Pico",
                    "dias": "Dias",
                    "ultima_avaliacao": "Última avaliação",
                }
            ),
            "eventos_oee",
        )
    alertas = amostra[amostra.alerta].copy()
    with st.expander(f"Alertas pontuais · {len(alertas)} inícios de sequência"):
        alertas["nome"] = alertas.id_gpi.map(nomes)
        tabela(
            alertas.sort_values(["data", "batelada"], ascending=False)[
                ["data", "batelada", "id_gpi", "nome", "original", "minimo", "maximo", "situacao"]
            ],
            "alertas_oee",
        )
    c = dias[dias.habilitada & dias.n.gt(0)].copy()
    if not c.empty:
        st.markdown("##### Calendário de leituras fora da faixa")
        c["nome"] = c.id_gpi.map(nomes)
        m = c.pivot_table(index="nome", columns="data", values="pct_dia", aggfunc="max")
        m = m.reindex(columns=pd.date_range(c.data.min(), c.data.max()))
        if len(m) > 20:
            ini = st.selectbox(
                "Grupo de variáveis",
                list(range(0, len(m), 20)),
                format_func=lambda i, total=len(m): f"{i+1} a {min(i+20,total)} de {total}",
            )
            m = m.iloc[ini : ini + 20]
        fig = go.Figure(
            go.Heatmap(
                z=m.values,
                x=m.columns,
                y=m.index,
                zmin=0,
                zmax=100,
                colorscale=[[0, "#139879"], [0.000001, "#F6BD60"], [1, "#CF4343"]],
                ygap=2,
                colorbar=dict(title="% fora"),
                hoverongaps=False,
                hovertemplate="%{y}<br>%{x|%d/%m/%Y} · %{z:.1f}% fora<extra></extra>",
            )
        )
        mostrar(fig, 120 + 32 * len(m))
        st.caption(
            "Verde indica 0% fora. De amarelo a vermelho, percentual diário fora. Branco indica ausência de avaliação."
        )

if visao == "Indicadores":
    st.markdown("##### Desempenho por variável")
    res = dias.groupby("id_gpi")[["recebidas", "n", "fora", "alertas"]].sum()
    res["% fora no período"] = 100 * res.fora / res.n.replace(0, np.nan)
    ult = dias[dias.operacao].groupby("id_gpi").tail(1).set_index("id_gpi")
    res = res.join(ult[["data", "pct_7", "pct_30", "cobertura_7", "estimada", "janela"]])
    res = res.join(plano.set_index("id_gpi")[["nome", "setor", "motivo"]])
    res["eventos"] = ev.id_gpi.value_counts().reindex(res.index, fill_value=0)
    res["reincidências"] = (
        ev.loc[ev.reincidencia.eq(True), "id_gpi"].value_counts().reindex(res.index, fill_value=0)
    )
    res = res.reset_index().sort_values("% fora no período", ascending=False)
    res.insert(1, "Variável", res.pop("nome"))
    st.caption(
        "Último dia operacional do recorte. Taxas de janelas com baixa cobertura são apenas descritivas. "
        "A coluna ‘estimada’ refere-se à cobertura. As leituras sem regra podem ter limite para consulta."
    )
    tabela(
        res.round(2).rename(
            columns={
                "id_gpi": "GPI",
                "n": "Avaliadas",
                "pct_7": "7d (%)",
                "pct_30": "30d (%)",
                "cobertura_7": "Cobertura 7d (%)",
                "data": "Referência",
            }
        ),
        "indicadores_oee",
    )


@getattr(st, "fragment", lambda f: f)
def visao_variavel():
    disponiveis = set(amostra.id_gpi.unique())
    opcoes = [i for i in ids if i in disponiveis]
    if not opcoes:
        st.info("Nenhuma leitura no recorte.")
        return
    gpi = st.selectbox("Variável", opcoes, format_func=lambda i: f"{i} · {nomes[i]}")
    unid = unidades[gpi]
    if gpi in REVISAR:
        unid = "unidade de origem"
    sufixo = f" ({unid})" if unid else ""
    cfg = plano.loc[plano.id_gpi.eq(gpi)].iloc[0]
    if not cfg.ativo:
        st.warning(cfg.motivo)
    else:
        st.caption(
            f"{cfg.setor} · GPI {gpi} · Janela de 7 dias"
            + (f" e gatilho de {cfg.pontual} leitura(s)" if cfg.pontual else "")
        )
    todas = amostra[amostra.id_gpi == gpi]
    com_lim = todas[todas.avaliada]
    r = todas[
        todas.valor.notna()
        & ~todas.situacao.isin(["Negativo", "Parada", "Batelada duplicada", "Resultado inválido"])
    ].copy()
    x = r.valor
    p_fora = com_lim.fora.mean() * 100
    for col, rotulo, valor, casas in zip(
        st.columns(5),
        ["Mediana", "Média", "Desvio padrão", "Avaliadas", "Fora (%)"],
        [x.median(), x.mean(), x.std(), len(com_lim), p_fora],
        [3, 3, 3, 0, 2],
    ):
        col.metric(rotulo, fmt(valor, casas))
    st.caption(
        f"{len(x)} valores exatos{sufixo} nas estatísticas. {len(com_lim)} de {len(todas)} "
        "resultados avaliáveis para conformidade, incluindo resultados qualificados conclusivos."
    )
    j = dias[dias.id_gpi.eq(gpi) & dias.operacao]
    if cfg.ativo and not j.empty:
        u = j.iloc[-1]
        st.markdown(f"##### Janela em {u.data:%d/%m/%Y} · {u.janela}")
        st.caption(
            f"Fora em 7 dias · {fmt(u.falhas_7,0)} de {fmt(u.amostras_7,0)} ({fmt(u.pct_7)}%)  |  "
            f"Cobertura {'estimada' if u.estimada else 'planejada'} · {fmt(u.cobertura_7)}%  |  "
            f"Fora em 30 dias · {fmt(u.pct_30)}%"
        )
        if j.pct_7.notna().any():
            fig = go.Figure()
            for k, cor in [(7, "#DF6647"), (30, "#307AB0")]:
                fig.add_scatter(
                    x=j.data,
                    y=j[f"pct_{k}"].where(j[f"cobertura_{k}"] >= COBERTURA),
                    name=f"{k} dias",
                    line=dict(color=cor),
                )
            for y in (JUST, ANALISE, CRONICO):
                fig.add_hline(y=y, line_dash="dot", line_color="gray")
            fig.update_yaxes(title="Fora (%)", range=[-2, 103])
            mostrar(fig, 290)
    with st.expander("Leituras e critérios aplicados"):
        tabela(
            todas.sort_values(["data", "batelada"], ascending=False)[
                [
                    "data",
                    "batelada",
                    "original",
                    "produto",
                    "minimo",
                    "maximo",
                    "situacao",
                    "desvio",
                    "sequencia",
                    "alerta",
                    "disparo",
                ]
            ],
            f"leituras_{gpi}",
        )
    if not com_lim.empty:
        st.markdown("##### Comparativo de leituras fora do limite")
        agrupar = st.radio("Comparar por", ["Ano", "Mês", "Semana"], horizontal=True)
        freq, formato = {"Ano": ("Y", "%Y"), "Mês": ("M", "%m/%Y"), "Semana": ("W-SUN", "%d/%m/%y")}[agrupar]
        comp = com_lim.groupby(com_lim.data.dt.to_period(freq)).fora.agg(["mean", "sum", "size"])
        fig = go.Figure(
            go.Bar(
                x=comp.index.start_time.strftime(formato),
                y=100 * comp["mean"],
                marker_color="#EF553B",
                customdata=comp[["sum", "size"]].to_numpy(),
                hovertemplate="%{x} · %{y:.1f}% fora<br>%{customdata[0]} de %{customdata[1]}<extra></extra>",
            )
        )
        fig.update_xaxes(type="category")
        fig.update_yaxes(title_text="Fora (%)", range=[0, 105])
        mostrar(fig, 300)
    if not r.empty:
        corte = x.max()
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
            fig.add_scatter(
                x=[None],
                y=[None],
                mode="lines",
                name=f"{nome}: {fmt(v, 3)}{sufixo}",
                line=dict(color=cor, dash=traco, width=3),
            )
        fig.update_layout(xaxis_title=f"{nomes[gpi]}{sufixo}", yaxis_title="Leituras")
        mostrar(fig)
        st.markdown("##### Evolução mensal")
        r = r.assign(mes=r.data.dt.strftime("%m/%Y"))
        fig = go.Figure(go.Box(x=r.mes, y=r.valor, name="Leituras", boxpoints="outliers"))
        lm = r.groupby("mes", sort=False)[["minimo", "maximo"]].last()
        for col, nome in [("minimo", "Limite mínimo"), ("maximo", "Limite máximo")]:
            if lm[col].notna().any():
                fig.add_scatter(
                    x=lm.index,
                    y=lm[col],
                    name=nome,
                    mode="markers",
                    marker=dict(
                        symbol="line-ew", size=40, color="#EF553B", line=dict(width=3, color="#EF553B")
                    ),
                )
        topo = max(v for v in [corte, lm.maximo.max(), lm.minimo.max()] if pd.notna(v))
        base_y = min(v for v in [x.min(), lm.minimo.min(), lm.maximo.min()] if pd.notna(v))
        folga = (topo - base_y) * 0.05 or 1
        fig.update_yaxes(range=[base_y - folga, topo + folga], title_text=unid or None)
        fig.update_xaxes(type="category")
        mostrar(fig)
        st.caption(
            "Os marcadores indicam os últimos limites disponíveis no mês. A comparação usa o limite de cada leitura."
        )


if visao == "Variável":
    visao_variavel()

if visao == "Detalhes técnicos":
    st.markdown("##### Cadastro e qualidade dos dados")
    st.caption(
        f"{len(plano)} variáveis cadastradas · {plano.ativo.sum()} habilitadas · "
        f"{len(amostra)} registros no recorte · {amostra.avaliada.sum()} avaliáveis"
    )
    if avisos:
        with st.expander(f"Pendências e decisões de cadastro ({len(avisos)})", expanded=True):
            for aviso in avisos:
                st.write(aviso)
    if not dias.operacao.any():
        st.warning("Sem moagem positiva no GPI 12777. As janelas não foram avaliadas.")
    st.markdown("##### Regras efetivas")
    p = plano[plano.id_gpi.isin(ids)].copy()
    p["com_dados"] = p.id_gpi.isin(amostra.id_gpi)
    p["cobertura"] = np.where(p.coletas_dia.isna(), "Estimada", "Plano")
    tabela(
        p[
            [
                "id_gpi",
                "nome",
                "ativo",
                "motivo",
                "com_dados",
                "agregacao",
                "pontual",
                "coletas_dia",
                "cobertura",
                "funcao",
                "unidade",
            ]
        ],
        "regras_oee",
    )
    st.markdown("##### Situação das leituras")
    tabela(amostra.groupby("situacao").size().reset_index(name="Quantidade"))
    with st.expander("Leituras sem avaliação e resultados qualificados"):
        t = amostra[~amostra.avaliada | amostra.op.ne("")].copy()
        t["nome"] = t.id_gpi.map(nomes)
        tabela(
            t[["id_gpi", "nome", "data", "batelada", "original", "situacao", "minimo", "maximo"]],
            "revisao_oee",
        )
    with st.expander("Resumo diário"):
        tabela(dias[dias.recebidas.gt(0) | dias.amostras_7.notna()].round(6), "diario_oee")
