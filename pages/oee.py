import re
import math
import unicodedata

import numpy as np
import pandas as pd


# =============================================================================
# MOTOR DE CÁLCULO DO OEE  (início)
# Funções puras: não dependem de Streamlit nem do Google Sheets.
# =============================================================================

# ---------------------------- Configurações ----------------------------------

META_EFICIENCIA_GLOBAL = 0.92      # referência de Eficiência Global (limite alcançável; configurável)
TEMPO_PROGRAMADO_H_DIA = 24.0      # horas programadas por dia presente na base
FIBRA_MIN, FIBRA_MAX, FIBRA_PASSO = 11.00, 16.00, 0.25
REGIMES = {"convencional", "organico"}
KG_POR_SACA = 50.0                 # 12723 está em sacas de 50 kg
TOLERANCIA_REGIME = 0.001          # 12723 >= 99,9% do açúcar do dia => dia 100% convencional
MAX_DIAS_DESVIO_ISOLADO = 2        # até N dias seguidos "convencionais" entre dias orgânicos = desvio
P_MAX_PLAUSIVEL = 2.0              # dia com P acima de 2x a referência é tratado como erro de dado
FIBRA_PLAUSIVEL_MIN, FIBRA_PLAUSIVEL_MAX = 8.0, 25.0   # fibra % cana fora disso é impossível: descartada
HORAS_MIN_RECORDE = 20.0           # recorde de moagem só considera dias com pelo menos 20 h de moagem
REF_ORG_RECORDE = "recorde"        # TCH de referência do orgânico = recorde de moagem do orgânico
REF_ORG_CONVENCIONAL = "convencional"   # TCH de referência do orgânico = mesmo do convencional
PARADAS_TODAS, PARADAS_INDUSTRIA, PARADAS_AGRICOLA = "todas", "industria", "agricola"
TIPO_PROGRAMADA = "PARADA PROGRAMADA"
# Paradas da AGRÍCOLA (mesma regra do MTBF, "paradas externas"); as demais são da INDÚSTRIA
TIPOS_EXTERNOS = ["CLIMA", "INCENDIO ACIDENTAL"]
LOCAIS_EXTERNOS = ["FRENTE DE COLHEITA"]
AREAS_EXTERNAS = ["AGRÍCOLA"]
METODO_TCH_EFETIVO = "tch_efetivo"       # P = 12777 / TCH de referência do regime
METODO_HORAS_MOAGEM = "horas_moagem"     # P = cana / (horas de moagem 10884 x TCH de referência)

# Plano de Produção Industrial (valores padrão da meta de OEE)
PLANO_DISP_INDUSTRIAL = 0.9797
PLANO_DISP_GERAL = 0.8998
PLANO_PERFORMANCE = 1.0
PLANO_META_GLOBAL = 0.90
PLANO_Q_ACUCAR = 0.9302
PLANO_Q_ETANOL = 1.0

CAPACIDADE_TCH_POR_FIBRA = {
    11.00: {"convencional": 712,   "organico": 565.1},
    11.25: {"convencional": 708,   "organico": 562.5},
    11.50: {"convencional": 705,   "organico": 559.9},
    11.75: {"convencional": 702,   "organico": 557.3},
    12.00: {"convencional": 699,   "organico": 554.8},
    12.25: {"convencional": 695,   "organico": 552.2},
    12.50: {"convencional": 692,   "organico": 549.8},
    12.75: {"convencional": 689,   "organico": 547.3},
    13.00: {"convencional": 686,   "organico": 544.8},
    13.25: {"convencional": 683,   "organico": 542.4},
    13.50: {"convencional": 680,   "organico": 540.0},
    13.75: {"convencional": 677,   "organico": 537.6},
    14.00: {"convencional": 674,   "organico": 535.3},
    14.25: {"convencional": 671,   "organico": 532.9},
    14.50: {"convencional": 668,   "organico": 530.6},
    14.75: {"convencional": 665,   "organico": 528.3},
    15.00: {"convencional": 662,   "organico": 526.0},
    15.25: {"convencional": 660,   "organico": 523.7},
    15.50: {"convencional": 657,   "organico": 521.5},
    15.75: {"convencional": 654,   "organico": 519.3},
    16.00: {"convencional": 651,   "organico": 517.1},
}

# Códigos das colunas do CSV/planilha "Desempenho" (o prefixo "2015" do cabeçalho é ignorado)
COLUNAS_POR_CODIGO = {
    "11029": "acucar_total_kg",         # Prod. total de açúcar (kg)
    "13416": "pct_acucar_conv",         # Açúcar ESP/SUP/A400 % (convencional)
    "18019": "pct_acucar_org",          # Açúcar ESP-SUP-ORG % (orgânico)
    "12723": "acucar_conv_sc",          # Prod. açúcar convencional (sc 50 kg)
    "7520":  "etanol_m3",               # Prod. total etanol (m3)
    "2973":  "ef_global_pct",           # Eficiência global (%)
    "10884": "aproveit_moagem_pct",     # Aproveitamento do tempo de moagem (%)
    "12777": "tch_efetivo",             # Cana/hora efetiva (t/h)
    "12513": "cana_t",                  # Cana total moída (t)
    "12726": "ef_etanol_pct",           # Eficiência global - etanol (%)
    "12725": "ef_acucar_pct",           # Eficiência global - açúcar (%)
    "211":   "fibra_pct",               # Fibra % cana
    "19698": "etanol_recuperado_m3",    # Total de etanol recuperado (m3)
    "9452":  "etanol_reclass_l",        # Entrada total de etanol reclassificado (L)
}

_TABELA_TCH_CONV = np.array(
    [CAPACIDADE_TCH_POR_FIBRA[k]["convencional"] for k in sorted(CAPACIDADE_TCH_POR_FIBRA)], dtype=float
)
_TABELA_TCH_ORG = np.array(
    [CAPACIDADE_TCH_POR_FIBRA[k]["organico"] for k in sorted(CAPACIDADE_TCH_POR_FIBRA)], dtype=float
)


# ------------------------- Referência de TCH ---------------------------------

def _normalizar_regime(regime: str) -> str:
    txt = unicodedata.normalize("NFKD", str(regime)).encode("ascii", "ignore").decode().strip().lower()
    if txt not in REGIMES:
        raise ValueError(f"Regime inválido: {regime!r}. Use 'convencional' ou 'organico'.")
    return txt


def _fibra_para_grade(fibra_pct: float) -> float:
    """Arredonda para o múltiplo de 0,25 mais próximo (meio sobe) e limita a [11,00; 16,00]."""
    if fibra_pct is None or (isinstance(fibra_pct, float) and math.isnan(fibra_pct)):
        raise ValueError("fibra_pct não informada (NaN).")
    arredondada = math.floor(float(fibra_pct) / FIBRA_PASSO + 0.5) * FIBRA_PASSO
    return round(min(max(arredondada, FIBRA_MIN), FIBRA_MAX), 2)


def obter_tch_referencia(fibra_pct: float, regime: str) -> float:
    """TCH máximo teórico para a fibra (% cana) e o regime ('convencional' ou 'organico')."""
    regime = _normalizar_regime(regime)
    return float(CAPACIDADE_TCH_POR_FIBRA[_fibra_para_grade(fibra_pct)][regime])


def obter_tch_referencia_ponderado(fibra_pct: float, horas_convencional: float, horas_organico: float) -> float:
    """TCH de referência ponderado pelas horas de cada regime no dia (operação mista)."""
    if horas_convencional < 0 or horas_organico < 0:
        raise ValueError("As horas por regime não podem ser negativas.")
    total = horas_convencional + horas_organico
    if total <= 0:
        raise ValueError("Informe horas_convencional e/ou horas_organico maiores que zero.")
    tch_c = obter_tch_referencia(fibra_pct, "convencional")
    tch_o = obter_tch_referencia(fibra_pct, "organico")
    return (horas_convencional * tch_c + horas_organico * tch_o) / total


def tch_referencia_vetorizado(fibra_pct: pd.Series, fracao_org: pd.Series) -> pd.Series:
    """Versão em série de obter_tch_referencia_ponderado (fracao_org = parcela orgânica, 0 a 1)."""
    f = pd.to_numeric(fibra_pct, errors="coerce").astype(float)
    grade = np.floor(f / FIBRA_PASSO + 0.5) * FIBRA_PASSO
    grade = grade.clip(FIBRA_MIN, FIBRA_MAX)
    idx = np.rint((grade - FIBRA_MIN) / FIBRA_PASSO)
    idx = idx.where(~idx.isna(), 0).astype(int).to_numpy()
    tch_c = pd.Series(_TABELA_TCH_CONV[idx], index=f.index).where(~f.isna())
    tch_o = pd.Series(_TABELA_TCH_ORG[idx], index=f.index).where(~f.isna())
    frac = pd.to_numeric(fracao_org, errors="coerce").clip(0, 1)
    return (1 - frac) * tch_c + frac * tch_o


