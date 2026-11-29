import os
import bcrypt
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Request
from sqlalchemy.exc import IntegrityError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from dotenv import load_dotenv

load_dotenv()

from app.database import SessionLocal as _SessionLocal
from app.models.usuario import Usuario
from app.schemas.cadastro import Cadastro
from app.schemas.login import Login
from app.models.pergunta import Pergunta
from app.models.anamnese import Anamnese
from app.models.resposta_usuario import RespostaUsuario
from app.schemas.anamnese import AnamneseSchema
from app.models.alternativa import Alternativa

from app.models.banca import Banca
from app.models.aposta import Aposta
from app.models.aposta_multipla import ApostaMultipla, ItemApostaMultipla
from app.models.historico_banca import HistoricoBanca
from app.models.partida import Partida
from app.models.time import Time
from app.models.enums import (
    StatusBancaEnum,
    ResultadoApostaEnum,
    TipoMovimentacaoEnum,
    PerfilRiscoEnum,
    MotivoEncerramentoEnum,
)
from app.schemas.banca import CriarBanca, EditarBanca, MovimentarBanca
from app.schemas.aposta import CriarAposta, ResultadoAposta
from app.schemas.aposta_multipla import CriarApostaMultipla, ResultadoApostaMultipla
from app.schemas.usuario import EditarNome, EditarEmail, AlterarSenha, EditarFoto

from app.services.football_data_service import buscar_partidas
from app.services.recomendacao_service import analisar_partida, projetar_gols
from app.services.odds_service import buscar_odds
from app.services.analise_comportamental import analisar_sessao
from app.services.valor_esperado import comparar_sessao, estimar_selecao, registrar_multipla

# ── JWT ────────────────────────────────────────────────────────────────────────
JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-MUDE-EM-PRODUCAO")
JWT_ALGORITHM = "HS256"

_bearer = HTTPBearer()


