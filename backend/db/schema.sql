CREATE SEQUENCE IF NOT EXISTS materialy_id_seq;
CREATE SEQUENCE IF NOT EXISTS pohyby_id_seq;

-- Aktuálny stav materiálu. Upravovať ho smie iba vlastník (sklad_id),
-- ostatné uzly držia repliku. Vymazanie je logické (tombstone v stĺpci zmazane),
-- aby sa dalo replikovať ako bežná zmena s vyššou verziou.
CREATE TABLE IF NOT EXISTS materialy (
    id VARCHAR(50) PRIMARY KEY,
    sklad_id TEXT NOT NULL,
    nazov VARCHAR(100) NOT NULL,
    mnozstvo_kg NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (mnozstvo_kg >= 0),
    verzia BIGINT NOT NULL DEFAULT 1 CHECK (verzia >= 1),
    upravene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    zmazane TIMESTAMPTZ,
    UNIQUE (sklad_id, id)
);

-- História pohybov (príjem / výdaj). Záznamy sú nemenné, takže replikácia
-- je jednoduchá: vložiť, ak ešte neexistuje.
CREATE TABLE IF NOT EXISTS pohyby (
    id VARCHAR(50) PRIMARY KEY,
    material_id VARCHAR(50) NOT NULL REFERENCES materialy (id),
    sklad_id TEXT NOT NULL,
    typ VARCHAR(10) NOT NULL CHECK (typ IN ('prijem', 'vydaj')),
    mnozstvo_kg NUMERIC(14, 2) NOT NULL CHECK (mnozstvo_kg > 0),
    vysledna_verzia BIGINT NOT NULL,
    vytvorene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (material_id, vysledna_verzia)
);

-- Neodoslané operácie, jeden riadok pre každý cieľový uzol.
--   caka       – čaká na odoslanie alebo opakovanie
--   odmietnuta – cieľ operáciu natrvalo odmietol, ďalšie opakovanie nepomôže
CREATE TABLE IF NOT EXISTS outbox (
    poradie BIGINT GENERATED ALWAYS AS IDENTITY,
    operacia_id UUID NOT NULL,
    cielovy_uzol TEXT NOT NULL,
    material_id VARCHAR(50) NOT NULL,
    verzia_materialu BIGINT NOT NULL,
    data JSONB NOT NULL,
    kontrolny_sucet CHAR(64) NOT NULL,
    stav VARCHAR(10) NOT NULL DEFAULT 'caka'
        CHECK (stav IN ('caka', 'odmietnuta')),
    vytvorene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    pokusy INTEGER NOT NULL DEFAULT 0,
    dalsi_pokus TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    posledna_chyba TEXT,
    PRIMARY KEY (operacia_id, cielovy_uzol)
);

-- Čas posledného behu synchronizačného workera (zobrazuje stavový panel).
CREATE TABLE IF NOT EXISTS stav_workera (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    posledny_beh TIMESTAMPTZ NOT NULL
);

-- Dostupnosť ostatných uzlov, ako ju naposledy zistil worker.
CREATE TABLE IF NOT EXISTS dostupnost_uzlov (
    uzol TEXT PRIMARY KEY,
    dostupny BOOLEAN NOT NULL,
    posledna_kontrola TIMESTAMPTZ NOT NULL,
    posledne_spojenie TIMESTAMPTZ,
    chyba TEXT
);

CREATE INDEX IF NOT EXISTS outbox_caka_idx
    ON outbox (cielovy_uzol, poradie)
    WHERE stav = 'caka';
