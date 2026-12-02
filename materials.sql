CREATE SEQUENCE IF NOT EXISTS material_id_seq;
CREATE SEQUENCE IF NOT EXISTS movement_id_seq;

-- Aktuálny stav materiálu. Upravovať ho smie iba vlastník (warehouse_id),
-- ostatné uzly držia repliku. Vymazanie je logické (tombstone v deleted_at),
-- aby sa dalo replikovať ako bežná zmena s vyššou verziou.
CREATE TABLE IF NOT EXISTS materials (
    id VARCHAR(50) PRIMARY KEY,
    warehouse_id TEXT NOT NULL,
    name VARCHAR(100) NOT NULL,
    quantity_kg NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (quantity_kg >= 0),
    version BIGINT NOT NULL DEFAULT 1 CHECK (version >= 1),
    modified_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TIMESTAMPTZ,
    UNIQUE (warehouse_id, id)
);

-- História pohybov (príjem / výdaj). Záznamy sú nemenné, takže replikácia
-- je jednoduchá: vložiť, ak ešte neexistuje.
CREATE TABLE IF NOT EXISTS movements (
    id VARCHAR(50) PRIMARY KEY,
    material_id VARCHAR(50) NOT NULL REFERENCES materials (id),
    warehouse_id TEXT NOT NULL,
    type VARCHAR(10) NOT NULL CHECK (type IN ('receipt', 'issue')),
    quantity_kg NUMERIC(14, 2) NOT NULL CHECK (quantity_kg > 0),
    resulting_version BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (material_id, resulting_version)
);

-- Neodoslané operácie, jeden riadok pre každý cieľový uzol.
--   pending – čaká na odoslanie alebo opakovanie
--   dead    – cieľ operáciu natrvalo odmietol, ďalšie opakovanie nepomôže
CREATE TABLE IF NOT EXISTS outbox (
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    operation_id UUID NOT NULL,
    target_node_id TEXT NOT NULL,
    material_id VARCHAR(50) NOT NULL,
    material_version BIGINT NOT NULL,
    payload JSONB NOT NULL,
    checksum CHAR(64) NOT NULL,
    status VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'dead')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error TEXT,
    PRIMARY KEY (operation_id, target_node_id)
);

CREATE INDEX IF NOT EXISTS outbox_pending_idx
    ON outbox (target_node_id, seq)
    WHERE status = 'pending';