def _criar_token(usuario_id: int) -> str:
    return jwt.encode({"sub": str(usuario_id)}, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _get_usuario_logado(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> int:
    try:
        payload = jwt.decode(
            credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM]
        )
        return int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Token inválido ou expirado")


# ── Bcrypt ─────────────────────────────────────────────────────────────────────
def _hash_senha(senha: str) -> str:
    return bcrypt.hashpw(senha.encode(), bcrypt.gensalt()).decode()


def _verificar_senha(senha: str, hash_salvo: str) -> bool:
    """Verifica senha; migra plaintext → bcrypt automaticamente na primeira vez."""
    if hash_salvo.startswith("$2b$") or hash_salvo.startswith("$2a$"):
        return bcrypt.checkpw(senha.encode(), hash_salvo.encode())
    # Senha antiga em plaintext: compara e re-hasheia
    return hash_salvo == senha


def _verificar_e_migrar(db, usuario: Usuario, senha: str) -> bool:
    hash_salvo = usuario.senha
    if hash_salvo.startswith("$2b$") or hash_salvo.startswith("$2a$"):
        return bcrypt.checkpw(senha.encode(), hash_salvo.encode())
    if hash_salvo == senha:
        usuario.senha = _hash_senha(senha)
        db.commit()
        return True
    return False


# ── Rate limiter ───────────────────────────────────────────────────────────────
limiter = Limiter(key_func=get_remote_address)

# ── App ────────────────────────────────────────────────────────────────────────
app = FastAPI()
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Retain the existing route style while ensuring request-scoped SQLAlchemy
# sessions are released even when a handler raises an exception.
_request_sessions: ContextVar[list | None] = ContextVar("request_sessions", default=None)


def SessionLocal():
    session = _SessionLocal()
    sessions = _request_sessions.get()
    if sessions is not None:
        sessions.append(session)
    return session


@app.middleware("http")
async def close_request_sessions(request: Request, call_next):
    sessions = []
    token = _request_sessions.set(sessions)
    try:
        return await call_next(request)
    finally:
        for session in sessions:
            session.close()
        _request_sessions.reset(token)

ALLOWED_ORIGINS = os.getenv(
    "ALLOWED_ORIGINS", "http://localhost:3000"
).split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Helpers de autorização ─────────────────────────────────────────────────────
def _exigir_dono_usuario(usuario_id_path: int, usuario_logado: int) -> None:
    if usuario_id_path != usuario_logado:
        raise HTTPException(status_code=403, detail="Acesso negado")


def _exigir_dono_banca(banca: Banca, usuario_logado: int) -> None:
    if banca.usuario_id != usuario_logado:
        raise HTTPException(status_code=403, detail="Acesso negado")


def _exigir_dono_aposta(aposta: Aposta, usuario_logado: int) -> None:
    if aposta.usuario_id != usuario_logado:
        raise HTTPException(status_code=403, detail="Acesso negado")


def _exigir_dono_multipla(multipla: ApostaMultipla, usuario_logado: int) -> None:
    if multipla.usuario_id != usuario_logado:
        raise HTTPException(status_code=403, detail="Acesso negado")


# ── Serializers ────────────────────────────────────────────────────────────────
def _serializar_banca(banca: Banca) -> dict:
    comprometido = sum(
        float(a.valor or 0) for a in banca.apostas
        if a.resultado == ResultadoApostaEnum.PENDENTE
    ) + sum(
        float(m.valor or 0) for m in banca.apostas_multiplas
        if m.resultado == ResultadoApostaEnum.PENDENTE
    )
    ref = float(banca.saldo_referencia) if banca.saldo_referencia is not None else float(banca.saldo_inicial)
    realizado = float(banca.saldo_atual) + comprometido - ref
    return {
        "id": banca.id,
        "usuario_id": banca.usuario_id,
        "saldo_inicial": float(banca.saldo_inicial),
        "saldo_atual": float(banca.saldo_atual),
        "saldo_referencia": ref,
        "saldo_comprometido": round(comprometido, 2),
        "saldo_total": round(float(banca.saldo_atual) + comprometido, 2),
        "resultado_realizado": round(realizado, 2),
        "stop_loss": float(banca.stop_loss) if banca.stop_loss is not None else None,
        "meta_diaria": float(banca.meta_diaria) if banca.meta_diaria is not None else None,
        "status": banca.status.value if banca.status else None,
        "data_criacao": banca.data_criacao.isoformat() if banca.data_criacao else None,
        "data_fechamento": banca.data_fechamento.isoformat() if banca.data_fechamento else None,
        "data_encerramento": banca.data_encerramento.isoformat() if banca.data_encerramento else None,
        "motivo_encerramento": banca.motivo_encerramento.value if banca.motivo_encerramento else None,
        "unidade_saldo": banca.unidade_saldo or "LEGADO_MONETARIO",
    }


def _serializar_aposta(aposta: Aposta) -> dict:
    return {
        "id": aposta.id,
        "banca_id": aposta.banca_id,
        "partida_id": aposta.partida_id,
        "tipo_aposta": aposta.tipo_aposta,
        "odd": float(aposta.odd) if aposta.odd is not None else None,
        "valor": float(aposta.valor) if aposta.valor is not None else None,
        "lucro_prejuizo": float(aposta.lucro_prejuizo) if aposta.lucro_prejuizo is not None else None,
        "resultado": aposta.resultado.value if aposta.resultado else None,
        "data": aposta.data.isoformat() if aposta.data else None,
    }


def _status_banca(banca: Banca) -> dict:
    dados = _serializar_banca(banca)
    perf = dados["resultado_realizado"]
    ganho_alvo = float(banca.meta_diaria) if banca.meta_diaria is not None else None
    perda_limite = float(banca.stop_loss) if banca.stop_loss is not None else None
    return {
        "atingiu_meta": ganho_alvo is not None and perf >= ganho_alvo,
        "atingiu_stop": perda_limite is not None and perf <= -perda_limite,
        "zerada": float(banca.saldo_atual) <= 0 and dados["saldo_comprometido"] <= 0,
        "saldo_disponivel_zerado": float(banca.saldo_atual) <= 0,
        "saldo_comprometido": dados["saldo_comprometido"],
        "resultado_realizado": perf,
        "status": banca.status.value if banca.status else None,
        "motivo_encerramento": banca.motivo_encerramento.value if banca.motivo_encerramento else None,
    }


def _serializar_item(item: ItemApostaMultipla) -> dict:
    return {
        "id": item.id,
        "multipla_id": item.multipla_id,
        "partida_id": item.partida_id,
        "tipo_aposta": item.tipo_aposta,
        "odd": float(item.odd),
        "resultado": item.resultado.value if item.resultado else None,
    }


def _serializar_multipla(m: ApostaMultipla) -> dict:
    return {
        "id": m.id,
        "banca_id": m.banca_id,
        "usuario_id": m.usuario_id,
        "valor": float(m.valor),
        "odd_total": float(m.odd_total),
        "lucro_prejuizo": float(m.lucro_prejuizo) if m.lucro_prejuizo is not None else None,
        "resultado": m.resultado.value if m.resultado else None,
        "data": m.data.isoformat() if m.data else None,
        "itens": [_serializar_item(i) for i in m.itens],
    }


def _derivar_resultado_multipla(itens: list[ItemApostaMultipla]) -> ResultadoApostaEnum:
    ativos = [i for i in itens if i.resultado != ResultadoApostaEnum.CANCELADA]
    if any(i.resultado == ResultadoApostaEnum.PERDIDA for i in ativos):
        return ResultadoApostaEnum.PERDIDA
    if not ativos:
        return ResultadoApostaEnum.CANCELADA
    if all(i.resultado == ResultadoApostaEnum.GANHA for i in ativos):
        return ResultadoApostaEnum.GANHA
    return ResultadoApostaEnum.PENDENTE


def _pendencias_banca(banca: Banca) -> int:
    return sum(a.resultado == ResultadoApostaEnum.PENDENTE for a in banca.apostas) + sum(
        m.resultado == ResultadoApostaEnum.PENDENTE for m in banca.apostas_multiplas
    )


def _encerrar_se_sem_pendencias(banca: Banca) -> None:
    if banca.status == StatusBancaEnum.ENCERRANDO and _pendencias_banca(banca) == 0:
        banca.status = StatusBancaEnum.FECHADA
        banca.data_fechamento = datetime.utcnow()


def _iniciar_encerramento(banca: Banca, motivo: MotivoEncerramentoEnum) -> None:
    if banca.status != StatusBancaEnum.ATIVA:
        _encerrar_se_sem_pendencias(banca)
        return
    banca.status = StatusBancaEnum.ENCERRANDO
    banca.data_encerramento = datetime.utcnow()
    banca.motivo_encerramento = motivo
    _encerrar_se_sem_pendencias(banca)


def _atualizar_estado_banca(banca: Banca) -> None:
    if banca.status == StatusBancaEnum.ATIVA:
        dados = _serializar_banca(banca)
        resultado = dados["resultado_realizado"]
        saldo_esgotado = float(banca.saldo_atual) <= 0 and dados["saldo_comprometido"] <= 0
        limite_atingido = banca.stop_loss is not None and resultado <= -float(banca.stop_loss)
        if banca.meta_diaria is not None and resultado >= float(banca.meta_diaria):
            _iniciar_encerramento(banca, MotivoEncerramentoEnum.META_ATINGIDA)
        elif limite_atingido and saldo_esgotado:
            _iniciar_encerramento(banca, MotivoEncerramentoEnum.LIMITE_PERDA_E_SALDO_ESGOTADO)
        elif limite_atingido:
            _iniciar_encerramento(banca, MotivoEncerramentoEnum.LIMITE_PERDA)
        elif saldo_esgotado:
            _iniciar_encerramento(banca, MotivoEncerramentoEnum.SALDO_ESGOTADO)
    else:
        _encerrar_se_sem_pendencias(banca)


def _liquidar_multipla(db, multipla: ApostaMultipla, banca: Banca, novo: ResultadoApostaEnum) -> None:
    if novo == multipla.resultado:
        return

    valor = float(multipla.valor)
    odd = float(multipla.odd_total)

    if novo == ResultadoApostaEnum.GANHA:
        retorno = valor * odd
        banca.saldo_atual = float(banca.saldo_atual) + retorno
        multipla.lucro_prejuizo = retorno - valor
        mov = TipoMovimentacaoEnum.LUCRO
        mov_valor = retorno - valor
    elif novo == ResultadoApostaEnum.PERDIDA:
        multipla.lucro_prejuizo = -valor
        mov = TipoMovimentacaoEnum.PREJUIZO
        mov_valor = valor
    elif novo == ResultadoApostaEnum.CANCELADA:
        banca.saldo_atual = float(banca.saldo_atual) + valor
        multipla.lucro_prejuizo = 0
        mov = TipoMovimentacaoEnum.CANCELAMENTO
        mov_valor = valor
    else:
        multipla.lucro_prejuizo = None
        mov = None
        mov_valor = 0

    multipla.resultado = novo
    _atualizar_estado_banca(banca)

    if mov is not None:
        db.add(HistoricoBanca(
            banca_id=banca.id,
            aposta_multipla_id=multipla.id,
            usuario_id=multipla.usuario_id,
            saldo=banca.saldo_atual,
            valor=mov_valor,
            tipo_movimentacao=mov,
        ))


# ── Endpoints públicos ─────────────────────────────────────────────────────────
@app.get("/")
def home():
    return {"mensagem": "API do TCC funcionando"}


@app.get("/partidas")
def partidas():
    return buscar_partidas()


@app.get("/perguntas")
def listar_perguntas():
    db = SessionLocal()
    perguntas = db.query(Pergunta).all()
    return [
        {
            "id": p.id,
            "texto": p.texto,
            "alternativas": [{"id": a.id, "texto": a.texto} for a in p.alternativas],
        }
        for p in perguntas
    ]


@app.get("/partidas/proximas")
def partidas_proximas(limite: int = 10):
    with SessionLocal() as db:
        partidas = (
            db.query(Partida)
            .filter(Partida.gols_casa.is_(None), Partida.data >= datetime.utcnow())
            .order_by(Partida.data.asc())
            .limit(limite)
            .all()
        )
        return {"partidas": [
            _serializar_partida(p, p.time_casa.nome if p.time_casa else "Casa", p.time_fora.nome if p.time_fora else "Fora")
            for p in partidas
        ]}


@app.get("/partidas/{partida_id}/odds")
def odds_partida(partida_id: int):
    with SessionLocal() as db:
        p = db.get(Partida, partida_id)
        if not p:
            raise HTTPException(status_code=404, detail="Partida não encontrada")
        casa = p.time_casa.nome if p.time_casa else "Casa"
        fora = p.time_fora.nome if p.time_fora else "Fora"
        _, _, exp_casa, exp_fora = projetar_gols(db, p)
        return {
            "partida": _serializar_partida(p, casa, fora),
            "odds": buscar_odds(p.id, casa, fora, p.data, exp_casa, exp_fora),
        }


@app.get("/partidas/{partida_id}/recomendacao", include_in_schema=False)
@app.get("/partidas/{partida_id}/analise")
def analise_partida(partida_id: int):
    with SessionLocal() as db:
        p = db.get(Partida, partida_id)
        if not p:
            raise HTTPException(status_code=404, detail="Partida não encontrada")
        analise = analisar_partida(db, p)
        return {
            **analise,
            "partida": _serializar_partida(p, analise["time_casa"], analise["time_fora"]),
        }


# ── Autenticação ───────────────────────────────────────────────────────────────
@app.post("/cadastro")
def cadastrar_usuario(dados: Cadastro):
    db = SessionLocal()
    if db.query(Usuario).filter(Usuario.email == dados.email).first():
        raise HTTPException(status_code=400, detail="E-mail já cadastrado")

    novo_usuario = Usuario(
        nome=dados.nome,
        email=dados.email,
        senha=_hash_senha(dados.senha),
    )
    db.add(novo_usuario)
    db.commit()
    db.refresh(novo_usuario)

    token = _criar_token(novo_usuario.id)
    return {
        "id": novo_usuario.id,
        "nome": novo_usuario.nome,
        "email": novo_usuario.email,
        "token": token,
        "mensagem": "Usuário cadastrado com sucesso",
    }


@app.post("/login")
@limiter.limit("10/minute")
async def login(request: Request, dados: Login):
    db = SessionLocal()
    usuario = db.query(Usuario).filter(Usuario.email == dados.email).first()

    if not usuario or not _verificar_e_migrar(db, usuario, dados.senha):
        return {"sucesso": False, "mensagem": "Email ou senha inválidos"}

    token = _criar_token(usuario.id)
    return {
        "sucesso": True,
        "mensagem": "Login realizado com sucesso",
        "token": token,
        "usuario": {
            "id": usuario.id,
            "nome": usuario.nome,
            "email": usuario.email,
            "foto_perfil": usuario.foto_perfil,
            "perfil_risco": usuario.perfil_risco.value if usuario.perfil_risco else None,
        },
    }


# ── Usuário (protegido) ────────────────────────────────────────────────────────
@app.patch("/usuario/{usuario_id}/nome")
def editar_nome(
    usuario_id: int,
    dados: EditarNome,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    usuario = db.get(Usuario, usuario_id)
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    novo = dados.novo_nome.strip()
    if not novo:
        raise HTTPException(status_code=400, detail="Nome não pode ser vazio")
    usuario.nome = novo
    db.commit()
    db.refresh(usuario)
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "foto_perfil": usuario.foto_perfil,
        "perfil_risco": usuario.perfil_risco.value if usuario.perfil_risco else None,
    }


@app.patch("/usuario/{usuario_id}/email")
def editar_email(
    usuario_id: int,
    dados: EditarEmail,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    usuario = db.get(Usuario, usuario_id)
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    novo = dados.novo_email.strip().lower()
    if not novo:
        raise HTTPException(status_code=400, detail="Email não pode ser vazio")
    if db.query(Usuario).filter(Usuario.email == novo, Usuario.id != usuario_id).first():
        raise HTTPException(status_code=400, detail="E-mail já está em uso")
    usuario.email = novo
    db.commit()
    db.refresh(usuario)
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "foto_perfil": usuario.foto_perfil,
        "perfil_risco": usuario.perfil_risco.value if usuario.perfil_risco else None,
    }


@app.patch("/usuario/{usuario_id}/foto")
def editar_foto(
    usuario_id: int,
    dados: EditarFoto,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    usuario = db.get(Usuario, usuario_id)
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    if len(dados.foto_perfil) > 3_000_000:
        raise HTTPException(status_code=400, detail="Imagem muito grande")
    usuario.foto_perfil = dados.foto_perfil
    db.commit()
    db.refresh(usuario)
    return {
        "id": usuario.id,
        "nome": usuario.nome,
        "email": usuario.email,
        "foto_perfil": usuario.foto_perfil,
        "perfil_risco": usuario.perfil_risco.value if usuario.perfil_risco else None,
    }


@app.patch("/usuario/{usuario_id}/senha")
def alterar_senha(
    usuario_id: int,
    dados: AlterarSenha,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    usuario = db.get(Usuario, usuario_id)
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    if not _verificar_e_migrar(db, usuario, dados.senha_atual):
        raise HTTPException(status_code=400, detail="Senha atual incorreta")
    nova = dados.nova_senha.strip()
    if len(nova) < 6:
        raise HTTPException(status_code=400, detail="Nova senha deve ter pelo menos 6 caracteres")
    usuario.senha = _hash_senha(nova)
    db.commit()
    return {"mensagem": "Senha alterada com sucesso"}


@app.delete("/usuario/{usuario_id}")
def deletar_usuario(
    usuario_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    usuario = db.get(Usuario, usuario_id)
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuário não encontrado")
    if db.query(Banca).filter(Banca.usuario_id == usuario_id).first():
        raise HTTPException(status_code=409, detail="Carteiras e respectivos históricos não podem ser excluídos")

    db.query(HistoricoBanca).filter(HistoricoBanca.usuario_id == usuario_id).delete()

    from app.models.aposta_multipla import ItemApostaMultipla as _Item, ApostaMultipla as _Multi
    multiplas_ids = [m.id for m in db.query(_Multi).filter(_Multi.usuario_id == usuario_id).all()]
    if multiplas_ids:
        db.query(_Item).filter(_Item.multipla_id.in_(multiplas_ids)).delete()
    db.query(_Multi).filter(_Multi.usuario_id == usuario_id).delete()
    db.query(Aposta).filter(Aposta.usuario_id == usuario_id).delete()
    db.query(Banca).filter(Banca.usuario_id == usuario_id).delete()

    from app.models.resposta_usuario import RespostaUsuario as _Resp
    from app.models.anamnese import Anamnese as _Anam
    anamneses_ids = [a.id for a in db.query(_Anam).filter(_Anam.usuario_id == usuario_id).all()]
    if anamneses_ids:
        db.query(_Resp).filter(_Resp.anamnese_id.in_(anamneses_ids)).delete()
    db.query(_Anam).filter(_Anam.usuario_id == usuario_id).delete()

    from app.models.recomendacao import Recomendacao as _Rec
    db.query(_Rec).filter(_Rec.usuario_id == usuario_id).delete()

    db.delete(usuario)
    db.commit()
    return {"mensagem": "Conta excluída com sucesso"}


# ── Anamnese (protegida) ───────────────────────────────────────────────────────
@app.post("/anamnese")
def responder_anamnese(
    dados: AnamneseSchema,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(dados.usuario_id, usuario_logado)
    db = SessionLocal()
    anamnese = Anamnese(usuario_id=dados.usuario_id, perfil_calculado=None)
    db.add(anamnese)
    db.commit()
    db.refresh(anamnese)

    for resposta in dados.respostas:
        db.add(RespostaUsuario(
            anamnese_id=anamnese.id,
            pergunta_id=resposta.pergunta_id,
            alternativa_id=resposta.alternativa_id,
        ))
    db.commit()
    return {"mensagem": "Anamnese salva com sucesso", "anamnese_id": anamnese.id}


@app.get("/anamnese/resultado/{anamnese_id}")
def calcular_resultado_anamnese(
    anamnese_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    anamnese = db.query(Anamnese).filter(Anamnese.id == anamnese_id).first()
    if not anamnese:
        raise HTTPException(status_code=404, detail="Anamnese não encontrada")
    _exigir_dono_usuario(anamnese.usuario_id, usuario_logado)

    respostas = db.query(RespostaUsuario).filter(RespostaUsuario.anamnese_id == anamnese_id).all()
    total = 0
    for r in respostas:
        alt = db.query(Alternativa).filter(Alternativa.id == r.alternativa_id).first()
        if alt:
            total += alt.peso

    if total <= 8:
        perfil = "conservador"
    elif total <= 11:
        perfil = "moderado"
    else:
        perfil = "agressivo"

    anamnese.perfil_calculado = perfil
    usuario = db.get(Usuario, anamnese.usuario_id)
    if usuario:
        usuario.perfil_risco = PerfilRiscoEnum(perfil.upper())
    db.commit()

    return {
        "anamnese_id": anamnese_id,
        "score_total": total,
        "perfil": perfil,
        "usuario": {
            "id": usuario.id,
            "nome": usuario.nome,
            "email": usuario.email,
            "foto_perfil": usuario.foto_perfil,
            "perfil_risco": usuario.perfil_risco.value if usuario.perfil_risco else None,
        } if usuario else None,
    }


# ── Banca (protegida) ──────────────────────────────────────────────────────────
@app.get("/banca/ativa/{usuario_id}")
def banca_ativa(
    usuario_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    banca = (
        db.query(Banca)
        .filter(Banca.usuario_id == usuario_id, Banca.status.in_([StatusBancaEnum.ATIVA, StatusBancaEnum.ENCERRANDO]))
        .order_by(Banca.id.desc())
        .first()
    )
    if not banca:
        return {"banca": None, "suporta_estimativa_registro": True}

    apostas = db.query(Aposta).filter(Aposta.banca_id == banca.id).order_by(Aposta.id.asc()).all()
    multiplas = db.query(ApostaMultipla).filter(ApostaMultipla.banca_id == banca.id).order_by(ApostaMultipla.id.asc()).all()

    return {
        "banca": _serializar_banca(banca),
        "suporta_estimativa_registro": True,
        "apostas": [_serializar_aposta(a) for a in apostas],
        "multiplas": [_serializar_multipla(m) for m in multiplas],
        "flags": _status_banca(banca),
    }


@app.post("/banca")
def criar_banca(
    dados: CriarBanca,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(dados.usuario_id, usuario_logado)
    db = SessionLocal()
    if dados.saldo_inicial <= 0:
        raise HTTPException(status_code=400, detail="Saldo inicial deve ser maior que 0")
    if dados.meta_diaria <= 0:
        raise HTTPException(status_code=400, detail="Meta de ganho deve ser maior que 0")
    if dados.stop_loss <= 0:
        raise HTTPException(status_code=400, detail="Limite de perda deve ser maior que 0")
    if dados.stop_loss > dados.saldo_inicial:
        raise HTTPException(status_code=400, detail="Limite de perda não pode superar o saldo inicial")
    aberta = db.query(Banca).filter(
        Banca.usuario_id == dados.usuario_id,
        Banca.status.in_([StatusBancaEnum.ATIVA, StatusBancaEnum.ENCERRANDO]),
    ).with_for_update().first()
    if aberta:
        raise HTTPException(status_code=409, detail="Já existe uma carteira ativa ou em encerramento")

    banca = Banca(
        usuario_id=dados.usuario_id,
        saldo_inicial=dados.saldo_inicial,
        saldo_atual=dados.saldo_inicial,
        saldo_referencia=dados.saldo_inicial,
        stop_loss=dados.stop_loss,
        meta_diaria=dados.meta_diaria,
        status=StatusBancaEnum.ATIVA,
        unidade_saldo="FICHAS",
    )
    db.add(banca)
    db.flush()

    db.add(HistoricoBanca(
        banca_id=banca.id,
        usuario_id=dados.usuario_id,
        saldo=banca.saldo_atual,
        valor=dados.saldo_inicial,
        tipo_movimentacao=TipoMovimentacaoEnum.SALDO_INICIAL,
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Já existe uma carteira ativa ou em encerramento")
    db.refresh(banca)
    return {"banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.patch("/banca/{banca_id}")
def editar_banca(
    banca_id: int,
    dados: EditarBanca,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    banca = db.get(Banca, banca_id)
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)

    raise HTTPException(status_code=409, detail="Os limites da carteira não podem ser alterados após a criação")


@app.post("/banca/{banca_id}/depositar")
def depositar_banca(
    banca_id: int,
    dados: MovimentarBanca,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    banca = db.get(Banca, banca_id)
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)
    raise HTTPException(status_code=409, detail="Depósitos não são permitidos em carteiras de fichas")


@app.post("/banca/{banca_id}/sacar")
def sacar_banca(
    banca_id: int,
    dados: MovimentarBanca,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    banca = db.get(Banca, banca_id)
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)
    raise HTTPException(status_code=409, detail="Saques não são permitidos em carteiras de fichas")


@app.post("/banca/{banca_id}/fechar")
def fechar_banca(
    banca_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    banca = db.query(Banca).filter(Banca.id == banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)

    _iniciar_encerramento(banca, MotivoEncerramentoEnum.MANUAL)
    db.commit()
    db.refresh(banca)
    return {"banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.get("/banca/historico/{usuario_id}")
def historico_bancas(
    usuario_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(usuario_id, usuario_logado)
    db = SessionLocal()
    bancas = (
        db.query(Banca)
        .filter(Banca.usuario_id == usuario_id, Banca.status == StatusBancaEnum.FECHADA)
        .order_by(Banca.data_fechamento.desc().nullslast(), Banca.id.desc())
        .all()
    )

    resultado = []
    for banca in bancas:
        apostas = db.query(Aposta).filter(Aposta.banca_id == banca.id).order_by(Aposta.id.asc()).all()
        multiplas = db.query(ApostaMultipla).filter(ApostaMultipla.banca_id == banca.id).order_by(ApostaMultipla.id.asc()).all()

        movimentos = db.query(HistoricoBanca).filter(HistoricoBanca.banca_id == banca.id).all() if banca.unidade_saldo == "FICHAS" else []

        ganhas = (
            sum(1 for a in apostas if a.resultado == ResultadoApostaEnum.GANHA)
            + sum(1 for m in multiplas if m.resultado == ResultadoApostaEnum.GANHA)
        )
        perdidas = (
            sum(1 for a in apostas if a.resultado == ResultadoApostaEnum.PERDIDA)
            + sum(1 for m in multiplas if m.resultado == ResultadoApostaEnum.PERDIDA)
        )

        ref = float(banca.saldo_referencia) if banca.saldo_referencia is not None else float(banca.saldo_inicial)
        perf = float(banca.saldo_atual) - ref
        if banca.motivo_encerramento == MotivoEncerramentoEnum.META_ATINGIDA:
            resultado_final = "Green"
        elif banca.motivo_encerramento in (
            MotivoEncerramentoEnum.LIMITE_PERDA,
            MotivoEncerramentoEnum.LIMITE_PERDA_E_SALDO_ESGOTADO,
        ):
            resultado_final = "Red"
        else:
            resultado_final = "Fechada"

        comparacao = comparar_sessao(banca, apostas, multiplas)
        resultado.append({
            **_serializar_banca(banca),
            "resultado_final": resultado_final,
            "apostas_ganhas": ganhas,
            "apostas_perdidas": perdidas,
            "analise_comportamental": analisar_sessao(banca, apostas, multiplas, movimentos, comparacao),
            "comparacao_retrospectiva": comparacao,
            "apostas": [
                {**_serializar_aposta(a), "estimativa_registro": a.estimativa_registro}
                for a in apostas
            ],
            "multiplas": [
                {
                    **_serializar_multipla(m),
                    "estimativa_registro": m.estimativa_registro,
                    "itens": [
                        {**_serializar_item(i), "estimativa_registro": i.estimativa_registro}
                        for i in m.itens
                    ],
                }
                for m in multiplas
            ],
        })

    return {"historico": resultado}


# ── Apostas simples (protegidas) ───────────────────────────────────────────────
@app.post("/aposta")
def criar_aposta(
    dados: CriarAposta,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(dados.usuario_id, usuario_logado)
    db = SessionLocal()
    banca = db.query(Banca).filter(Banca.id == dados.banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)
    if banca.status != StatusBancaEnum.ATIVA:
        raise HTTPException(status_code=409, detail="A carteira não aceita novas simulações")
    if dados.valor <= 0:
        raise HTTPException(status_code=400, detail="Valor da aposta inválido")
    if dados.valor > float(banca.saldo_atual):
        raise HTTPException(status_code=400, detail="Saldo insuficiente")

    registro = datetime.now(timezone.utc)
    aposta = Aposta(
        banca_id=dados.banca_id,
        usuario_id=dados.usuario_id,
        partida_id=dados.partida_id,
        tipo_aposta=dados.tipo_aposta,
        odd=dados.odd,
        valor=dados.valor,
        resultado=ResultadoApostaEnum.PENDENTE,
        data=registro.replace(tzinfo=None),
    )
    db.add(aposta)
    db.flush()
    db.refresh(aposta, attribute_names=["odd", "valor"])
    if banca.unidade_saldo == "FICHAS":
        aposta.estimativa_registro = estimar_selecao(
            db, aposta.partida_id, aposta.tipo_aposta, aposta.odd, registro, aposta.valor,
        )

    banca.saldo_atual = float(banca.saldo_atual) - float(dados.valor)
    db.add(HistoricoBanca(
        banca_id=banca.id,
        aposta_id=aposta.id,
        usuario_id=dados.usuario_id,
        saldo=banca.saldo_atual,
        valor=dados.valor,
        tipo_movimentacao=TipoMovimentacaoEnum.ENTRADA_APOSTA,
    ))
    db.commit()
    db.refresh(aposta)
    db.refresh(banca)
    return {"aposta": _serializar_aposta(aposta), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.patch("/aposta/{aposta_id}/resultado")
def resultado_aposta(
    aposta_id: int,
    dados: ResultadoAposta,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    aposta = db.query(Aposta).filter(Aposta.id == aposta_id).with_for_update().first()
    if not aposta:
        raise HTTPException(status_code=404, detail="Aposta não encontrada")
    _exigir_dono_aposta(aposta, usuario_logado)

    banca = db.query(Banca).filter(Banca.id == aposta.banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")

    if aposta.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="Somente simulações pendentes podem ser liquidadas ou canceladas")
    if banca.status == StatusBancaEnum.FECHADA:
        raise HTTPException(status_code=409, detail="A carteira está fechada")

    try:
        novo = ResultadoApostaEnum(dados.resultado.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail="Resultado inválido")

    if novo == ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=400, detail="O resultado precisa liquidar ou cancelar a simulação")

    valor = float(aposta.valor)
    odd = float(aposta.odd)

    if novo == ResultadoApostaEnum.GANHA:
        retorno = valor * odd
        banca.saldo_atual = float(banca.saldo_atual) + retorno
        aposta.lucro_prejuizo = retorno - valor
        mov = TipoMovimentacaoEnum.LUCRO
        mov_valor = retorno - valor
    elif novo == ResultadoApostaEnum.PERDIDA:
        aposta.lucro_prejuizo = -valor
        mov = TipoMovimentacaoEnum.PREJUIZO
        mov_valor = valor
    elif novo == ResultadoApostaEnum.CANCELADA:
        banca.saldo_atual = float(banca.saldo_atual) + valor
        aposta.lucro_prejuizo = 0
        mov = TipoMovimentacaoEnum.CANCELAMENTO
        mov_valor = valor
    else:
        aposta.lucro_prejuizo = None
        mov = None
        mov_valor = 0

    aposta.resultado = novo
    _atualizar_estado_banca(banca)

    if mov is not None:
        db.add(HistoricoBanca(
            banca_id=banca.id,
            aposta_id=aposta.id,
            usuario_id=aposta.usuario_id,
            saldo=banca.saldo_atual,
            valor=mov_valor,
            tipo_movimentacao=mov,
        ))
    db.commit()
    db.refresh(aposta)
    db.refresh(banca)

    return {"aposta": _serializar_aposta(aposta), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


# ── Apostas múltiplas (protegidas) ─────────────────────────────────────────────
@app.post("/aposta-multipla")
def criar_aposta_multipla(
    dados: CriarApostaMultipla,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    _exigir_dono_usuario(dados.usuario_id, usuario_logado)
    db = SessionLocal()
    banca = db.query(Banca).filter(Banca.id == dados.banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")
    _exigir_dono_banca(banca, usuario_logado)
    if banca.status != StatusBancaEnum.ATIVA:
        raise HTTPException(status_code=409, detail="A carteira não aceita novas simulações")
    if dados.valor <= 0:
        raise HTTPException(status_code=400, detail="Valor da aposta inválido")
    if dados.valor > float(banca.saldo_atual):
        raise HTTPException(status_code=400, detail="Saldo insuficiente")
    if len(dados.itens) < 2:
        raise HTTPException(status_code=400, detail="Múltipla requer pelo menos 2 seleções")
    for item in dados.itens:
        if item.odd <= 1:
            raise HTTPException(status_code=400, detail=f"Odd inválida: {item.odd}")

    odd_total = 1.0
    for item in dados.itens:
        odd_total *= item.odd
    odd_total = round(odd_total, 2)

    registro = datetime.now(timezone.utc)
    multipla = ApostaMultipla(
        banca_id=dados.banca_id,
        usuario_id=dados.usuario_id,
        valor=dados.valor,
        odd_total=odd_total,
        resultado=ResultadoApostaEnum.PENDENTE,
        data=registro.replace(tzinfo=None),
    )
    db.add(multipla)
    db.flush()

    fichas = banca.unidade_saldo == "FICHAS"
    if fichas:
        db.refresh(multipla, attribute_names=["odd_total", "valor"])
        multipla.estimativa_registro = registrar_multipla(multipla.odd_total, multipla.valor, registro)

    itens = [
        ItemApostaMultipla(
            multipla_id=multipla.id,
            partida_id=item.partida_id,
            tipo_aposta=item.tipo_aposta,
            odd=item.odd,
        )
        for item in dados.itens
    ]
    db.add_all(itens)
    if fichas:
        db.flush()
        analises = {}
        for item in itens:
            db.refresh(item, attribute_names=["odd"])
            item.estimativa_registro = estimar_selecao(
                db, item.partida_id, item.tipo_aposta, item.odd, registro, analises=analises,
            )

    banca.saldo_atual = float(banca.saldo_atual) - float(dados.valor)
    db.add(HistoricoBanca(
        banca_id=banca.id,
        aposta_multipla_id=multipla.id,
        usuario_id=dados.usuario_id,
        saldo=banca.saldo_atual,
        valor=dados.valor,
        tipo_movimentacao=TipoMovimentacaoEnum.ENTRADA_APOSTA,
    ))
    db.commit()
    db.refresh(multipla)
    db.refresh(banca)
    return {"multipla": _serializar_multipla(multipla), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.delete("/aposta-multipla/{multipla_id}/item/{item_id}")
def remover_item_multipla(
    multipla_id: int,
    item_id: int,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    multipla = db.query(ApostaMultipla).filter(ApostaMultipla.id == multipla_id).with_for_update().first()
    if not multipla:
        raise HTTPException(status_code=404, detail="Aposta múltipla não encontrada")
    _exigir_dono_multipla(multipla, usuario_logado)
    if multipla.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="Somente seleções de simulações pendentes podem ser canceladas")

    item = db.get(ItemApostaMultipla, item_id)
    if not item or item.multipla_id != multipla_id:
        raise HTTPException(status_code=404, detail="Item não encontrado nesta múltipla")

    if item.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="Somente seleções pendentes podem ser canceladas")
    banca = db.query(Banca).filter(Banca.id == multipla.banca_id).with_for_update().first()
    if not banca or banca.status == StatusBancaEnum.FECHADA:
        raise HTTPException(status_code=409, detail="A carteira está fechada")

    item.resultado = ResultadoApostaEnum.CANCELADA
    restantes = [i for i in multipla.itens if i.resultado != ResultadoApostaEnum.CANCELADA]
    if restantes:
        odd_total = 1.0
        for selecao in restantes:
            odd_total *= float(selecao.odd)
        multipla.odd_total = round(odd_total, 2)
        novo_resultado = _derivar_resultado_multipla(multipla.itens)
        if novo_resultado != ResultadoApostaEnum.PENDENTE:
            _liquidar_multipla(db, multipla, banca, novo_resultado)
    else:
        _liquidar_multipla(db, multipla, banca, ResultadoApostaEnum.CANCELADA)
    _atualizar_estado_banca(banca)
    db.commit()
    db.refresh(multipla)
    db.refresh(banca)

    return {"multipla": _serializar_multipla(multipla), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.patch("/aposta-multipla/{multipla_id}/resultado")
def resultado_aposta_multipla(
    multipla_id: int,
    dados: ResultadoApostaMultipla,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    multipla = db.query(ApostaMultipla).filter(ApostaMultipla.id == multipla_id).with_for_update().first()
    if not multipla:
        raise HTTPException(status_code=404, detail="Aposta múltipla não encontrada")
    _exigir_dono_multipla(multipla, usuario_logado)
    if multipla.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="Somente simulações pendentes podem ser canceladas")

    banca = db.query(Banca).filter(Banca.id == multipla.banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")

    try:
        novo = ResultadoApostaEnum(dados.resultado.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail="Resultado inválido")
    if novo != ResultadoApostaEnum.CANCELADA:
        raise HTTPException(
            status_code=400,
            detail="Ganha/Perdida são definidos automaticamente pelo resultado das seleções",
        )
    if banca.status == StatusBancaEnum.FECHADA:
        raise HTTPException(status_code=409, detail="A carteira está fechada")
    for item in multipla.itens:
        if item.resultado == ResultadoApostaEnum.PENDENTE:
            item.resultado = ResultadoApostaEnum.CANCELADA

    _liquidar_multipla(db, multipla, banca, novo)
    _atualizar_estado_banca(banca)
    db.commit()
    db.refresh(multipla)
    db.refresh(banca)
    return {"multipla": _serializar_multipla(multipla), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


@app.patch("/aposta-multipla/{multipla_id}/item/{item_id}/resultado")
def resultado_item_multipla(
    multipla_id: int,
    item_id: int,
    dados: ResultadoApostaMultipla,
    usuario_logado: int = Depends(_get_usuario_logado),
):
    db = SessionLocal()
    multipla = db.query(ApostaMultipla).filter(ApostaMultipla.id == multipla_id).with_for_update().first()
    if not multipla:
        raise HTTPException(status_code=404, detail="Aposta múltipla não encontrada")
    _exigir_dono_multipla(multipla, usuario_logado)
    if multipla.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="A simulação múltipla já foi liquidada ou cancelada")

    item = db.query(ItemApostaMultipla).filter(ItemApostaMultipla.id == item_id).with_for_update().first()
    if not item or item.multipla_id != multipla_id:
        raise HTTPException(status_code=404, detail="Item não encontrado nesta múltipla")

    banca = db.query(Banca).filter(Banca.id == multipla.banca_id).with_for_update().first()
    if not banca:
        raise HTTPException(status_code=404, detail="Banca não encontrada")

    try:
        novo_item = ResultadoApostaEnum(dados.resultado.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail="Resultado inválido")
    if novo_item not in (ResultadoApostaEnum.GANHA, ResultadoApostaEnum.PERDIDA):
        raise HTTPException(status_code=400, detail="O resultado deve ser ganho ou perda; cancele a seleção para removê-la")
    if item.resultado != ResultadoApostaEnum.PENDENTE:
        raise HTTPException(status_code=409, detail="A seleção já foi liquidada ou cancelada")
    if banca.status == StatusBancaEnum.FECHADA:
        raise HTTPException(status_code=409, detail="A carteira está fechada")

    item.resultado = novo_item
    novo_multipla = _derivar_resultado_multipla(multipla.itens)
    _liquidar_multipla(db, multipla, banca, novo_multipla)
    _atualizar_estado_banca(banca)
    db.commit()
    db.refresh(multipla)
    db.refresh(banca)
    return {"multipla": _serializar_multipla(multipla), "banca": _serializar_banca(banca), "flags": _status_banca(banca)}


# ── Helpers de serialização de partida ────────────────────────────────────────
def _serializar_partida(p: Partida, casa: str, fora: str) -> dict:
    return {
        "id": p.id,
        "time_casa": casa,
        "time_fora": fora,
        "data": p.data.isoformat() if p.data else None,
        "rodada": p.rodada,
        "gols_casa": p.gols_casa,
        "gols_fora": p.gols_fora,
    }
