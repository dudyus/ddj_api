from datetime import datetime

from sqlalchemy import (
    Column,
    Integer,
    String,
    Numeric,
    DateTime,
    ForeignKey,
    Enum,
    Index,
    text,
)

from sqlalchemy.orm import relationship

from app.database import Base
from app.models.enums import StatusBancaEnum, MotivoEncerramentoEnum


class Banca(Base):
    __tablename__ = "banca"
    __table_args__ = (
        Index(
            "uq_banca_usuario_sessao_aberta",
            "usuario_id",
            unique=True,
            postgresql_where=text("status IN ('ATIVA', 'ENCERRANDO')"),
            sqlite_where=text("status IN ('ATIVA', 'ENCERRANDO')"),
        ),
    )

    id = Column(Integer, primary_key=True)

    usuario_id = Column(
        Integer,
        ForeignKey("usuario.id"),
        nullable=False
    )

    saldo_inicial = Column(Numeric(12, 2), nullable=False)
    saldo_atual = Column(Numeric(12, 2), nullable=False)
    saldo_referencia = Column(Numeric(12, 2), nullable=True)

    meta_diaria = Column(Numeric(12, 2))
    stop_loss = Column(Numeric(12, 2))

    status = Column(
        Enum(StatusBancaEnum),
        nullable=False,
        default=StatusBancaEnum.ATIVA
    )

    data_criacao = Column(
        DateTime,
        default=datetime.utcnow
    )

    data_fechamento = Column(DateTime, nullable=True)
    data_encerramento = Column(DateTime, nullable=True)
    motivo_encerramento = Column(Enum(MotivoEncerramentoEnum), nullable=True)
    unidade_saldo = Column(String(24), nullable=False, default="LEGADO_MONETARIO")

    usuario = relationship(
        "Usuario",
        back_populates="bancas"
    )

    apostas = relationship(
        "Aposta",
        back_populates="banca"
    )

    apostas_multiplas = relationship(
        "ApostaMultipla",
        back_populates="banca"
    )
