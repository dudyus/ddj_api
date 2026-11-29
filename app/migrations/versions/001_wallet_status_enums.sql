-- Run as the first step of the wallet migration and commit before 002.
-- Additive only; historical values remain unchanged.
ALTER TYPE statusbancaenum ADD VALUE IF NOT EXISTS 'ENCERRANDO';
ALTER TYPE tipomovimentacaoenum ADD VALUE IF NOT EXISTS 'CANCELAMENTO';
ALTER TYPE tipomovimentacaoenum ADD VALUE IF NOT EXISTS 'SALDO_INICIAL';

DO $$ BEGIN
    CREATE TYPE motivoencerramentoenum AS ENUM (
        'META_ATINGIDA',
        'LIMITE_PERDA',
        'SALDO_ESGOTADO',
        'LIMITE_PERDA_E_SALDO_ESGOTADO',
        'MANUAL'
    );
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;

ALTER TYPE motivoencerramentoenum ADD VALUE IF NOT EXISTS 'LIMITE_PERDA_E_SALDO_ESGOTADO';
