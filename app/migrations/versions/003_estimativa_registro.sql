BEGIN;

ALTER TABLE aposta ADD COLUMN IF NOT EXISTS estimativa_registro JSON;
ALTER TABLE aposta_multipla ADD COLUMN IF NOT EXISTS estimativa_registro JSON;
ALTER TABLE item_aposta_multipla ADD COLUMN IF NOT EXISTS estimativa_registro JSON;

COMMIT;

