import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from tests import test_wallet

from app import main
from app.models import Partida, Time
from app.models.aposta import Aposta
from app.models.aposta_multipla import ApostaMultipla
from app.models.enums import ResultadoApostaEnum, StatusBancaEnum
from app.schemas.aposta import CriarAposta, ResultadoAposta
from app.schemas.aposta_multipla import CriarApostaMultipla, ItemMultiplaInput, ResultadoApostaMultipla
from app.services.valor_esperado import calcular_valor_esperado, comparar_sessao


class CalculoTests(unittest.TestCase):
    def test_expectativa_positiva_negativa_nula_e_extremos(self):
        for p, esperado in [("0.60", "2"), ("0.40", "-2"), ("0.50", "0"), ("0", "-10"), ("1", "10")]:
            with self.subTest(probabilidade=p):
                self.assertEqual(calcular_valor_esperado(Decimal(p), Decimal(2), Decimal(10)), Decimal(esperado))

    def test_arredondamento_de_empates_em_ambos_os_sinais(self):
        for p, esperado in [("0.5025", "0.01"), ("0.4975", "-0.01")]:
            self.assertEqual(calcular_valor_esperado(Decimal(p), Decimal(2), Decimal(1)), Decimal(esperado))

    def test_arredondamento_normaliza_zero_negativo(self):
        esperado = calcular_valor_esperado(Decimal("0.4999"), Decimal(2), Decimal(1))
        self.assertEqual(str(esperado), "0.00")

    def test_probabilidades_invalidas(self):
        for p in ["-0.001", "1.001", "NaN", "Infinity"]:
            with self.subTest(probabilidade=p), self.assertRaises(ValueError):
                calcular_valor_esperado(Decimal(p), Decimal(2), Decimal(10))


