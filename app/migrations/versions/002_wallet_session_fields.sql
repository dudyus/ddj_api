-- Run only after 001 has been committed.
-- Existing sessions are explicitly marked as legacy and are not converted.
ALTER TABLE banca
    ADD COLUMN IF NOT EXISTS data_encerramento TIMESTAMP WITHOUT TIME ZONE,
    ADD COLUMN IF NOT EXISTS motivo_encerramento motivoencerramentoenum,
    ADD COLUMN IF NOT EXISTS unidade_saldo VARCHAR(24) NOT NULL DEFAULT 'LEGADO_MONETARIO';

-- This intentionally fails if existing data has multiple open sessions for a user.
-- Resolve such data explicitly before applying; this migration never closes sessions.
CREATE UNIQUE INDEX IF NOT EXISTS uq_banca_usuario_sessao_aberta
    ON banca (usuario_id)
    WHERE status IN ('ATIVA', 'ENCERRANDO');
