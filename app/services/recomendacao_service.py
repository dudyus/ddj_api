from datetime import datetime
import math

from app.models import Partida, Time


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def calcular_estatisticas(db, partida: Partida, corte: datetime | None = None) -> dict:
    consulta = db.query(Partida).filter(
        Partida.id != partida.id,
        Partida.gols_casa.isnot(None),
        Partida.gols_fora.isnot(None),
    )
    limite = min(partida.data, corte) if partida.data is not None and corte is not None else partida.data or corte
    if limite is not None:
        consulta = consulta.filter(Partida.data < limite)
    partidas = consulta.all()

    stats: dict[int, dict] = {}

    def slot(tid):
        if tid not in stats:
            stats[tid] = {
                "casa_jogos": 0, "casa_gf": 0, "casa_ga": 0, "casa_pts": 0,
                "fora_jogos": 0, "fora_gf": 0, "fora_ga": 0, "fora_pts": 0,
            }
        return stats[tid]

    for p in partidas:
        gc, gf = p.gols_casa, p.gols_fora
        c, f = slot(p.time_casa_id), slot(p.time_fora_id)

        c["casa_jogos"] += 1
        c["casa_gf"] += gc
        c["casa_ga"] += gf

        f["fora_jogos"] += 1
        f["fora_gf"] += gf
        f["fora_ga"] += gc

        if gc > gf:
            c["casa_pts"] += 3
        elif gc < gf:
            f["fora_pts"] += 3
        else:
            c["casa_pts"] += 1
            f["fora_pts"] += 1

    return stats


_LIGA_GF_CASA = 1.55
_LIGA_GF_FORA = 1.20

_DESCONTO_SEM_HISTORICO = 0.6
_ACRESCIMO_SEM_HISTORICO = 1.4


def _media_ataque(soma, jogos, fallback):
    return soma / jogos if jogos > 0 else fallback * _DESCONTO_SEM_HISTORICO


def _media_defesa(soma, jogos, fallback):
    return soma / jogos if jogos > 0 else fallback * _ACRESCIMO_SEM_HISTORICO


def projetar_gols(db, partida: Partida, corte: datetime | None = None) -> tuple[dict, dict, float, float]:
    stats = calcular_estatisticas(db, partida, corte)

    sc = stats.get(partida.time_casa_id, {})
    sf = stats.get(partida.time_fora_id, {})

    casa_gf = _media_ataque(sc.get("casa_gf", 0), sc.get("casa_jogos", 0), _LIGA_GF_CASA)
    fora_ga = _media_defesa(sf.get("fora_ga", 0), sf.get("fora_jogos", 0), _LIGA_GF_CASA)
    fora_gf = _media_ataque(sf.get("fora_gf", 0), sf.get("fora_jogos", 0), _LIGA_GF_FORA)
    casa_ga = _media_defesa(sc.get("casa_ga", 0), sc.get("casa_jogos", 0), _LIGA_GF_FORA)

    exp_casa = (casa_gf + fora_ga) / 2
    exp_fora = (fora_gf + casa_ga) / 2
    return sc, sf, exp_casa, exp_fora


def analisar_partida(db, partida: Partida, corte: datetime | None = None) -> dict:
    time_casa = db.get(Time, partida.time_casa_id)
    time_fora = db.get(Time, partida.time_fora_id)
    nc = time_casa.nome if time_casa else "Casa"
    nf = time_fora.nome if time_fora else "Fora"

    sc, sf, exp_casa, exp_fora = projetar_gols(db, partida, corte)
    exp_total = exp_casa + exp_fora

    diff = exp_casa - exp_fora
    p_casa = _clamp(0.40 + diff * 0.18, 0.08, 0.85)
    p_fora = _clamp(0.30 - diff * 0.18, 0.08, 0.85)
    p_empate = _clamp(1 - p_casa - p_fora, 0.05, 0.50)
    soma = p_casa + p_empate + p_fora
    p_casa, p_empate, p_fora = p_casa / soma, p_empate / soma, p_fora / soma

    prob_por_tipo = {
        "h2h_casa": p_casa,
        "h2h_empate": p_empate,
        "h2h_fora": p_fora,
    }

    for ponto in (1.5, 2.5, 3.5):
        p_over = _clamp(1 / (1 + math.exp(-(exp_total - ponto) * 1.1)), 0.05, 0.95)
        prob_por_tipo[f"gols_over_{ponto}"] = p_over
        prob_por_tipo[f"gols_under_{ponto}"] = 1 - p_over

    return {
        "partida_id": partida.id,
        "time_casa": nc,
        "time_fora": nf,
        "gols_esperados": {
            "casa": round(exp_casa, 2),
            "fora": round(exp_fora, 2),
            "total": round(exp_total, 2),
        },
        "probabilidades": {k: round(v, 4) for k, v in prob_por_tipo.items()},
        "historico": {
            "casa": _resumir_historico(sc, "casa"),
            "fora": _resumir_historico(sf, "fora"),
        },
    }


def _resumir_historico(stats: dict, mando: str) -> dict:
    jogos = stats.get(f"{mando}_jogos", 0)
    gf = stats.get(f"{mando}_gf", 0)
    ga = stats.get(f"{mando}_ga", 0)
    return {
        "jogos": jogos,
        "gols_marcados": gf,
        "gols_sofridos": ga,
        "media_marcados": round(gf / jogos, 2) if jogos else None,
        "media_sofridos": round(ga / jogos, 2) if jogos else None,
    }