class RetrospectivaTests(unittest.TestCase):
    setUp = test_wallet.WalletRulesTests.setUp
    tearDown = test_wallet.WalletRulesTests.tearDown
    payload = test_wallet.WalletRulesTests.payload
    create_wallet = test_wallet.WalletRulesTests.create_wallet

    def preparar_partidas(self):
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        casa, fora = Time(nome="Mandante"), Time(nome="Visitante")
        self.db.add_all([casa, fora])
        self.db.flush()
        historico = Partida(
            time_casa_id=casa.id, time_fora_id=fora.id, data=agora - timedelta(days=2),
            gols_casa=2, gols_fora=1,
        )
        futura_com_placar = Partida(
            time_casa_id=casa.id, time_fora_id=fora.id, data=agora + timedelta(days=1),
            gols_casa=8, gols_fora=0,
        )
        alvo = Partida(time_casa_id=casa.id, time_fora_id=fora.id, data=agora + timedelta(days=2))
        self.db.add_all([historico, futura_com_placar, alvo])
        self.db.commit()
        return historico, alvo

    def simples(self, carteira, partida=None, selecao="h2h_casa"):
        resposta = main.criar_aposta(CriarAposta(
            banca_id=carteira["id"], usuario_id=self.user_id, partida_id=partida,
            tipo_aposta=selecao, odd=2, valor=Decimal(10),
        ), self.user_id)
        self.assertNotIn("estimativa_registro", resposta["aposta"])
        return self.db.get(Aposta, resposta["aposta"]["id"])

    def multipla(self, carteira, alvo):
        resposta = main.criar_aposta_multipla(CriarApostaMultipla(
            banca_id=carteira["id"], usuario_id=self.user_id, valor=Decimal(10),
            itens=[
                ItemMultiplaInput(partida_id=alvo.id, tipo_aposta="h2h_casa", odd=2),
                ItemMultiplaInput(partida_id=alvo.id, tipo_aposta="gols_over_2.5", odd=2),
            ],
        ), self.user_id)
        return self.db.get(ApostaMultipla, resposta["multipla"]["id"])

    def test_snapshot_usa_apenas_dados_pre_registro_e_permanece_imutavel(self):
        historico, alvo = self.preparar_partidas()
        carteira = self.create_wallet()
        aposta = self.simples(carteira, alvo.id)
        registro = aposta.estimativa_registro
        self.assertEqual(registro["probabilidade_estimada"], "0.5800")
        self.assertEqual(registro["valor_esperado_liquido"], "1.60")
        self.assertEqual(registro["fichas_comprometidas"], "10.00")
        self.assertEqual(registro["multiplicador"], "2.00")
        self.assertEqual(registro["versao_modelo"], "1")
        self.assertEqual(registro["origem"], "placares_historicos_base_local")
        self.assertTrue(registro["estimado_em"].endswith("+00:00"))

        historico.gols_casa = 0
        self.db.commit()
        nova = self.simples(carteira, alvo.id)
        self.assertNotEqual(nova.estimativa_registro["probabilidade_estimada"], registro["probabilidade_estimada"])

        main.resultado_aposta(aposta.id, ResultadoAposta(resultado="GANHA"), self.user_id)
        self.db.expire_all()
        self.assertEqual(aposta.estimativa_registro, registro)

    def test_manual_codigo_desconhecido_partida_passada_e_historico_insuficiente(self):
        historico, alvo = self.preparar_partidas()
        carteira = self.create_wallet()
        for partida, selecao, motivo in [
            (None, "h2h_casa", "SIMULACAO_MANUAL"),
            (alvo.id, "texto livre", "SELECAO_SEM_ESTIMATIVA"),
            (historico.id, "h2h_casa", "PARTIDA_FORA_DO_CONTEXTO_PRE_JOGO"),
        ]:
            with self.subTest(motivo=motivo):
                r = self.simples(carteira, partida, selecao).estimativa_registro
                self.assertEqual(r["motivo_indisponibilidade"], motivo)
                self.assertIsNone(r["probabilidade_estimada"])
                self.assertIsNone(r["valor_esperado_liquido"])
        historico.gols_fora = None
        self.db.commit()
        r = self.simples(carteira, alvo.id).estimativa_registro
        self.assertEqual(r["motivo_indisponibilidade"], "HISTORICO_INSUFICIENTE")
        self.assertIsNone(r["valor_esperado_liquido"])

    def test_multipla_sem_estimativa_conjunta_preserva_multiplicador_original(self):
        _, alvo = self.preparar_partidas()
        multipla = self.multipla(self.create_wallet(), alvo)
        registro = multipla.estimativa_registro
        self.assertEqual(registro["motivo_indisponibilidade"], "SEM_PROBABILIDADE_CONJUNTA")
        self.assertIsNone(registro["probabilidade_estimada"])
        self.assertIsNone(registro["valor_esperado_liquido"])
        item = multipla.itens[0]
        amostra = item.estimativa_registro
        self.assertIsNotNone(amostra["probabilidade_estimada"])
        self.assertIsNone(amostra["fichas_comprometidas"])
        self.assertIsNone(amostra["valor_esperado_liquido"])

        main.remover_item_multipla(multipla.id, item.id, self.user_id)
        self.db.expire_all()
        self.assertEqual(multipla.odd_total, Decimal(2))
        self.assertEqual(multipla.estimativa_registro, registro)
        self.assertEqual(registro["multiplicador"], "4.00")
        self.assertEqual(item.estimativa_registro, amostra)

    def test_comparacao_cobertura_parcial_canceladas_pendentes_e_legado(self):
        _, alvo = self.preparar_partidas()
        carteira = self.create_wallet(initial=100, target=90, stop=90)
        elegivel = self.simples(carteira, alvo.id)
        manual = self.simples(carteira)
        cancelada = self.simples(carteira, alvo.id)
        pendente = self.simples(carteira, alvo.id)
        multipla = self.multipla(carteira, alvo)
        for aposta, resultado in [(elegivel, "GANHA"), (manual, "PERDIDA"), (cancelada, "CANCELADA")]:
            main.resultado_aposta(aposta.id, ResultadoAposta(resultado=resultado), self.user_id)
        main.resultado_item_multipla(
            multipla.id, multipla.itens[0].id, ResultadoApostaMultipla(resultado="PERDIDA"), self.user_id,
        )
        banca = self.db.get(main.Banca, carteira["id"])
        self.assertIsNone(comparar_sessao(banca, [], []))

        main.resultado_aposta(pendente.id, ResultadoAposta(resultado="CANCELADA"), self.user_id)
        main.fechar_banca(banca.id, self.user_id)
        # Represent a pre-feature settled record without populating an estimate.
        antiga = Aposta(banca_id=banca.id, usuario_id=self.user_id, resultado=ResultadoApostaEnum.PERDIDA)
        self.db.add(antiga)
        self.db.commit()
        sessao = main.historico_bancas(self.user_id, self.user_id)["historico"][0]
        dados = sessao["comparacao_retrospectiva"]
        self.assertIsNone(sessao["apostas"][-1]["estimativa_registro"])
        self.assertEqual(dados, {
            "resultado_liquido_sessao": "-10.00",
            "resultado_observado_elegivel": "10.00",
            "resultado_esperado_elegivel": "1.60",
            "diferenca_observado_esperado": "8.40",
            "simulacoes_calculaveis": 1,
            "simulacoes_sem_dados": 3,
            "cobertura": "0.2500",
        })
        # Defensive handling of a pending row in a legacy closed session.
        self.db.expire_all()
        self.assertEqual(banca.status, StatusBancaEnum.FECHADA)
        pendente.resultado = ResultadoApostaEnum.PENDENTE
        self.assertEqual(comparar_sessao(banca, [elegivel, manual, cancelada, pendente, antiga], [multipla]), dados)
        banca.unidade_saldo = "LEGADO_MONETARIO"
        self.assertIsNone(comparar_sessao(banca, [elegivel], []))

    def test_cobertura_sem_estimativas_e_sem_simulacoes_liquidadas(self):
        carteira = self.create_wallet()
        simples = self.simples(carteira)
        main.resultado_aposta(simples.id, ResultadoAposta(resultado="PERDIDA"), self.user_id)
        main.fechar_banca(carteira["id"], self.user_id)
        banca = self.db.get(main.Banca, carteira["id"])
        self.db.refresh(simples)
        dados = comparar_sessao(banca, [simples], [])
        self.assertEqual(dados["cobertura"], "0.0000")
        self.assertIsNone(dados["resultado_observado_elegivel"])
        self.assertIsNone(dados["resultado_esperado_elegivel"])
        self.assertIsNone(comparar_sessao(banca, [], [])["cobertura"])