# ------------------ Reta de regressão TCH × fibra (convencional) ---------------

def ajustar_reta_tch(regime: str = "convencional") -> dict:
    """Ajusta TCH = a + b × fibra pelos pontos da tabela de capacidade. Retorna a, b e r²."""
    regime = _normalizar_regime(regime)
    fibras = np.array(sorted(CAPACIDADE_TCH_POR_FIBRA), dtype=float)
    tch = np.array([CAPACIDADE_TCH_POR_FIBRA[f][regime] for f in sorted(CAPACIDADE_TCH_POR_FIBRA)], dtype=float)
    b, a = np.polyfit(fibras, tch, 1)
    r2 = float(np.corrcoef(fibras, tch)[0, 1] ** 2)
    return {"a": float(a), "b": float(b), "r2": r2, "fibras": fibras, "tch": tch}


RETA_TCH_CONVENCIONAL = ajustar_reta_tch("convencional")


def tch_referencia_reta(fibra_pct):
    """TCH de referência do convencional pela equação da reta (vale também acima de 16% e abaixo de 11%)."""
    return RETA_TCH_CONVENCIONAL["a"] + RETA_TCH_CONVENCIONAL["b"] * pd.to_numeric(fibra_pct, errors="coerce")


def recorde_organico(d: pd.DataFrame, horas_min: float = HORAS_MIN_RECORDE) -> dict:
    """Recorde de moagem (t/h) em dia orgânico = maior cana ÷ horas de moagem, em dias com >= horas_min."""
    x = d[(d["regime_dia"] == "organico") & (d["tempo_moagem_h"] >= horas_min) & (d["cana_t"] > 0)].copy()
    if x.empty:
        return {"tch": float("nan"), "data": None, "top": pd.DataFrame()}
    x["tch_dia"] = x["cana_t"] / x["tempo_moagem_h"]
    top = x.sort_values("tch_dia", ascending=False).head(5)[["Data", "cana_t", "tempo_moagem_h", "tch_dia"]]
    return {"tch": float(top.iloc[0]["tch_dia"]), "data": top.iloc[0]["Data"], "top": top}


def classificar_origem_parada(paradas: pd.DataFrame) -> pd.Series:
    """'agricola' (clima, incêndio, Frente de Colheita, área Agrícola) ou 'industria' (demais)."""
    area = paradas["AREA"].astype(str).str.upper()
    agricola = (
        paradas["Tipo de Parada"].astype(str).str.upper().isin(TIPOS_EXTERNOS)
        | paradas["Localização"].astype(str).str.upper().isin(LOCAIS_EXTERNOS)
        | area.isin(AREAS_EXTERNAS)
    )
    return pd.Series(np.where(agricola, PARADAS_AGRICOLA, PARADAS_INDUSTRIA), index=paradas.index)


def selecionar_falhas(paradas: pd.DataFrame, paradas_consideradas: str = PARADAS_TODAS,
                      incluir_programadas: bool = False) -> pd.DataFrame:
    """Paradas que contam como falha (mesma regra do MTBF): paradas programadas ficam de fora, a menos que
    incluir_programadas; 'industria' / 'agricola' mantém só a origem escolhida."""
    f = paradas
    if not incluir_programadas:
        f = f[f["Tipo de Parada"] != TIPO_PROGRAMADA]
    if paradas_consideradas in (PARADAS_INDUSTRIA, PARADAS_AGRICOLA):
        f = f[classificar_origem_parada(f) == paradas_consideradas]
    return f


def disponibilidade_inerente(horas_operadas: float, horas_parada: float, n_falhas: int) -> dict:
    """Disponibilidade Inerente do MTBF: D = MTBF / (MTBF + MTTR) = Horas operadas / (Horas operadas + Horas de parada)."""
    mtbf = horas_operadas / n_falhas if n_falhas > 0 else float("nan")
    mttr = horas_parada / n_falhas if n_falhas > 0 else float("nan")
    total = horas_operadas + horas_parada
    return {
        "D": horas_operadas / total if total > 0 else float("nan"),
        "horas_operadas": horas_operadas, "horas_parada": horas_parada, "n_falhas": int(n_falhas),
        "MTBF": mtbf, "MTTR": mttr,
    }


def disponibilidade_por(disp_f: pd.DataFrame, falhas_f: pd.DataFrame, chave: str) -> pd.DataFrame:
    """Disponibilidade Inerente por grupo. disp_f precisa de HORAS_OPERADAS e falhas_f de DURACAO_H;
    as duas precisam ter a coluna `chave` (SAFRA, MES, SEMANA, Data ou regime_dia)."""
    ho = disp_f.groupby(chave)["HORAS_OPERADAS"].sum().rename("horas_operadas")
    h = falhas_f.groupby(chave)["DURACAO_H"].agg(["sum", "size"]).rename(columns={"sum": "horas_parada", "size": "n_falhas"})
    t = pd.concat([ho, h], axis=1).fillna(0.0)
    tot = t["horas_operadas"] + t["horas_parada"]
    t["D"] = (t["horas_operadas"] / tot).where(tot > 0)
    return t


def intervalos_entre_falhas(disp_f: pd.DataFrame, falhas_f: pd.DataFrame) -> np.ndarray:
    """Horas OPERADAS entre falhas consecutivas (a 1ª conta desde o início do recorte).
    A posição da falha dentro do dia é proporcional à hora de início (as horas operadas são diárias)."""
    if falhas_f.empty or disp_f.empty:
        return np.array([], dtype=float)
    dd = disp_f.sort_values("Data")
    datas = dd["Data"].to_numpy(dtype="datetime64[ns]")
    ho = dd["HORAS_OPERADAS"].to_numpy(dtype=float)
    acumulado = np.cumsum(ho)
    f = falhas_f.sort_values("INICIO")
    inicio = f["INICIO"].to_numpy(dtype="datetime64[ns]")
    dia = f["INICIO"].dt.normalize().to_numpy(dtype="datetime64[ns]")
    idx = np.searchsorted(datas, dia, side="left")
    antes = np.where(idx > 0, acumulado[np.maximum(idx - 1, 0)], 0.0)
    idx_c = np.minimum(idx, len(datas) - 1)
    no_dia = (idx < len(datas)) & (datas[idx_c] == dia)
    fracao_dia = (inicio - dia) / np.timedelta64(24, "h")
    t = antes + fracao_dia * np.where(no_dia, ho[idx_c], 0.0)
    return np.diff(np.concatenate([[0.0], t]))


# ------------------------- Preparação da base --------------------------------

def padronizar_colunas(df: pd.DataFrame) -> pd.DataFrame:
    """Renomeia '2015 11029 - Prod. total de açúcar (kg)' -> 'acucar_total_kg' (pelo código)."""
    novos = {}
    for col in df.columns:
        if str(col).strip().lower() == "data":
            novos[col] = "Data"
            continue
        m = re.match(r"^\s*\d+\s+(\d+)\s*-", str(col))
        if m and m.group(1) in COLUNAS_POR_CODIGO:
            novos[col] = COLUNAS_POR_CODIGO[m.group(1)]
    out = df.rename(columns=novos)
    faltando = [n for n in ["Data", *COLUNAS_POR_CODIGO.values()] if n not in out.columns
                and n not in ("etanol_recuperado_m3", "ef_etanol_pct", "ef_acucar_pct")]
    if faltando:
        raise ValueError(f"Colunas não encontradas na base de Desempenho: {faltando}")
    return out


