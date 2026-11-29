"""Isolated wallet and session rules using a per-test in-memory SQLite database."""

import os
import unittest
from unittest.mock import patch

os.environ["DATABASE_URL"] = "sqlite://"

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import main
from app.database import Base
from app.models.enums import MotivoEncerramentoEnum, ResultadoApostaEnum, StatusBancaEnum, TipoMovimentacaoEnum
from app.models.historico_banca import HistoricoBanca
from app.models.usuario import Usuario
from app.schemas.aposta import CriarAposta, ResultadoAposta
from app.schemas.aposta_multipla import CriarApostaMultipla, ItemMultiplaInput, ResultadoApostaMultipla
from app.schemas.banca import CriarBanca, EditarBanca, MovimentarBanca
from pydantic import ValidationError


class WalletRulesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.session_patch = patch.object(main, "SessionLocal", self.factory)
        self.session_patch.start()
        self.db = self.factory()
        user = Usuario(nome="Test user", email="wallet-tests@example.invalid", senha="unused")
        self.db.add(user)
        self.db.commit()
        self.user_id = user.id

    def tearDown(self):
        self.db.close()
        self.session_patch.stop()
        self.engine.dispose()

    def payload(self, *, initial=100, target=40, stop=30):
        return CriarBanca(
            usuario_id=self.user_id,
            saldo_inicial=initial,
            meta_diaria=target,
            stop_loss=stop,
        )

    def create_wallet(self, **kwargs):
        return main.criar_banca(self.payload(**kwargs), self.user_id)["banca"]

    def create_bet(self, wallet_id, *, stake=10, odds=2):
        return main.criar_aposta(
            CriarAposta(
                banca_id=wallet_id,
                usuario_id=self.user_id,
                tipo_aposta="simulação de teste",
                odd=odds,
                valor=stake,
            ),
            self.user_id,
        )

    def set_bet_result(self, bet_id, result):
        return main.resultado_aposta(bet_id, ResultadoAposta(resultado=result), self.user_id)

    def test_create_wallet_valid_and_reject_invalid_limits(self):
        wallet = self.create_wallet(initial=100, target=25, stop=100)
        self.assertEqual(wallet["unidade_saldo"], "FICHAS")
        self.assertEqual(wallet["saldo_referencia"], 100)
        self.assertEqual(wallet["status"], "ATIVA")
        opening = self.db.query(HistoricoBanca).filter(HistoricoBanca.banca_id == wallet["id"]).one()
        self.assertEqual(opening.tipo_movimentacao, TipoMovimentacaoEnum.SALDO_INICIAL)
        self.assertEqual(float(opening.saldo), 100)
        for values in (
            {"initial": 0},
            {"target": 0},
            {"stop": 0},
            {"initial": 50, "stop": 51},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.payload(**values)
        with self.assertRaises(ValidationError):
            CriarBanca(usuario_id=self.user_id, saldo_inicial=0.001, meta_diaria=1, stop_loss=1)

    def test_deposits_withdrawals_and_limit_edits_are_blocked(self):
        wallet = self.create_wallet()
        for operation in (main.depositar_banca, main.sacar_banca):
            with self.subTest(operation=operation.__name__), self.assertRaises(HTTPException) as err:
                operation(wallet["id"], MovimentarBanca(valor=5), self.user_id)
            self.assertEqual(err.exception.status_code, 409)
        with self.assertRaises(HTTPException) as err:
            main.editar_banca(wallet["id"], EditarBanca(meta_diaria=99), self.user_id)
        self.assertEqual(err.exception.status_code, 409)
        saved = self.db.get(main.Banca, wallet["id"])
        self.assertEqual(float(saved.meta_diaria), 40)
        self.assertEqual(float(saved.saldo_referencia), 100)

    def test_second_open_wallet_is_rejected_without_replacing_first(self):
        first = self.create_wallet()
        with self.assertRaises(HTTPException) as err:
            main.criar_banca(self.payload(), self.user_id)
        self.assertEqual(err.exception.status_code, 409)
        self.db.expire_all()
        saved = self.db.get(main.Banca, first["id"])
        self.assertEqual(saved.status, StatusBancaEnum.ATIVA)

    def test_wallet_records_cannot_be_deleted_through_account_deletion(self):
        wallet = self.create_wallet()
        with self.assertRaises(HTTPException) as err:
            main.deletar_usuario(self.user_id, self.user_id)
        self.assertEqual(err.exception.status_code, 409)
        self.assertIsNotNone(self.db.get(main.Banca, wallet["id"]))

    def test_pending_stake_is_committed_but_not_realized_loss(self):
        wallet = self.create_wallet()
        bet = self.create_bet(wallet["id"], stake=25)["aposta"]
        saved = self.db.get(main.Banca, wallet["id"])
        view = main._serializar_banca(saved)
        self.assertEqual(view["saldo_atual"], 75)
        self.assertEqual(view["saldo_comprometido"], 25)
        self.assertEqual(view["saldo_total"], 100)
        self.assertEqual(view["resultado_realizado"], 0)
        self.assertEqual(saved.status, StatusBancaEnum.ATIVA)
        self.set_bet_result(bet["id"], "PERDIDA")
        self.db.expire_all()
        saved = self.db.get(main.Banca, wallet["id"])
        self.assertEqual(main._serializar_banca(saved)["resultado_realizado"], -25)

    def test_target_closes_without_pending_simulations(self):
        wallet = self.create_wallet(target=10)
        bet = self.create_bet(wallet["id"], stake=10, odds=2)["aposta"]
        result = self.set_bet_result(bet["id"], "GANHA")
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["motivo_encerramento"], "META_ATINGIDA")
        self.assertIsNotNone(result["banca"]["data_encerramento"])
        self.assertIsNotNone(result["banca"]["data_fechamento"])
        self.assertEqual(result["banca"]["saldo_referencia"], 100)
        with self.assertRaises(HTTPException) as err:
            self.set_bet_result(bet["id"], "GANHA")
        self.assertEqual(err.exception.status_code, 409)

    def test_target_starts_irreversible_closing_while_another_simulation_is_pending(self):
        wallet = self.create_wallet(target=10)
        winning = self.create_bet(wallet["id"], stake=10, odds=2)["aposta"]
        pending = self.create_bet(wallet["id"], stake=5, odds=2)["aposta"]
        first = self.set_bet_result(winning["id"], "GANHA")
        self.assertEqual(first["banca"]["status"], "ENCERRANDO")
        self.assertEqual(first["banca"]["motivo_encerramento"], "META_ATINGIDA")
        self.assertEqual(first["banca"]["saldo_comprometido"], 5)
        with self.assertRaises(HTTPException):
            self.create_bet(wallet["id"])
        with self.assertRaises(HTTPException):
            main.criar_banca(self.payload(), self.user_id)
        final = self.set_bet_result(pending["id"], "CANCELADA")
        self.assertEqual(final["banca"]["status"], "FECHADA")
        self.assertEqual(final["banca"]["motivo_encerramento"], "META_ATINGIDA")
        self.assertEqual(final["banca"]["resultado_realizado"], 10)

    def test_loss_limit_closes_after_realized_loss(self):
        wallet = self.create_wallet(stop=20)
        bet = self.create_bet(wallet["id"], stake=20)["aposta"]
        result = self.set_bet_result(bet["id"], "PERDIDA")
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["motivo_encerramento"], "LIMITE_PERDA")

    def test_exhausted_balance_closes_after_last_committed_stake_loses(self):
        wallet = self.create_wallet(stop=100)
        bet = self.create_bet(wallet["id"], stake=100)["aposta"]
        pending = self.db.get(main.Banca, wallet["id"])
        self.assertEqual(pending.status, StatusBancaEnum.ATIVA)
        result = self.set_bet_result(bet["id"], "PERDIDA")
        self.assertEqual(result["banca"]["saldo_atual"], 0)
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["motivo_encerramento"], "LIMITE_PERDA_E_SALDO_ESGOTADO")

    def test_manual_close_waits_for_pending_and_closes_after_last_settlement(self):
        wallet = self.create_wallet()
        bet = self.create_bet(wallet["id"])["aposta"]
        closing = main.fechar_banca(wallet["id"], self.user_id)["banca"]
        self.assertEqual(closing["status"], "ENCERRANDO")
        self.assertEqual(closing["motivo_encerramento"], "MANUAL")
        with self.assertRaises(HTTPException):
            self.create_bet(wallet["id"])
        result = self.set_bet_result(bet["id"], "GANHA")
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["motivo_encerramento"], "MANUAL")

    def test_manual_close_without_pending_is_immediate_and_cannot_reopen(self):
        wallet = self.create_wallet()
        closed = main.fechar_banca(wallet["id"], self.user_id)["banca"]
        self.assertEqual(closed["status"], "FECHADA")
        self.assertEqual(closed["motivo_encerramento"], "MANUAL")
        self.assertEqual(main.fechar_banca(wallet["id"], self.user_id)["banca"]["status"], "FECHADA")
        new_wallet = self.create_wallet()
        self.assertNotEqual(new_wallet["id"], wallet["id"])
        self.db.expire_all()
        self.assertEqual(self.db.get(main.Banca, wallet["id"]).status, StatusBancaEnum.FECHADA)

    def test_cancel_last_simple_pending_refunds_stake_and_finishes_closing_session(self):
        wallet = self.create_wallet()
        bet = self.create_bet(wallet["id"], stake=15)["aposta"]
        main.fechar_banca(wallet["id"], self.user_id)
        result = self.set_bet_result(bet["id"], "CANCELADA")
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["saldo_atual"], 100)
        self.assertEqual(result["banca"]["resultado_realizado"], 0)
        self.assertEqual(result["aposta"]["lucro_prejuizo"], 0)
        rows = self.db.query(HistoricoBanca).filter(HistoricoBanca.aposta_id == bet["id"]).all()
        self.assertEqual([r.tipo_movimentacao for r in rows], [TipoMovimentacaoEnum.ENTRADA_APOSTA, TipoMovimentacaoEnum.CANCELAMENTO])
        self.assertEqual(float(rows[-1].saldo), 100)

    def test_multiple_cancel_refunds_once_and_preserves_item_audit(self):
        wallet = self.create_wallet()
        created = main.criar_aposta_multipla(
            CriarApostaMultipla(
                banca_id=wallet["id"],
                usuario_id=self.user_id,
                valor=20,
                itens=[
                    ItemMultiplaInput(tipo_aposta="seleção A", odd=2),
                    ItemMultiplaInput(tipo_aposta="seleção B", odd=3),
                ],
            ),
            self.user_id,
        )["multipla"]
        main.fechar_banca(wallet["id"], self.user_id)
        result = main.resultado_aposta_multipla(created["id"], ResultadoApostaMultipla(resultado="CANCELADA"), self.user_id)
        self.assertEqual(result["banca"]["status"], "FECHADA")
        self.assertEqual(result["banca"]["saldo_atual"], 100)
        self.assertEqual(result["multipla"]["resultado"], "CANCELADA")
        self.assertEqual([i["resultado"] for i in result["multipla"]["itens"]], ["CANCELADA", "CANCELADA"])
        rows = self.db.query(HistoricoBanca).filter(HistoricoBanca.aposta_multipla_id == created["id"]).all()
        self.assertEqual([r.tipo_movimentacao for r in rows], [TipoMovimentacaoEnum.ENTRADA_APOSTA, TipoMovimentacaoEnum.CANCELAMENTO])

    def test_multiple_profit_updates_available_and_realized_balance_once(self):
        wallet = self.create_wallet(target=30)
        created = main.criar_aposta_multipla(
            CriarApostaMultipla(
                banca_id=wallet["id"],
                usuario_id=self.user_id,
                valor=10,
                itens=[
                    ItemMultiplaInput(tipo_aposta="seleção A", odd=2),
                    ItemMultiplaInput(tipo_aposta="seleção B", odd=2),
                ],
            ),
            self.user_id,
        )["multipla"]
        for item in created["itens"]:
            result = main.resultado_item_multipla(
                created["id"], item["id"], ResultadoApostaMultipla(resultado="GANHA"), self.user_id
            )
        self.assertEqual(result["multipla"]["resultado"], "GANHA")
        self.assertEqual(result["banca"]["saldo_atual"], 130)
        self.assertEqual(result["banca"]["saldo_referencia"], 100)
        self.assertEqual(result["banca"]["resultado_realizado"], 30)
        self.assertEqual(result["banca"]["status"], "FECHADA")


if __name__ == "__main__":
    unittest.main()
