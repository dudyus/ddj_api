"""Capture model inputs at registration and compare settled virtual results."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from app.models import Partida
from app.models.enums import ResultadoApostaEnum, StatusBancaEnum
from app.services.recomendacao_service import analisar_partida


def calcular_valor_esperado(probabilidade: Decimal, multiplicador: Decimal, fichas: Decimal) -> Decimal:
    """Binary net expectation, rounded once to a hundredth of a virtual chip."""
    if not probabilidade.is_finite() or not Decimal(0) <= probabilidade <= Decimal(1):
        raise ValueError("Probabilidade deve estar entre 0 e 1")
    if not multiplicador.is_finite() or multiplicador <= 1:
        raise ValueError("Multiplicador inválido")
    if not fichas.is_finite() or fichas <= 0:
        raise ValueError("Quantidade de fichas inválida")
    esperado = (fichas * (probabilidade * multiplicador - 1)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP,
    )
    return esperado if esperado else Decimal("0.00")


def _registro(multiplicador: Decimal, fichas: Decimal | None, registro: datetime) -> dict:
    return {
        "multiplicador": str(multiplicador),
        "fichas_comprometidas": str(fichas) if fichas is not None else None,
        "registrado_em": registro.isoformat(),
        "probabilidade_estimada": None,
        "modelo": None,
        "versao_modelo": None,
        "origem": None,
        "estimado_em": None,
        "valor_esperado_liquido": None,
        "motivo_indisponibilidade": None,
    }


def registrar_multipla(multiplicador: Decimal, fichas: Decimal, registro: datetime) -> dict:
    dados = _registro(multiplicador, fichas, registro)
    dados["motivo_indisponibilidade"] = "SEM_PROBABILIDADE_CONJUNTA"
    return dados


def estimar_selecao(
    db, partida_id: int | None, selecao: str, multiplicador: Decimal,
    registro: datetime, fichas: Decimal | None = None, *, analises: dict | None = None,
) -> dict:
    dados = _registro(multiplicador, fichas, registro)
    if partida_id is None:
        dados["motivo_indisponibilidade"] = "SIMULACAO_MANUAL"
        return dados

    partida = db.get(Partida, partida_id)
    corte = registro.replace(tzinfo=None)
    if (partida is None or partida.data is None or partida.data <= corte
            or partida.gols_casa is not None or partida.gols_fora is not None):
        dados["motivo_indisponibilidade"] = "PARTIDA_FORA_DO_CONTEXTO_PRE_JOGO"
        return dados

    if analises is None:
        analises = {}
    if partida_id not in analises:
        analises[partida_id] = analisar_partida(db, partida, corte)
    analise = analises[partida_id]
    valor = analise["probabilidades"].get(selecao)
    if valor is None:
        dados["motivo_indisponibilidade"] = "SELECAO_SEM_ESTIMATIVA"
        return dados
    if not all(amostra["jogos"] for amostra in analise["historico"].values()):
        dados["motivo_indisponibilidade"] = "HISTORICO_INSUFICIENTE"
        return dados

    probabilidade = Decimal(str(valor)).quantize(Decimal("0.0001"))
    esperado = calcular_valor_esperado(probabilidade, multiplicador, fichas) if fichas is not None else None
    return {
        **dados,
        "probabilidade_estimada": str(probabilidade),
        "modelo": "heuristica_gols_casa_fora",
        "versao_modelo": "1",
        "origem": "placares_historicos_base_local",
        "estimado_em": registro.isoformat(),
        "valor_esperado_liquido": str(esperado) if esperado is not None else None,
        "motivo_indisponibilidade": "SEM_FICHAS_INDIVIDUAIS" if fichas is None else None,
    }


def comparar_sessao(banca, apostas, multiplas) -> dict | None:
    if banca.status != StatusBancaEnum.FECHADA or banca.unidade_saldo != "FICHAS":
        return None

    liquidadas = [
        simulacao for simulacao in [*apostas, *multiplas]
        if simulacao.resultado in (ResultadoApostaEnum.GANHA, ResultadoApostaEnum.PERDIDA)
    ]
    esperado, observado = Decimal("0.00"), Decimal("0.00")
    elegiveis = 0
    for simulacao in liquidadas:
        registro = simulacao.estimativa_registro or {}
        valor = registro.get("valor_esperado_liquido")
        if valor is None or simulacao.lucro_prejuizo is None:
            continue
        esperado += Decimal(valor)
        observado += simulacao.lucro_prejuizo
        elegiveis += 1

    referencia = banca.saldo_referencia if banca.saldo_referencia is not None else banca.saldo_inicial
    resultado_sessao = banca.saldo_atual - referencia
    cobertura = (Decimal(elegiveis) / len(liquidadas)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP,
    ) if liquidadas else None

    return {
        "resultado_liquido_sessao": str(resultado_sessao),
        "resultado_observado_elegivel": str(observado) if elegiveis else None,
        "resultado_esperado_elegivel": str(esperado) if elegiveis else None,
        "diferenca_observado_esperado": str(observado - esperado) if elegiveis else None,
        "simulacoes_calculaveis": elegiveis,
        "simulacoes_sem_dados": len(liquidadas) - elegiveis,
        "cobertura": str(cobertura) if cobertura is not None else None,
    }

