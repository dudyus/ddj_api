from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as Row
import unittest

from app.models.enums import ResultadoApostaEnum as Resultado, StatusBancaEnum, TipoMovimentacaoEnum as Mov
from app.services.analise_comportamental import analisar_sessao


class AnaliseComportamentalTests(unittest.TestCase):
    def setUp(self):
        self.banca = Row(status=StatusBancaEnum.FECHADA, unidade_saldo="FICHAS")
        self.inicio = datetime(2026, 1, 1)

    def aposta(self, id, valor, resultado):
        return Row(id=id, valor=Decimal(valor), resultado=resultado)

    def movimento(self, id, minuto, aposta, tipo, saldo=None, multipla=False):
        return Row(
            id=id, data=None if minuto is None else self.inicio + timedelta(minutes=minuto),
            aposta_id=None if multipla else aposta.id, aposta_multipla_id=aposta.id if multipla else None,
            tipo_movimentacao=tipo, valor=aposta.valor, saldo=Decimal(saldo) if saldo is not None else None,
        )

    def test_simples_multipla_cancelamento_e_quatro_indicadores(self):
        simples = self.aposta(1, 20, Resultado.PERDIDA)
        multipla = self.aposta(1, 10, Resultado.PERDIDA)
        cancelada = self.aposta(2, 25, Resultado.CANCELADA)
        movimentos = [
            self.movimento(1, 1, multipla, Mov.ENTRADA_APOSTA, 90, multipla=True),
            self.movimento(2, 2, simples, Mov.ENTRADA_APOSTA, 70),
            self.movimento(3, 3, multipla, Mov.PREJUIZO, multipla=True),
            self.movimento(4, 4, cancelada, Mov.ENTRADA_APOSTA, 45),
            self.movimento(5, 5, cancelada, Mov.CANCELAMENTO),
            self.movimento(6, 6, simples, Mov.PREJUIZO),
        ]
        dados = analisar_sessao(self.banca, [simples, cancelada], [multipla], reversed(movimentos))
        self.assertEqual(dados["aumentos_apos_perdas"], 1)
        self.assertEqual(dados["maior_exposicao_individual"], "0.3571")
        self.assertEqual(dados["exposicao_media"], "0.2265")
        self.assertEqual(dados["maior_sequencia_perdas"], 2)
        self.assertEqual(dados["maior_exposicao_simultanea"], "45.00")
        texto = " ".join(dados["observacoes"])
        for trecho in ("Em 1 nova entrada", "2 perdas consecutivas", "35,71%", "22,65%", "45,00 fichas", "limites"):
            self.assertIn(trecho, texto)

    def test_entrada_antes_da_perda_e_depois_sem_aumento(self):
        primeira = self.aposta(1, 10, Resultado.PERDIDA)
        anterior = self.aposta(2, 20, Resultado.GANHA)
        posterior = self.aposta(3, 10, Resultado.PERDIDA)
        movimentos = [
            self.movimento(1, 1, primeira, Mov.ENTRADA_APOSTA, 90),
            self.movimento(2, 2, anterior, Mov.ENTRADA_APOSTA, 70),
            self.movimento(3, 3, primeira, Mov.PREJUIZO),
            self.movimento(4, 4, posterior, Mov.ENTRADA_APOSTA, 60),
            self.movimento(5, 5, anterior, Mov.LUCRO),
            self.movimento(6, 6, posterior, Mov.PREJUIZO),
        ]
        dados = analisar_sessao(self.banca, [primeira, anterior, posterior], [], movimentos)
        self.assertEqual(dados["aumentos_apos_perdas"], 0)
        self.assertEqual(dados["maior_sequencia_perdas"], 1)
        self.assertIn("não superaram", " ".join(dados["observacoes"]))

    def test_dados_ausentes_ou_mesmo_horario(self):
        aposta = self.aposta(1, 10, Resultado.PERDIDA)
        entrada = self.movimento(1, 1, aposta, Mov.ENTRADA_APOSTA, 90)
        for hora in (None, 1):
            final = self.movimento(2, hora, aposta, Mov.PREJUIZO)
            dados = analisar_sessao(self.banca, [aposta], [], [entrada, final])
            self.assertIsNone(dados["aumentos_apos_perdas"])
            self.assertIsNone(dados["maior_exposicao_simultanea"])
            self.assertEqual(dados["exposicao_media"], "0.1000")
        dados = analisar_sessao(self.banca, [aposta], [], [])
        self.assertIsNone(dados["maior_sequencia_perdas"])
        self.assertIsNone(dados["maior_exposicao_individual"])
        texto = " ".join(dados["observacoes"])
        self.assertIn("não permitem avaliar", texto)
        self.assertIn("indisponível", texto)
        self.assertNotIn("0 fichas", texto)
        self.assertNotIn("0%", texto)

    def test_observacoes_de_resultado_cobertura_e_encerramento(self):
        self.banca.motivo_encerramento = "LIMITE_PERDA"
        for observado, diferenca, relacao in [
            ("10.00", "6.00", "6,00 fichas acima"),
            ("-10.00", "-14.00", "14,00 fichas abaixo"),
            ("4.00", "0.00", "igual ao esperado"),
        ]:
            with self.subTest(relacao=relacao):
                comparacao = {
                    "resultado_liquido_sessao": "-20.00",
                    "resultado_observado_elegivel": observado,
                    "resultado_esperado_elegivel": "4.00",
                    "diferenca_observado_esperado": diferenca,
                    "cobertura": "0.5000",
                }
                dados = analisar_sessao(self.banca, [], [], [], comparacao)
                texto = " ".join(dados["observacoes"])
                for trecho in (relacao, "50%", "-20,00 fichas", "limite de perda atingido"):
                    self.assertIn(trecho, texto)
        dados = analisar_sessao(self.banca, [], [], [], {"cobertura": "0.0000"})
        self.assertIn("cobertura foi de 0%", " ".join(dados["observacoes"]))

    def test_sessao_monetaria_legada(self):
        self.banca.unidade_saldo = "LEGADO_MONETARIO"
        self.assertIsNone(analisar_sessao(self.banca, [], [], []))

