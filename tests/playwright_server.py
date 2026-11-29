"""Run the browser suite against a fresh, disposable database."""

import os
from secrets import token_urlsafe
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn


def run(database: Path):
    os.environ["DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    os.environ["JWT_SECRET"] = token_urlsafe(48)
    os.environ["ODDS_API_MOCK"] = "true"
    from app import main
    from app.database import Base, SessionLocal, engine
    from app.models import Partida, Time

    Base.metadata.create_all(engine)
    try:
        from app import criar_perguntas

        criar_perguntas.db.close()
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        with SessionLocal() as db:
            casa = Time(nome="Arsenal FC")
            fora = Time(nome="Chelsea FC")
            db.add_all([casa, fora])
            db.flush()
            for offset, placar in [(-14, (2, 1)), (-7, (4, 1)), (7, (None, None)), (14, (8, 8))]:
                db.add(Partida(
                    time_casa_id=casa.id,
                    time_fora_id=fora.id,
                    data=agora + timedelta(days=offset),
                    gols_casa=placar[0],
                    gols_fora=placar[1],
                ))
            db.commit()
        uvicorn.run(main.app, host="127.0.0.1", port=8001)
    finally:
        engine.dispose()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ddj-playwright-", ignore_cleanup_errors=True) as directory:
        run(Path(directory) / "test.sqlite")