def calcular_oee_diario(
    base: pd.DataFrame,
    meta_ef: float = META_EFICIENCIA_GLOBAL,
    zero_como_nao_informado: bool = False,
    max_dias_desvio_isolado: int = MAX_DIAS_DESVIO_ISOLADO,
    metodo_desempenho: str = METODO_HORAS_MOAGEM,
    p_max_plausivel: float = P_MAX_PLAUSIVEL,
    referencia_organico: str = REF_ORG_RECORDE,
) -> pd.DataFrame:
    """Calcula D, P, Q e OEE de cada dia (com todas as colunas auxiliares para consolidar).

    zero_como_nao_informado: se True, um % de açúcar especificado igual a 0 em dia COM produção
    do regime é tratado como não informado (usa o outro percentual ou deixa o açúcar fora do Q do dia).
    max_dias_desvio_isolado: até N dias seguidos com 12723 = 100% do açúcar, entre dias orgânicos,
    são tratados como açúcar orgânico desviado (0 desativa).
    metodo_desempenho: "tch_efetivo" (12777 ÷ TCH de referência) ou "horas_moagem" (método anterior).
    p_max_plausivel: dia com P acima desse valor (x a referência) é descartado do P como erro de dado
    (0 desativa). Valores acima de 1,0 abaixo desse limite continuam valendo (dias de pico).
    A coluna D sai do aproveitamento 10884; na página ela é substituída pela Disponibilidade Inerente do MTBF.
    referencia_organico: "recorde" (recorde de moagem do orgânico nos dados) ou "convencional"
    (mesmo TCH do convencional, pela reta de regressão da fibra).
    """
    d = base.copy().sort_values("Data").reset_index(drop=True)
    num = ["acucar_total_kg", "pct_acucar_conv", "pct_acucar_org", "acucar_conv_sc", "etanol_m3",
           "ef_global_pct", "aproveit_moagem_pct", "cana_t", "fibra_pct", "etanol_reclass_l", "tch_efetivo"]
    for c in num:
        d[c] = pd.to_numeric(d[c], errors="coerce")

    # --- Regime: um dia produz um único regime.
    # 12723 = açúcar que saiu como CONVENCIONAL (sc de 50 kg).
    #   * 12723 = 0 com açúcar produzido ................ dia ORGÂNICO
    #   * 12723 = todo o açúcar do dia .................. dia CONVENCIONAL
    #   * 12723 > 0, mas menor que o açúcar do dia ...... dia ORGÂNICO; o 12723 é açúcar orgânico
    #                                                      que sofreu desvio (não pôde ser classificado)
    #   * 1 a N dias com 12723 = 100% entre dias orgânicos: também desvio (dia ORGÂNICO)
    total_kg = d["acucar_total_kg"].fillna(0).clip(lower=0)
    conv_col_kg = np.minimum((d["acucar_conv_sc"].fillna(0) * KG_POR_SACA).clip(lower=0), total_kg)
    prod = total_kg > 0
    conv_integral = prod & (conv_col_kg > 0) & (conv_col_kg >= total_kg * (1 - TOLERANCIA_REGIME))
    reg = pd.Series(index=d.index, dtype=object)
    reg[prod & conv_integral] = "convencional"
    reg[prod & ~conv_integral] = "organico"

    d["desvio_isolado"] = False
    if max_dias_desvio_isolado > 0 and prod.any():
        pr = pd.DataFrame({"Data": d.loc[prod, "Data"], "reg": reg[prod]})
        pr["run"] = (pr["reg"] != pr["reg"].shift()).cumsum()
        n = len(pr)
        for _, g in pr.groupby("run"):
            if g["reg"].iloc[0] != "convencional" or len(g) > max_dias_desvio_isolado:
                continue
            p0, p1 = pr.index.get_loc(g.index[0]), pr.index.get_loc(g.index[-1])
            if p0 == 0 or p1 == n - 1:
                continue
            ant, prox = pr.iloc[p0 - 1], pr.iloc[p1 + 1]
            if (ant["reg"] == "organico" and prox["reg"] == "organico"
                    and (g["Data"].iloc[0] - ant["Data"]).days <= 3
                    and (prox["Data"] - g["Data"].iloc[-1]).days <= 3):
                reg.loc[g.index] = "organico"
                d.loc[g.index, "desvio_isolado"] = True

    # Dias de moagem sem açúcar (só etanol) herdam o último regime conhecido
    d["regime_herdado"] = reg.isna()
    reg = reg.ffill().bfill()
    d["regime_dia"] = reg
    d["fracao_org"] = (reg == "organico").astype(float)
    d["acucar_kg"] = total_kg
    d["conv_kg"] = np.where(reg == "convencional", total_kg, 0.0)
    d["org_kg"] = np.where(reg == "organico", total_kg, 0.0)
    d["desvio_org_kg"] = np.where((reg == "organico") & prod, conv_col_kg, 0.0)

    # --- Horas de moagem (base: aproveitamento 10884)
    d["D_apontada"] = (d["aproveit_moagem_pct"] / 100.0).clip(0, 1)
    d["tempo_moagem_h"] = d["D_apontada"] * TEMPO_PROGRAMADO_H_DIA

    # --- Fibra: valor impossível é descartado; dias sem medição usam a última fibra conhecida
    fibra_inf = d["fibra_pct"]
    d["fibra_descartada"] = fibra_inf.notna() & ((fibra_inf < FIBRA_PLAUSIVEL_MIN) | (fibra_inf > FIBRA_PLAUSIVEL_MAX))
    fibra_ok = fibra_inf.where(~d["fibra_descartada"])
    d["fibra_faltante"] = fibra_ok.isna()
    d["fibra_usada"] = fibra_ok.ffill().bfill()
    d["fibra_fora_faixa"] = fibra_inf.notna() & ((fibra_inf < FIBRA_MIN) | (fibra_inf > FIBRA_MAX))
    d["fibra_extrapolada"] = d["fibra_fora_faixa"] & ~d["fibra_descartada"]

    # --- TCH de referência: convencional pela reta da fibra; orgânico pelo recorde (ou pela mesma reta)
    tch_conv = tch_referencia_reta(d["fibra_usada"]).clip(lower=1.0)
    rec = recorde_organico(d)
    usar_recorde = referencia_organico == REF_ORG_RECORDE and not math.isnan(rec["tch"])
    d["tch_ref"] = np.where(d["regime_dia"] == "organico", rec["tch"] if usar_recorde else tch_conv, tch_conv)

    # --- Disponibilidade (padrão do motor: aproveitamento 10884). Na página, D vem da
    # Disponibilidade Inerente do MTBF (disponibilidade_por).
    d["tempo_programado_h"] = TEMPO_PROGRAMADO_H_DIA
    d["D"] = d["D_apontada"]

    # --- Desempenho (pode passar de 1,0 em dias de pico)
    # Método padrão: TCH efetivo (12777) comparado com o TCH de referência do regime do dia.
    # As "horas de desempenho" são as horas implícitas no 12777 (cana ÷ 12777) e servem de peso
    # na consolidação: P_período = Σ cana ÷ Σ (horas × TCH de referência).
    if metodo_desempenho == METODO_HORAS_MOAGEM:
        d["horas_p_h"] = d["tempo_moagem_h"].where(d["tempo_moagem_h"] > 0)
    else:
        d["horas_p_h"] = (d["cana_t"] / d["tch_efetivo"]).where((d["tch_efetivo"] > 0) & (d["cana_t"] > 0))
    cap = d["horas_p_h"] * d["tch_ref"]
    p_dia = d["cana_t"] / cap
    d["P_bruto"] = p_dia
    d["p_descartado"] = (p_dia > p_max_plausivel) if p_max_plausivel and p_max_plausivel > 0 else False
    d["p_valido"] = d["horas_p_h"].notna() & ~d["p_descartado"]
    d["cap_teorica_t"] = cap.where(d["p_valido"])
    d["P"] = p_dia.where(d["p_valido"])

    # --- Qualidade: eficiência global
    d["ef_valida"] = d["ef_global_pct"].notna()
    d["ef_clip"] = d["ef_global_pct"].clip(0, 100)
    d["q_global"] = (d["ef_global_pct"] / 100.0 / meta_ef).clip(0, 1)

    # --- Qualidade: etanol
    d["reclass_m3"] = d["etanol_reclass_l"].fillna(0) / 1000.0
    d["etanol_pos_m3"] = d["etanol_m3"].where(d["etanol_m3"] > 0, 0).fillna(0)
    q_et = (1.0 - d["reclass_m3"] / d["etanol_m3"]).clip(lower=0)
    d["q_etanol"] = np.where(d["etanol_m3"] > 0, q_et, 1.0)

    # --- Qualidade: açúcar (% especificado do regime do dia: 13416 convencional, 18019 orgânico)
    qc = (d["pct_acucar_conv"] / 100.0).clip(0, 1)
    qo = (d["pct_acucar_org"] / 100.0).clip(0, 1)
    if zero_como_nao_informado:
        qc = qc.where(~((qc == 0) & (d["conv_kg"] > 0)))
        qo = qo.where(~((qo == 0) & (d["org_kg"] > 0)))
    q_reg = pd.Series(
        np.where(d["regime_dia"] == "convencional", qc.fillna(qo), qo.fillna(qc)), index=d.index
    )                                                    # se só um % foi informado, usa o disponível
    ok = prod & q_reg.notna()
    d["ac_pct_ok"] = ok
    d["ac_qnum_kg"] = np.where(ok, d["acucar_kg"] * q_reg.fillna(0), 0.0)
    d["q_acucar"] = q_reg.where(ok)

    # --- Conformidade: média ponderada pelos volumes (açúcar em t, etanol em m3)
    w_a = np.where(ok, d["acucar_kg"] / 1000.0, 0.0)
    w_e = d["etanol_pos_m3"].to_numpy()
    soma_w = w_a + w_e
    num_conf = w_a * d["q_acucar"].fillna(0).to_numpy() + w_e * d["q_etanol"].to_numpy()
    d["q_conformidade"] = pd.Series(np.where(soma_w > 0, num_conf / np.where(soma_w > 0, soma_w, 1), np.nan), index=d.index)

    d["Q"] = d["q_global"] * d["q_conformidade"]
    d["OEE"] = d["D"] * d["P"] * d["Q"]
    return d


# ------------------------- Consolidação por período --------------------------

