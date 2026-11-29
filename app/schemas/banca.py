from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field, model_validator


class CriarBanca(BaseModel):
    usuario_id: int
    saldo_inicial: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    stop_loss: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    meta_diaria: Decimal = Field(gt=0, max_digits=12, decimal_places=2)

    @model_validator(mode="after")
    def limite_nao_supera_saldo(self):
        if self.stop_loss > self.saldo_inicial:
            raise ValueError("Limite de perda não pode superar o saldo inicial")
        return self


class EditarBanca(BaseModel):
    stop_loss: Optional[float] = None
    meta_diaria: Optional[float] = None


class MovimentarBanca(BaseModel):
    valor: float
