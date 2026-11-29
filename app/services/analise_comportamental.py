"""Retrospective indicators derived from actual wallet movements."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from app.models.enums import ResultadoApostaEnum as Resultado
from app.models.enums import StatusBancaEnum, TipoMovimentacaoEnum as Mov


TERMINAL = {
    Mov.LUCRO: Resultado.GANHA,
    Mov.PREJUIZO: Resultado.PERDIDA,
    Mov.CANCELAMENTO: Resultado.CANCELADA,
}


def _ordenar(eventos):
    if any(evento.data is None for evento in eventos):
        return None
    if len({evento.data for evento in eventos}) != len(eventos):
        return None
    return sorted(eventos, key=lambda evento: evento.data)


def _proporcao(valor):
    return str(valor.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def analisar_sessao(banca, apostas, multiplas, movimentos, comparacao=None):
    if banca.status != StatusBancaEnum.FECHADA or banca.unidade_saldo != "FICHAS":
        return None

    simulacoes = {("simples", a.id): a for a in apostas}
    simulacoes.update({("multipla", m.id): m for m in multiplas})
    entradas = defaultdict(list)
    terminais = defaultdict(list)
    chaves = {}
    movimentos_validos = True
    for mov in movimentos:
        if mov.tipo_movimentacao != Mov.ENTRADA_APOSTA and mov.tipo_movimentacao not in TERMINAL:
            continue
        if (mov.aposta_id is None) == (mov.aposta_multipla_id is None):
            movimentos_validos = False
            continue
        chave = ("simples", mov.aposta_id) if mov.aposta_id is not None else ("multipla", mov.aposta_multipla_id)
        if chave not in simulacoes:
            movimentos_validos = False
            continue
        chaves[mov.id] = chave
        destino = entradas if mov.tipo_movimentacao == Mov.ENTRADA_APOSTA else terminais
        destino[chave].append(mov)

    entradas_validas = {}
    finais_validos = {}
    exposicoes = []
    for chave, simulacao in simulacoes.items():
        movimentos_entrada = entradas[chave]
        movimentos_finais = terminais[chave]
        if len(movimentos_entrada) == 1:
            entrada = movimentos_entrada[0]
            if entrada.valor is not None and entrada.valor > 0 and entrada.valor == simulacao.valor:
                entradas_validas[chave] = entrada
                if entrada.saldo is not None and entrada.saldo >= 0:
                    exposicoes.append(entrada.valor / (entrada.saldo + entrada.valor))
        if len(movimentos_finais) == 1:
            final = movimentos_finais[0]
            if TERMINAL[final.tipo_movimentacao] == simulacao.resultado:
                finais_validos[chave] = final

    sequencia = None
    if simulacoes and movimentos_validos and len(finais_validos) == len(simulacoes):
        resultados = _ordenar([m for m in finais_validos.values() if m.tipo_movimentacao != Mov.CANCELAMENTO])
        if resultados is not None:
            sequencia = atual = 0
            for mov in resultados:
                atual = atual + 1 if mov.tipo_movimentacao == Mov.PREJUIZO else 0
                sequencia = max(sequencia, atual)

    aumentos = pico = entradas_pos_perda = None
    if simulacoes and movimentos_validos and len(entradas_validas) == len(finais_validos) == len(simulacoes):
        eventos = _ordenar([*entradas_validas.values(), *finais_validos.values()])
        if eventos is not None:
            aumentos, pico, entradas_pos_perda = _analisar_ordem(eventos, chaves)

    exposicao_completa = movimentos_validos and bool(simulacoes) and len(exposicoes) == len(simulacoes)
    dados = {
        "aumentos_apos_perdas": aumentos,
        "maior_exposicao_individual": _proporcao(max(exposicoes)) if exposicao_completa else None,
        "exposicao_media": _proporcao(sum(exposicoes) / len(exposicoes)) if exposicao_completa else None,
        "maior_sequencia_perdas": sequencia,
        "maior_exposicao_simultanea": str(pico) if pico is not None else None,
    }
    dados["observacoes"] = _observacoes(banca, dados, comparacao, entradas_pos_perda)
    return dados


def _analisar_ordem(eventos, chaves):
    pendentes = {}
    comprometido = pico = Decimal("0.00")
    perda_anterior = None
    aumentos = entradas_pos_perda = 0
    for mov in eventos:
        chave = chaves[mov.id]
        if mov.tipo_movimentacao == Mov.ENTRADA_APOSTA:
            pendentes[chave] = mov.valor
            comprometido += mov.valor
            pico = max(pico, comprometido)
            if perda_anterior is not None:
                entradas_pos_perda += 1
                if mov.valor > perda_anterior:
                    aumentos += 1
        else:
            valor = pendentes.pop(chave, None)
            if valor is None:
                return None, None, None
            comprometido -= valor
            if mov.tipo_movimentacao == Mov.PREJUIZO:
                perda_anterior = valor
    return aumentos, pico, entradas_pos_perda


AVISO_EDUCATIVO = "As probabilidades são estimativas heurísticas, sem garantia de resultados. As fichas são virtuais e não têm valor monetário."

MOTIVOS_ENCERRAMENTO = {
    "MANUAL": "encerramento manual",
    "META_ATINGIDA": "meta de ganho atingida",
    "LIMITE_PERDA": "limite de perda atingido",
    "SALDO_ESGOTADO": "saldo de fichas esgotado",
    "LIMITE_PERDA_E_SALDO_ESGOTADO": "limite de perda atingido e saldo de fichas esgotado",
}


def _fichas(valor):
    return f"{Decimal(valor):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".") + " fichas"


def _percentual(valor):
    return f"{Decimal(valor) * 100:.2f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def _observacoes(banca, dados, comparacao, entradas_pos_perda):
    observacoes = []
    aumentos = dados["aumentos_apos_perdas"]
    sequencia = dados["maior_sequencia_perdas"]
    perdas = []
    if aumentos:
        registro = "Em 1 nova entrada" if aumentos == 1 else f"Em {aumentos} novas entradas"
        perdas.append(
            f"{registro} após perdas confirmadas, o valor comprometido superou o da perda de referência. "
            "Comprometer mais fichas aumenta o impacto de outra perda. Respeite os limites definidos para a sessão."
        )
    elif aumentos == 0 and entradas_pos_perda:
        perdas.append("As entradas após perdas confirmadas não superaram o valor da perda de referência.")
    if sequencia is not None and sequencia >= 2:
        perdas.append(f"A maior sequência foi de {sequencia} perdas consecutivas; isso não torna um ganho posterior mais provável.")
    elif sequencia == 1 and not perdas:
        perdas.append("A maior sequência foi de 1 perda, sem perdas consecutivas.")
    if perdas:
        observacoes.append(" ".join(perdas))

    exposicao = []
    maxima, media = dados["maior_exposicao_individual"], dados["exposicao_media"]
    pico = dados["maior_exposicao_simultanea"]
    if maxima is not None and media is not None:
        exposicao.append(f"A maior exposição individual foi de {_percentual(maxima)} do saldo disponível, com média de {_percentual(media)}.")
    if pico is not None:
        exposicao.append(f"O pico simultâneo foi de {_fichas(pico)} comprometidas.")
    if exposicao:
        observacoes.append(" ".join(exposicao))

    comparacao = comparacao or {}
    liquido = comparacao.get("resultado_liquido_sessao")
    motivo = MOTIVOS_ENCERRAMENTO.get(getattr(banca, "motivo_encerramento", None))
    fechamento = []
    if liquido is not None:
        fechamento.append(f"Resultado líquido da sessão: {_fichas(liquido)}.")
    if motivo:
        fechamento.append(f"Motivo registrado: {motivo}.")
    if fechamento:
        observacoes.append(" ".join(fechamento))

    observado = comparacao.get("resultado_observado_elegivel")
    esperado = comparacao.get("resultado_esperado_elegivel")
    diferenca = comparacao.get("diferenca_observado_esperado")
    cobertura = comparacao.get("cobertura")
    if observado is not None and esperado is not None and diferenca is not None:
        delta = Decimal(diferenca)
        relacao = f"{_fichas(abs(delta))} {'acima' if delta > 0 else 'abaixo'} do esperado" if delta else "igual ao esperado"
        texto = f"Nas simulações comparáveis, o resultado observado foi {relacao} (observado: {_fichas(observado)}; esperado: {_fichas(esperado)})."
        if cobertura is not None:
            texto += f" A cobertura foi de {_percentual(cobertura)} das simulações liquidadas com ganho ou perda."
        observacoes.append(texto)
    elif cobertura is not None:
        observacoes.append(f"A cobertura foi de {_percentual(cobertura)}. Faltaram dados para comparar o resultado observado com o esperado.")
    else:
        observacoes.append("A comparação estatística ficou indisponível por falta de simulações liquidadas com dados suficientes.")

    lacunas = []
    if aumentos is None:
        lacunas.append("aumentos após perdas")
    if sequencia is None:
        lacunas.append("sequência de perdas")
    if maxima is None:
        lacunas.append("exposição individual")
    if pico is None:
        lacunas.append("exposição simultânea")
    if lacunas:
        observacoes.append("Os registros disponíveis não permitem avaliar " + (", ".join(lacunas[:-1]) + " e " + lacunas[-1] if len(lacunas) > 1 else lacunas[0]) + ".")
    observacoes.append(AVISO_EDUCATIVO)
    return observacoes