def consolidar(d: pd.DataFrame, meta_ef: float = META_EFICIENCIA_GLOBAL, D_externo: float = None) -> dict:
    """Consolida um período somando os totais (nunca média simples de percentuais diários)."""
    nan = float("nan")
    t_prog = d["tempo_programado_h"].sum()
    t_moagem = d["tempo_moagem_h"].sum()
    D = t_moagem / t_prog if t_prog > 0 else nan
    if D_externo is not None:          # na página: Disponibilidade Inerente do MTBF
        D = D_externo

    v = d[d["p_valido"]]
    cap = v["cap_teorica_t"].sum()
    moida_v = v["cana_t"].sum()
    P = moida_v / cap if cap > 0 else nan

    e = d[d["ef_valida"]]
    peso_ef = e["cana_t"].sum()
    ef_pond = (e["ef_clip"] * e["cana_t"]).sum() / peso_ef if peso_ef > 0 else nan
    q_global = min(1.0, max(0.0, ef_pond / 100.0 / meta_ef)) if not math.isnan(ef_pond) else nan

    a = d[d["ac_pct_ok"]]
    kg = a["acucar_kg"].sum()
    q_acucar = a["ac_qnum_kg"].sum() / kg if kg > 0 else nan
    et = d[d["etanol_m3"] > 0]
    vol_et = et["etanol_m3"].sum()
    q_etanol = max(0.0, 1.0 - et["reclass_m3"].sum() / vol_et) if vol_et > 0 else 1.0
    w_a, w_e = kg / 1000.0, vol_et
    if w_a + w_e > 0:
        q_conf = ((w_a * q_acucar if w_a > 0 else 0.0) + w_e * q_etanol) / (w_a + w_e)
    else:
        q_conf = nan
    Q = q_global * q_conf if not (math.isnan(q_global) or math.isnan(q_conf)) else nan
    oee = D * P * Q if not any(math.isnan(x) for x in (D, P, Q)) else nan

    return {
        "D": D, "P": P, "Q": Q, "OEE": oee,
        "q_global": q_global, "q_conformidade": q_conf, "q_acucar": q_acucar, "q_etanol": q_etanol,
        "ef_global_pond_pct": ef_pond,
        "tempo_programado_h": t_prog, "tempo_moagem_h": t_moagem,
        "cana_t": d["cana_t"].sum(), "cana_p_t": moida_v, "capacidade_teorica_t": cap,
        "tch_real": moida_v / v["horas_p_h"].sum() if v["horas_p_h"].sum() > 0 else nan,
        "tch_ref": cap / v["horas_p_h"].sum() if v["horas_p_h"].sum() > 0 else nan,
        "dias_p_descartados": int(d["p_descartado"].sum()),

        "acucar_t": kg / 1000.0, "etanol_m3": vol_et,
        "dias": int(len(d)), "dias_p_maior_1": int((d["P"] > 1.0).sum()),
        "dias_conv": int((d["regime_dia"] == "convencional").sum()),
        "dias_org": int((d["regime_dia"] == "organico").sum()),
        "dias_desvio_isolado": int(d["desvio_isolado"].sum()),
        "desvio_org_t": d["desvio_org_kg"].sum() / 1000.0,
        "acucar_org_t": d["org_kg"].sum() / 1000.0,
    }


def consolidar_por(d: pd.DataFrame, chave: str, meta_ef: float = META_EFICIENCIA_GLOBAL,
                   D_por_grupo: pd.Series = None) -> pd.DataFrame:
    linhas = []
    for k, g in d.groupby(chave, sort=True):
        D_ext = None if D_por_grupo is None else D_por_grupo.get(k, float("nan"))
        linha = consolidar(g, meta_ef, D_ext)
        linha[chave] = k
        linhas.append(linha)
    return pd.DataFrame(linhas)


COLUNAS_PERCENTUAIS = ["aproveit_moagem_pct", "ef_global_pct", "pct_acucar_conv", "pct_acucar_org", "fibra_pct"]


def normalizar_escalas(base: pd.DataFrame):
    """Detecta colunas em % que vieram como fração (0 a 1, ex.: célula formatada como porcentagem
    no Google Sheets devolve 0,25 para 25%) e converte para %. Retorna (base, avisos)."""
    b = base.copy()
    avisos = []
    for col in COLUNAS_PERCENTUAIS:
        if col not in b.columns:
            continue
        x = pd.to_numeric(b[col], errors="coerce")
        v = x.dropna()
        # Percentil 95 (e não o máximo): uma coluna em % real tem valores bem acima de 1, e um
        # lançamento absurdo isolado não impede a detecção de uma coluna inteira em fração.
        if len(v) >= 20 and 0 < v.abs().quantile(0.95) <= 1.0 + 1e-9:
            b[col] = x * 100.0
            avisos.append(f"A coluna '{col}' estava em fração (0 a 1) e foi convertida para %. "
                          "Confira o formato das células na planilha.")
    return b, avisos


def validar_escalas(diario: pd.DataFrame) -> list:
    """Avisos de dados fora de escala que distorcem o cálculo."""
    avisos = []
    com_cana = diario[diario["cana_t"] > 0]
    if len(com_cana) >= 20:
        med = com_cana["cana_t"].median()
        if med < 1000 or med > 40000:
            avisos.append(f"Mediana de cana moída por dia = {med:,.0f} t (esperado de 10.000 a 17.000 t). "
                          "Verifique se a coluna 12513 está em toneladas.".replace(",", "."))
    n_apr = int((diario["aproveit_moagem_pct"] > 100.0001).sum())
    if n_apr > 0:
        avisos.append(f"{n_apr} dia(s) com aproveitamento do tempo de moagem acima de 100% (limitado a 100%).")
    return avisos


def avisos_fibra(diario: pd.DataFrame):
    """(aviso, info) sobre fibra impossível (descartada) e fora de 11–16% (extrapolada pela reta)."""
    n_desc = int(diario["fibra_descartada"].sum())
    n_extra = int(diario["fibra_extrapolada"].sum())
    aviso = (f"{n_desc} dia(s) com fibra impossível (fora de {FIBRA_PLAUSIVEL_MIN:g}% a {FIBRA_PLAUSIVEL_MAX:g}%) "
             "foram descartados; vale a última fibra válida.") if n_desc > 0 else None
    info = (f"{n_extra} dia(s) com fibra fora de 11% a 16%: o TCH de referência foi calculado pela equação da reta."
            ) if n_extra > 0 else None
    return aviso, info


def classificar_safra(data) -> str:
    """Safra = ano civil. Ex.: qualquer data de 2025 = Safra 25."""
    return f"Safra {str(data.year)[-2:]}"

# =============================================================================
# MOTOR DE CÁLCULO DO OEE  (fim)
# =============================================================================


import streamlit as st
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
# Planilhas no Drive (mesmo padrão do MTBF):
#   - "Desempenho"    -> aba "Desempenho"    (indicadores diários; a disponibilidade vem da coluna 10884)
#   - "Paradas_25_26" -> aba "Paradas_25_26" (paradas / falhas)
# Para atualizar, basta acrescentar linhas nas planilhas, mantendo os cabeçalhos.

PLANILHA_DESEMPENHO = "Desempenho"
ABA_DESEMPENHO = "Desempenho"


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


def _parse_data(serie):
    """Aceita número de série do Sheets, AAAA-MM-DD e DD/MM/AAAA."""
    if pd.api.types.is_numeric_dtype(serie):
        return pd.to_datetime(serie, unit="D", origin="1899-12-30", errors="coerce")
    s = serie.astype(str).str.strip()
    out = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    for f in ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y", "%d/%m/%Y %H:%M:%S"):
        out = out.fillna(pd.to_datetime(s, format=f, errors="coerce"))
    return out


# Mesmas planilhas usadas no MTBF: Paradas e Desempenho (a disponibilidade vem do Desempenho)
PLANILHA_PARADAS = "Paradas_25_26"
ABA_PARADAS = "Paradas_25_26"
PLANILHA_DISP = "Desempenho"
ABA_DISP = "Desempenho"
COD_APROVEIT_MOAGEM = "10884"  # código da coluna "Aproveit. tempo Moagem (%)" (o cabeçalho tem quebra de linha)


def _parse_datetime(serie):
    """Aceita AAAA-MM-DD[ HH:MM[:SS]] (com espaço ou 'T') e DD/MM/AAAA[ HH:MM[:SS]]
    sem trocar dia e mês."""
    s_ = serie.astype(str).str.strip().str.replace("T", " ", regex=False)
    formatos = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"]
    out = pd.to_datetime(s_, format=formatos[0], errors="coerce")
    for f in formatos[1:]:
        out = out.fillna(pd.to_datetime(s_, format=f, errors="coerce"))
    return out


