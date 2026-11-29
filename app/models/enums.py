from enum import Enum


class PerfilRiscoEnum(str, Enum):
    CONSERVADOR = "CONSERVADOR"
    MODERADO = "MODERADO"
    AGRESSIVO = "AGRESSIVO"


class TipoMovimentacaoEnum(str, Enum):
    SALDO_INICIAL = "SALDO_INICIAL"
    DEPOSITO = "DEPOSITO"
    SAQUE = "SAQUE"
    ENTRADA_APOSTA = "ENTRADA_APOSTA"
    LUCRO = "LUCRO"
    PREJUIZO = "PREJUIZO"
    CANCELAMENTO = "CANCELAMENTO"


class ResultadoApostaEnum(str, Enum):
    PENDENTE = "PENDENTE"
    GANHA = "GANHA"
    PERDIDA = "PERDIDA"
    CANCELADA = "CANCELADA"


class RiscoRecomendacaoEnum(str, Enum):
    BAIXO = "BAIXO"
    MEDIO = "MEDIO"
    ALTO = "ALTO"


class StatusBancaEnum(str, Enum):
    ATIVA = "ATIVA"
    ENCERRANDO = "ENCERRANDO"
    FECHADA = "FECHADA"


class MotivoEncerramentoEnum(str, Enum):
    META_ATINGIDA = "META_ATINGIDA"
    LIMITE_PERDA = "LIMITE_PERDA"
    SALDO_ESGOTADO = "SALDO_ESGOTADO"
    LIMITE_PERDA_E_SALDO_ESGOTADO = "LIMITE_PERDA_E_SALDO_ESGOTADO"
    MANUAL = "MANUAL"