def _para_float(serie):
    """Aceita 0,42 / 0.42 / 1.234,5 e números já numéricos."""
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    s = serie.astype(str).str.strip()
    tem_virgula = s.str.contains(",", regex=False)
    s = s.where(~tem_virgula, s.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    return pd.to_numeric(s, errors="coerce")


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
def carregar_desempenho():
    gc = get_gspread_client()
    aba = gc.open(PLANILHA_DESEMPENHO).worksheet(ABA_DESEMPENHO)
    # UNFORMATTED_VALUE: números chegam como números, independentemente do idioma da planilha
    registros = aba.get_all_records(value_render_option="UNFORMATTED_VALUE")
    df = padronizar_colunas(pd.DataFrame(registros))
    df["Data"] = _parse_data(df["Data"]).dt.normalize()
    df = df.dropna(subset=["Data"])
    for col in df.columns:
        if col != "Data":
            df[col] = _para_float(df[col])
    # Um registro por dia (se houver repetição, vale o último lançado)
    df = df.drop_duplicates(subset="Data", keep="last").sort_values("Data").reset_index(drop=True)
    return df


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

    # Usa a coluna "Duração (Horas)" da planilha (aceita 0,42 / 0.42 / 1.234,5), igual ao MTBF.
    # Se estiver vazia/inválida, usa Fim − Início como reserva.
    dur_calc = (df["FIM"] - df["INICIO"]).dt.total_seconds() / 3600
    if "Duração (Horas)" in df.columns:
        df["DURACAO_H"] = _para_float(df["Duração (Horas)"]).fillna(dur_calc)
    else:
        df["DURACAO_H"] = dur_calc
    df = df[df["DURACAO_H"] > 0]

    # Uma parada que atravessa a meia-noite é lançada em duas (ou mais) linhas: une em uma só parada
    # (mesma regra do MTBF; nº de falhas, MTBF e MTTR contam uma vez).
    df = unir_paradas_divididas(df)

    # Mantém as colunas iguais ao que é usado nos indicadores
    df["Início (Data/Hora)"] = df["INICIO"]
    df["Fim (Data/Hora)"] = df["FIM"]
    df["Duração (Horas)"] = df["DURACAO_H"]

    df["DATA_CONVERTIDA"] = df["INICIO"].dt.normalize()

    # "Área / Setor" -> macro-área (antes da barra), igual ao MTBF
    df["AREA"] = df["Área / Setor"].str.split("/").str[0].str.strip()
    df.loc[df["AREA"].str.upper().str.startswith("UTIL"), "AREA"] = "UTILIDADES"
    df.loc[df["AREA"].str.upper().str.startswith("PRODU"), "AREA"] = "PRODUÇÃO"
    return df.sort_values("INICIO").reset_index(drop=True)


@st.cache_data(ttl=300)
def carregar_disponibilidade():
    """Dias efetivos de moagem por dia, a partir de "Aproveit. tempo Moagem (%)" ÷ 100
    (mesmo método do MTBF: planilha Desempenho, coluna 10884)."""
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
    # Mantém 1 registro por dia (igual ao MTBF)
    df = df.drop_duplicates(subset="Data", keep="last").sort_values("Data")
    df["HORAS_OPERADAS"] = df["DIAS_MOAGEM"] * 24
    return df.reset_index(drop=True)


def _chaves_tempo(frame, coluna_data):
    """Cria as chaves de agrupamento (iguais nas bases de disponibilidade e de paradas)."""
    frame["SAFRA"] = frame[coluna_data].apply(classificar_safra)
    frame["MES"] = frame[coluna_data].dt.to_period("M").dt.to_timestamp()
    frame["SEMANA"] = frame[coluna_data].dt.to_period("W-SUN").dt.start_time
    frame["Data"] = frame[coluna_data]
    return frame


base, avisos_escala = normalizar_escalas(carregar_desempenho())
disp = _chaves_tempo(carregar_disponibilidade(), "Data")
paradas = _chaves_tempo(carregar_paradas(), "DATA_CONVERTIDA")


# _________________________ Estilo e cabeçalho _____________________________

st.markdown("""
<style>
[data-testid="stMetricValue"] { font-size: 2.2rem; font-weight: 700; }
[data-testid="stMetricLabel"] p { font-size: 0.95rem; opacity: 0.8; }
.contexto { opacity: 0.65; font-size: 0.9rem; margin-bottom: 0.6rem; }
</style>
""", unsafe_allow_html=True)

st.title("OEE - Overall Equipment Effectiveness")
contexto_ph = st.empty()
avisos_ph = st.container()


# _________________________ Aplicação de Filtros _____________________________

data_min = min(base["Data"].min(), disp["Data"].min(), paradas["DATA_CONVERTIDA"].min()).date()
data_max = max(base["Data"].max(), disp["Data"].max(), paradas["DATA_CONVERTIDA"].max()).date()
safras_disponiveis = sorted(set(base["Data"].apply(classificar_safra)) | set(disp["SAFRA"]) | set(paradas["SAFRA"]))

with st.expander("Filtros"):
    safra_selecionada = st.multiselect("Safra", safras_disponiveis)
    regime_selecionado = st.selectbox("Regime de produção (dia)", ["Todos", "Convencional", "Orgânico"])
    paradas_label = st.selectbox(
        "Paradas consideradas na disponibilidade",
        ["Todas as paradas", "Somente paradas da indústria", "Somente paradas da agrícola"],
        index=1,
    )
    periodo = st.date_input("Período", value=(data_min, data_max), min_value=data_min, max_value=data_max)

with st.expander("Parâmetros de cálculo (avançado)"):
    meta_ef = st.number_input(
        "Meta de Eficiência Global (referência de Qualidade)",
        min_value=0.50, max_value=1.00, value=META_EFICIENCIA_GLOBAL, step=0.01, format="%.2f",
        help="Não é uma meta: é o limite alcançável quando tudo funciona corretamente.",
    )

    st.markdown("**Plano de Produção Industrial (meta de OEE)**")
    pc1, pc2, pc3 = st.columns(3)
    disp_ind_plano = pc1.number_input("Disponibilidade Industrial", 0.0, 1.0, PLANO_DISP_INDUSTRIAL, 0.0001, format="%.4f")
    disp_ger_plano = pc2.number_input("Disponibilidade Geral", 0.0, 1.0, PLANO_DISP_GERAL, 0.0001, format="%.4f")
    perf_plano = pc3.number_input("Performance", 0.0, 2.0, PLANO_PERFORMANCE, 0.0001, format="%.4f")

    qc1, qc2, qc3 = st.columns(3)
    meta_global_plano = qc1.number_input(
        "Meta da Eficiência Global (plano)", 0.0, 1.0, PLANO_META_GLOBAL, 0.01, format="%.4f")
    q_global_plano = min(1.0, meta_global_plano / meta_ef)
    qc1.caption(
        "Q Global = Meta da Eficiência Global (plano) ÷ Meta da Eficiência Global (avançado) "
        f"= {fmt(q_global_plano, 4)}"
    )
    q_acucar_plano = qc2.number_input("Q Açúcar (ESP + SUP + A400)", 0.0, 1.0, PLANO_Q_ACUCAR, 0.0001, format="%.4f")
    q_etanol_plano = qc3.number_input("Q Etanol", 0.0, 1.0, PLANO_Q_ETANOL, 0.0001, format="%.4f")

    qualidade_plano = q_global_plano * q_acucar_plano * q_etanol_plano
    oee_ind_plano = disp_ind_plano * perf_plano * qualidade_plano
    oee_ger_plano = disp_ger_plano * perf_plano * qualidade_plano
    st.caption(f"Qualidade = Q Global × Q Açúcar × Q Etanol = {pct(qualidade_plano, 2)}")
    st.caption(f"OEE Industrial = Disponibilidade Industrial × Performance × Qualidade = {pct(oee_ind_plano, 2)}")
    st.caption(f"OEE Geral = Disponibilidade Geral × Performance × Qualidade = {pct(oee_ger_plano, 2)}")

    meta_manual = st.checkbox("Informar a meta de OEE manualmente (ignora o plano)", value=False)
    meta_oee_manual_pct = st.number_input(
        "Meta de OEE manual (%)", min_value=1.0, max_value=100.0, value=85.0, step=0.5, format="%.1f",
        disabled=not meta_manual,
    )

    st.markdown("**Outros parâmetros**")
    incluir_programadas = st.checkbox("Incluir paradas programadas como falha", value=True)
    ref_org_label = st.selectbox(
        "Referência do desempenho no orgânico",
        ["Recorde de moagem do orgânico", "Mesmo TCH do açúcar convencional"],
    )
    p_max = st.number_input(
        "Descartar do Desempenho dias acima de (× a referência; 0 = não descartar)",
        min_value=0.0, max_value=10.0, value=P_MAX_PLAUSIVEL, step=0.1, format="%.1f",
    )
    max_desvio = st.number_input(
        "Máx. de dias convencionais isolados entre dias orgânicos tratados como desvio do orgânico",
        min_value=0, max_value=5, value=MAX_DIAS_DESVIO_ISOLADO, step=1,
    )
    zero_nao_informado = st.checkbox(
        "Tratar % de açúcar igual a 0 (com produção) como não informado", value=False
    )

if len(periodo) == 2:
    data_inicial, data_final = periodo
else:
    data_inicial, data_final = data_min, data_max

# O regime e o TCH são calculados sobre a base completa (herança de regime/fibra entre dias),
# e só depois filtrados.
paradas_cons = {"Todas as paradas": PARADAS_TODAS, "Somente paradas da indústria": PARADAS_INDUSTRIA,
                "Somente paradas da agrícola": PARADAS_AGRICOLA}[paradas_label]

# Meta de OEE: manual, ou do Plano de Produção conforme as paradas consideradas
if meta_manual:
    meta_oee, nome_meta = meta_oee_manual_pct / 100.0, "Meta manual"
elif paradas_cons == PARADAS_INDUSTRIA:
    meta_oee, nome_meta = oee_ind_plano, "Meta OEE Industrial"
elif paradas_cons == PARADAS_TODAS:
    meta_oee, nome_meta = oee_ger_plano, "Meta OEE Geral"
else:  # somente agrícola: o plano não tem meta para esse recorte
    meta_oee, nome_meta = meta_oee_manual_pct / 100.0, "Meta manual"
meta_oee_pct = meta_oee * 100.0

ref_org = REF_ORG_RECORDE if ref_org_label.startswith("Recorde") else REF_ORG_CONVENCIONAL
diario = calcular_oee_diario(
    base, meta_ef, zero_nao_informado, int(max_desvio), METODO_HORAS_MOAGEM, p_max, ref_org,
)
recorde = recorde_organico(diario)
diario["SAFRA"] = diario["Data"].apply(classificar_safra)
diario["MES"] = diario["Data"].dt.to_period("M").dt.to_timestamp()
diario["SEMANA"] = diario["Data"].dt.to_period("W-SUN").dt.start_time

# Disponibilidade = Disponibilidade Inerente do MTBF: D = MTBF / (MTBF + MTTR) = HO / (HO + horas de parada)
regime_por_data = diario.drop_duplicates("Data").set_index("Data")["regime_dia"]
disp["regime_dia"] = disp["Data"].map(regime_por_data)
paradas["regime_dia"] = paradas["Data"].map(regime_por_data)
falhas_base = selecionar_falhas(paradas, paradas_cons, incluir_programadas)

D_dia = disponibilidade_por(disp, falhas_base, "Data")["D"]
diario["D"] = diario["Data"].map(D_dia)
diario["OEE"] = diario["D"] * diario["P"] * diario["Q"]


def recortar(safras):
    """Aplica período, safra e regime (mesmos filtros do MTBF para a disponibilidade)."""
    ini, fim = pd.Timestamp(data_inicial), pd.Timestamp(data_final)
    d_ = diario[(diario["Data"] >= ini) & (diario["Data"] <= fim)]
    dp_ = disp[(disp["Data"] >= ini) & (disp["Data"] <= fim)]
    f_ = falhas_base[(falhas_base["Data"] >= ini) & (falhas_base["Data"] <= fim)]
    if safras:
        d_, dp_, f_ = d_[d_["SAFRA"].isin(safras)], dp_[dp_["SAFRA"].isin(safras)], f_[f_["SAFRA"].isin(safras)]
    if regime_selecionado != "Todos":
        alvo = {"Convencional": "convencional", "Orgânico": "organico"}[regime_selecionado]
        d_ = d_[d_["regime_dia"] == alvo]
        datas = set(d_["Data"])
        dp_, f_ = dp_[dp_["Data"].isin(datas)], f_[f_["Data"].isin(datas)]
    return d_, dp_, f_


df, disp_f, falhas_f = recortar(safra_selecionada)

with avisos_ph:
    for aviso in avisos_escala + validar_escalas(diario):
        st.warning(aviso)

if df.empty:
    st.info("Sem dados para os filtros selecionados.")
    st.stop()

d_tot = disponibilidade_inerente(disp_f["HORAS_OPERADAS"].sum(), falhas_f["DURACAO_H"].sum(), len(falhas_f))
res = consolidar(df, meta_ef, d_tot["D"])
por_safra = consolidar_por(df, "SAFRA", meta_ef, disponibilidade_por(disp_f, falhas_f, "SAFRA")["D"])
por_regime = consolidar_por(df, "regime_dia", meta_ef, disponibilidade_por(disp_f, falhas_f, "regime_dia")["D"])

COR = {"Disponibilidade": "#636EFA", "Desempenho": "#EF553B", "Qualidade": "#00CC96", "OEE": "#AB63FA"}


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
        x=centros, y=contagem, width=(bordas[1] - bordas[0]) * 0.95, marker_color=COR["Disponibilidade"],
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


def pp(valor_pp):
    """+1,3 pp / -4,0 pp (sinal ASCII para o st.metric colorir a variação)."""
    if valor_pp is None or pd.isna(valor_pp):
        return None
    return f"{'+' if valor_pp >= 0 else '-'}{fmt(abs(valor_pp), 1)} pp"


with contexto_ph:
    txt_safra = ", ".join(safra_selecionada) if safra_selecionada else "todas as safras"
    txt_regime = "todos os regimes" if regime_selecionado == "Todos" else f"regime {regime_selecionado.lower()}"
    st.markdown(
        f'<div class="contexto">{txt_safra} · {txt_regime} · '
        f'{pd.Timestamp(data_inicial).strftime("%d/%m/%Y")} a {pd.Timestamp(data_final).strftime("%d/%m/%Y")} · '
        f'{paradas_label.lower()}</div>',
        unsafe_allow_html=True,
    )


# _________________ Perdas por pilar (alimenta o gráfico em cascata) ___________________

D_, P_, Q_, OEE_ = res["D"], res["P"], res["Q"], res["OEE"]
perdas = {
    "Disponibilidade": (1 - D_) * 100,
    "Desempenho": D_ * (1 - P_) * 100,
    "Qualidade": D_ * P_ * (1 - Q_) * 100,
} if not any(pd.isna(x) for x in (D_, P_, Q_)) else {}


# _________________ Os 4 números que importam ___________________

h1, h2, h3, h4 = st.columns([1.35, 1, 1, 1])

with h1:
    with st.container(border=True):
        st.metric("OEE", pct(OEE_),
                  delta=(pp((OEE_ - meta_oee) * 100) + f" vs {nome_meta.lower()} de {fmt(meta_oee_pct, 1)}%") if not pd.isna(OEE_) else None)
        with st.popover("ⓘ"):
            st.write("""
            OEE = Disponibilidade × Desempenho × Qualidade

            Cada pilar é calculado com os **totais do período** (nunca com a média dos percentuais diários).
            """)

with h2:
    with st.container(border=True):
        st.metric("Disponibilidade", pct(D_, 2))
        st.caption(f"MTBF {fmt(d_tot['MTBF'], 1)} h · MTTR {fmt(d_tot['MTTR'], 2)} h")
        with st.popover("ⓘ"):
            st.write("""
            É a **Disponibilidade Inerente** da página de MTBF, com os mesmos dados e filtros:

            D = MTBF ÷ (MTBF + MTTR) = Horas operadas ÷ (Horas operadas + Horas de parada)

            - Horas operadas = Σ (Aproveitamento do tempo de moagem ÷ 100 × 24) da planilha Desempenho (coluna 2015 10884).
            - Horas de parada = Σ coluna "Duração (Horas)" das paradas (se vazia, fim − início), pelo dia de início.
            - Paradas programadas contam como falha quando o filtro "Incluir paradas programadas como falha" está marcado (padrão).
            - As paradas usadas aparecem na aba "Detalhes técnicos".

            **Paradas consideradas**: todas; somente indústria (exclui clima, incêndio acidental,
            Frente de Colheita e área Agrícola, como "Excluir paradas externas" do MTBF); ou somente agrícola.
            """)

with h3:
    with st.container(border=True):
        st.metric("Desempenho", pct(P_))
        st.caption(f"TCH {fmt(res['tch_real'], 0)} t/h de {fmt(res['tch_ref'], 0)} t/h")
        with st.popover("ⓘ"):
            st.write(f"""
            P = Σ cana moída ÷ Σ (horas de moagem × TCH de referência do dia)

            Horas de moagem = Aproveitamento do tempo de moagem (2015 10884) × 24 h.
            Dias com tempo de moagem zero ficam fora do cálculo de P.

            **TCH de referência**
            - Convencional: equação da reta ajustada à tabela de capacidade,
              TCH = {fmt(RETA_TCH_CONVENCIONAL['a'], 1)} {'−' if RETA_TCH_CONVENCIONAL['b'] < 0 else '+'} {fmt(abs(RETA_TCH_CONVENCIONAL['b']), 2)} × fibra (r² = {fmt(RETA_TCH_CONVENCIONAL['r2'], 4)}).
              Fibra impossível (fora de {FIBRA_PLAUSIVEL_MIN:g}% a {FIBRA_PLAUSIVEL_MAX:g}%) é descartada e vale a última fibra válida.
            - Orgânico: {"recorde de moagem do orgânico nos dados (" + fmt(recorde["tch"], 1) + " t/h)" if ref_org == REF_ORG_RECORDE else "o mesmo TCH do convencional (pela reta)"}.

            Cada dia tem um único regime, definido por 2015 12723 (açúcar convencional, sc 50 kg):
            - 12723 = 0 -> dia orgânico.
            - 12723 igual ao açúcar total do dia -> dia convencional.
            - 12723 menor que o açúcar total, ou 1 a 2 dias isolados entre dias orgânicos -> dia orgânico;
              o valor de 12723 é açúcar orgânico desviado.
            Dias sem açúcar (só etanol) herdam o regime do dia anterior.

            P pode passar de 100% em dias de pico. Só são descartados dias acima do limite configurado.
            """)

with h4:
    with st.container(border=True):
        st.metric("Qualidade", pct(Q_))
        st.caption(f"Q global {pct(res['q_global'], 0)} × conformidade {pct(res['q_conformidade'], 0)}")
        with st.popover("ⓘ"):
            st.write(f"""
            Q = Q global × Q conformidade

            **Q global** = Eficiência global ponderada pela cana moída ÷ meta ({fmt(meta_ef * 100, 0)}%), limitada a 100%.

            **Q conformidade** = média de Q açúcar e Q etanol, ponderada pelos volumes (açúcar em t, etanol em m³).
            - Q açúcar = % de açúcar especificado do regime do dia (2015 13416 convencional, 2015 18019 orgânico).
            - Q etanol = 1 − etanol reclassificado ÷ etanol produzido.
            """)


# _________________ Evolução e onde perdemos ___________________

col_ev, col_wf = st.columns([3, 2])

with col_ev:
    st.markdown("#### Como o OEE evoluiu")
    agrupamento = st.radio("Agrupar por", ["Safra", "Mês", "Semana", "Dia"], horizontal=True,
                           label_visibility="collapsed")
    chave = {"Mês": "MES", "Semana": "SEMANA", "Safra": "SAFRA", "Dia": "Data"}[agrupamento]
    evolucao = consolidar_por(df, chave, meta_ef, disponibilidade_por(disp_f, falhas_f, chave)["D"])
    if chave in ("MES", "SEMANA", "Data"):
        evolucao["Período"] = evolucao[chave].dt.strftime("%m/%Y" if chave == "MES" else "%d/%m/%Y")
    else:
        evolucao["Período"] = evolucao[chave]

    fig = go.Figure()
    for nome, col in [("OEE", "OEE"), ("Disponibilidade", "D"), ("Desempenho", "P"), ("Qualidade", "Q")]:
        fig.add_bar(
            x=evolucao["Período"], y=evolucao[col] * 100, name=nome, marker_color=COR[nome],
            text=[fmt(v * 100, 1) for v in evolucao[col]] if len(evolucao) <= 14 else None,
            textposition="outside",
            visible=True if nome == "OEE" else "legendonly",
        )
    fig.add_hline(y=meta_oee_pct, line_dash="dot", line_color="gray",
                  annotation_text=f"{nome_meta} {fmt(meta_oee_pct, 1)}%", annotation_position="top left")
    fig.update_layout(barmode="group", yaxis_title="%", xaxis_title=None)
    fig.update_xaxes(type="category")
    mostrar(fig, 400)
    st.caption("Clique na legenda para ver Disponibilidade, Desempenho e Qualidade.")

with col_wf:
    st.markdown("#### Onde perdemos")
    if perdas:
        fig = go.Figure(go.Waterfall(
            orientation="v",
            measure=["absolute", "relative", "relative", "relative", "total"],
            x=["Capacidade", "Disponibilidade", "Desempenho", "Qualidade", "OEE"],
            y=[100, -perdas["Disponibilidade"], -perdas["Desempenho"], -perdas["Qualidade"], 0],
            text=["100%"] + [("-" if v >= 0 else "+") + fmt(abs(v), 1) for v in perdas.values()] + [pct(OEE_)],
            textposition="outside",
            decreasing=dict(marker=dict(color="#EF553B")),
            increasing=dict(marker=dict(color="#00CC96")),
            totals=dict(marker=dict(color=COR["OEE"])),
            connector=dict(line=dict(color="gray", dash="dot")),
        ))
        fig.update_layout(yaxis=dict(title="%", range=[0, 108]), showlegend=False)
        mostrar(fig, 400)
        st.caption("Cada barra vermelha é o quanto cada pilar tira do OEE, em pontos percentuais.")
    else:
        st.info("Sem dados suficientes para o gráfico.")


# _________________ Aprofundar (um assunto por aba) ___________________

st.markdown("#### Aprofundar")
aba_d, aba_p, aba_q, aba_r, aba_t = st.tabs(
    ["Disponibilidade", "Desempenho", "Qualidade", "Convencional × Orgânico", "Detalhes técnicos"]
)

with aba_d:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("MTBF", fmt(d_tot["MTBF"], 2, " h"))
    c2.metric("MTTR", fmt(d_tot["MTTR"], 2, " h"))
    c3.metric("Horas operadas", fmt(d_tot["horas_operadas"], 0, " h"))
    c4.metric("Horas de parada", fmt(d_tot["horas_parada"], 0, " h"), help=f"{fmt(d_tot['n_falhas'], 0)} falhas")
    hc1, hc2 = st.columns(2)
    with hc1:
        st.markdown("##### Tempo operado entre falhas")
        histograma_referencias(intervalos_entre_falhas(disp_f, falhas_f), "Horas operadas entre falhas", d_tot["MTBF"])
    with hc2:
        st.markdown("##### Duração das paradas")
        histograma_referencias(falhas_f["DURACAO_H"], "Duração da parada (h)", d_tot["MTTR"])

with aba_p:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Desempenho", pct(P_))
    c2.metric("TCH real", fmt(res["tch_real"], 1, " t/h"))
    c3.metric("TCH de referência", fmt(res["tch_ref"], 1, " t/h"))
    c4.metric("Dias com P acima de 100%", fmt(res["dias_p_maior_1"], 0),
              help="Dias de pico; contam normalmente no período." + (
                  f" {res['dias_p_descartados']} dia(s) descartado(s) como erro de dado." if res["dias_p_descartados"] else ""))
    tch = evolucao[["Período", "tch_real", "tch_ref"]]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=tch["Período"], y=tch["tch_ref"], name="Referência (máximo teórico)",
                             mode="lines+markers", line=dict(dash="dash", color="gray")))
    fig.add_trace(go.Scatter(x=tch["Período"], y=tch["tch_real"], name="TCH real",
                             mode="lines+markers", line=dict(color=COR["Desempenho"])))
    fig.update_layout(yaxis_title="t/h")
    fig.update_xaxes(type="category")
    mostrar(fig, 340)
    with st.expander("Como o TCH de referência é definido"):
        reta = RETA_TCH_CONVENCIONAL
        grade = np.linspace(10.0, 18.0, 81)
        tch_reta = reta["a"] + reta["b"] * grade
        dentro = (grade >= FIBRA_MIN) & (grade <= FIBRA_MAX)
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=reta["tch"], y=reta["fibras"], mode="markers", name="Tabela de capacidade (convencional)",
                                 marker=dict(size=8, color=COR["Disponibilidade"])))
        fig.add_trace(go.Scatter(x=tch_reta[dentro], y=grade[dentro], mode="lines", name="Reta de regressão",
                                 line=dict(color=COR["Desempenho"], width=3)))
        fig.add_trace(go.Scatter(x=tch_reta[~dentro], y=grade[~dentro], mode="markers", name="Extensão da reta (fora de 11–16%)",
                                 marker=dict(size=4, color=COR["Desempenho"]), hoverinfo="skip"))
        extra = diario[diario["fibra_extrapolada"] & (diario["regime_dia"] == "convencional")]
        if not extra.empty:
            fig.add_trace(go.Scatter(x=extra["tch_ref"], y=extra["fibra_usada"], mode="markers", name="Dias extrapolados",
                                     marker=dict(size=9, symbol="diamond-open", color="#00CC96")))
        sinal = "−" if reta["b"] < 0 else "+"
        fig.add_annotation(
            xref="paper", yref="paper", x=0.98, y=0.98, showarrow=False, align="right",
            text=f"TCH = {fmt(reta['a'], 1)} {sinal} {fmt(abs(reta['b']), 2)} × fibra<br>r² = {fmt(reta['r2'], 4)}",
            bgcolor="rgba(255,255,255,0.7)", font=dict(color="black"),
        )
        fig.update_layout(xaxis_title="TCH (t/h)", yaxis_title="Fibra (% cana)")
        mostrar(fig, 360)
        st.caption(
            f"Orgânico: {'recorde de moagem de ' + fmt(recorde['tch'], 1) + ' t/h' + (' em ' + recorde['data'].strftime('%d/%m/%Y') if recorde['data'] is not None else '') if ref_org == REF_ORG_RECORDE else 'mesmo TCH do convencional (pela reta)'}."
        )

with aba_q:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Qualidade", pct(Q_))
    c2.metric("Q global", pct(res["q_global"]), help=f"Eficiência global ponderada: {fmt(res['ef_global_pond_pct'], 1)}%")
    c3.metric("Q açúcar | Q etanol", f"{pct(res['q_acucar'])} | {pct(res['q_etanol'])}")
    c4.metric("Volume", f"{fmt(res['acucar_t'], 0)} t | {fmt(res['etanol_m3'], 0)} m³", help="Açúcar | etanol")
    fig = go.Figure()
    for nome, col, cor in [("Q global", "q_global", "#00CC96"), ("Q açúcar", "q_acucar", "#FFA15A"),
                           ("Q etanol", "q_etanol", "#19D3F3"), ("Q conformidade", "q_conformidade", "#AB63FA")]:
        fig.add_bar(
            x=evolucao["Período"], y=evolucao[col] * 100, name=nome, marker_color=cor,
            text=[fmt(v * 100, 1) for v in evolucao[col]] if len(evolucao) <= 14 else None,
            textposition="outside",
        )
    fig.update_layout(barmode="group", yaxis_title="%")
    fig.update_xaxes(type="category")
    mostrar(fig, 360)

with aba_r:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Dias Convencional | Orgânico", f"{fmt(res['dias_conv'], 0)} | {fmt(res['dias_org'], 0)}",
              help="Um regime por dia; dias só de etanol herdam o regime anterior.")
    pct_desvio = res["desvio_org_t"] / res["acucar_org_t"] if res["acucar_org_t"] > 0 else None
    c2.metric("Açúcar orgânico desviado", fmt(res["desvio_org_t"], 0, " t"),
              help=f"{pct(pct_desvio)} do açúcar dos dias orgânicos. Em dia orgânico não se produz convencional: "
                   "o 12723 diferente de zero é orgânico que sofreu desvio.")
    c3.metric("Dias de desvio isolado", fmt(res["dias_desvio_isolado"], 0),
              help="Dias 100% 'convencionais' entre dias orgânicos, tratados como orgânico desviado.")
    c4.metric("Recorde de moagem orgânico", fmt(recorde["tch"], 1, " t/h"),
              help=(f"Em {recorde['data'].strftime('%d/%m/%Y')} (dias com {HORAS_MIN_RECORDE:g} h ou mais). "
                    + ("É a referência do orgânico." if ref_org == REF_ORG_RECORDE else "Não está sendo usado como referência."))
              if recorde["data"] is not None else None)
    pr = por_regime.copy()
    pr["Regime"] = pr["regime_dia"].map({"convencional": "Convencional", "organico": "Orgânico"})
    fig = go.Figure()
    for nome, col in [("OEE", "OEE"), ("Disponibilidade", "D"), ("Desempenho", "P"), ("Qualidade", "Q")]:
        fig.add_bar(x=pr["Regime"], y=pr[col] * 100, name=nome, marker_color=COR[nome],
                    text=[fmt(v * 100, 1) for v in pr[col]], textposition="outside")
    fig.update_layout(barmode="group", yaxis_title="%")
    mostrar(fig, 360)

with aba_t:
    # ---- Paradas usadas no cálculo da Disponibilidade (obedecem a todos os filtros da página)
    st.subheader("Paradas Utilizadas no Cálculo da Disponibilidade")
    st.caption(
        "Mesma base do indicador de Disponibilidade: respeita período, safra, regime, "
        "'Paradas consideradas na disponibilidade' e 'Incluir paradas programadas como falha'."
    )
    if falhas_f.empty:
        st.info("Nenhuma parada para os filtros selecionados.")
    else:
        colunas_paradas = [
            c for c in ["INICIO", "FIM", "Localização", "Área / Setor", "AREA", "Tipo de Parada",
                        "DURACAO_H", "Descrição da Ocorrência", "SAFRA", "regime_dia"]
            if c in falhas_f.columns
        ]
        tabela_paradas = falhas_f[colunas_paradas].rename(columns={
            "INICIO": "Início", "FIM": "Fim", "Localização": "Equipamento", "AREA": "Macro-área",
            "DURACAO_H": "Duração (h)", "Descrição da Ocorrência": "Descrição",
            "SAFRA": "Safra", "regime_dia": "Regime",
        })
        st.dataframe(tabela_paradas, hide_index=True, height=400)
        st.caption(
            f"{fmt(len(falhas_f), 0)} parada(s) | "
            f"Soma da duração: {fmt(falhas_f['DURACAO_H'].sum(), 1, ' h')} "
            f"(igual às Horas de parada do indicador) | "
            f"Horas operadas: {fmt(disp_f['HORAS_OPERADAS'].sum(), 0, ' h')}"
        )

    aviso_fibra, info_fibra = avisos_fibra(diario)
    fibra_fora = diario[diario["fibra_fora_faixa"]].copy()
    st.subheader(f"Dias com Fibra Fora de 11% a 16% ({fmt(len(fibra_fora), 0)})")
    if aviso_fibra:
        st.warning(aviso_fibra)
    if info_fibra:
        st.info(info_fibra)
    if fibra_fora.empty:
        st.info("Nenhum dia com fibra fora da faixa de 11% a 16%.")
    else:
        st.caption("Considera toda a base, sem os filtros da página.")
        fibra_fora["Tratamento"] = np.where(fibra_fora["fibra_descartada"], "Descartada (impossível)", "Extrapolada pela reta")
        st.dataframe(
            fibra_fora[["Data", "fibra_pct", "fibra_usada", "Tratamento", "regime_dia", "tch_ref", "cana_t"]]
            .rename(columns={"fibra_pct": "Fibra informada (%)", "fibra_usada": "Fibra usada (%)",
                             "regime_dia": "Regime", "tch_ref": "TCH ref (t/h)", "cana_t": "Cana moída (t)"}),
            hide_index=True, height=300,
        )

    st.subheader("Auditar o Cálculo de um Dia")
    dia_auditado = st.date_input("Dia", value=df["Data"].max().date(), min_value=data_min, max_value=data_max, key="dia_auditoria")
    linha = diario[diario["Data"] == pd.Timestamp(dia_auditado)]
    if linha.empty:
        st.info("Dia sem registro na base.")
    else:
        x = linha.iloc[0]
        passos = [
            ("Cana moída (t)", fmt(x["cana_t"], 2)),
            ("Aproveitamento do tempo de moagem 10884 (%)", fmt(x["aproveit_moagem_pct"], 2)),
            ("Horas de moagem = aproveitamento × 24 (h)", fmt(x["tempo_moagem_h"], 3)),
            ("Disponibilidade D do dia (inerente: HO ÷ (HO + horas de parada))", fmt(x["D"], 4)),
            ("Regime do dia", str(x["regime_dia"])),
            ("Fibra informada 211 (%)", fmt(x["fibra_pct"], 4)),
            ("Fibra usada (%)", fmt(x["fibra_usada"], 4) + (" (informada descartada)" if x["fibra_descartada"] else "")),
            ("TCH de referência (t/h)", fmt(x["tch_ref"], 1)),
            ("Horas usadas no desempenho (h)", fmt(x["horas_p_h"], 3)),
            ("Capacidade teórica = horas × TCH ref (t)", fmt(x["horas_p_h"] * x["tch_ref"], 1)),
            ("P do dia = cana ÷ capacidade", fmt(x["P_bruto"], 4)),
            ("Descartado como erro de dado?", "Sim" if x["p_descartado"] else "Não"),
        ]
        st.table(pd.DataFrame(passos, columns=["Passo", "Valor"]).set_index("Passo"))

    st.subheader("Maiores Desempenhos Diários (para conferir dados)")
    st.dataframe(
        df.sort_values("P_bruto", ascending=False)[
            ["Data", "regime_dia", "cana_t", "tch_efetivo", "aproveit_moagem_pct", "tch_ref", "P_bruto", "p_descartado"]
        ].head(20),
        hide_index=True,
    )

    st.subheader("Distribuição do OEE Diário")
    validos = df[df["OEE"].notna() & (df["tempo_moagem_h"] >= 12)]
    fig = px.histogram(validos, x=validos["OEE"] * 100, nbins=40, labels={"x": "OEE (%)"})
    fig.update_layout(xaxis_title="OEE (%)", yaxis_title="Quantidade de dias")
    mostrar(fig, 300)
    st.caption("Dias com 12 h ou mais de moagem.")

    st.subheader("Cálculo Diário do OEE")
    colunas_dia = [
        "Data", "regime_dia", "desvio_org_kg", "fibra_usada", "tch_ref", "tempo_moagem_h", "cana_t",
        "D", "P", "q_global", "q_acucar", "q_etanol", "q_conformidade", "Q", "OEE",
    ]
    st.dataframe(df[colunas_dia], height=400, hide_index=True)

    st.subheader("Consolidação por Safra")
    st.dataframe(por_safra, height=300, hide_index=True)

    st.subheader("Base de Desempenho (planilha)")
    st.dataframe(base, height=400, hide_index=True)
