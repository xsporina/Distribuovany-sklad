CREATE SEQUENCE IF NOT EXISTS materialy_id_seq;
CREATE SEQUENCE IF NOT EXISTS pohyby_id_seq;

-- Aktuálny stav materiálu. ID má predponu uzla (A-MAT-1).
CREATE TABLE IF NOT EXISTS materialy (
    id VARCHAR(50) PRIMARY KEY,
    sklad_id TEXT NOT NULL,
    nazov VARCHAR(100) NOT NULL,
    mnozstvo_kg NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (mnozstvo_kg >= 0),
    verzia BIGINT NOT NULL DEFAULT 1,
    upravene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- História pohybov (príjem / výdaj). Záznamy sa nemenia.
-- So zmazaním materiálu sa zmažú aj jeho pohyby.
CREATE TABLE IF NOT EXISTS pohyby (
    id VARCHAR(50) PRIMARY KEY,
    material_id VARCHAR(50) NOT NULL REFERENCES materialy (id) ON DELETE CASCADE,
    sklad_id TEXT NOT NULL,
    typ VARCHAR(10) NOT NULL CHECK (typ IN ('prijem', 'vydaj')),
    mnozstvo_kg NUMERIC(14, 2) NOT NULL CHECK (mnozstvo_kg > 0),
    vysledna_verzia BIGINT NOT NULL,
    vytvorene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Outbox: neodoslané operácie, jeden riadok pre každý cieľový uzol.
-- Riadok sa zmaže, až keď cieľový uzol operáciu potvrdí.
CREATE TABLE IF NOT EXISTS outbox (
    poradie BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operacia_id UUID NOT NULL,
    cielovy_uzol TEXT NOT NULL,
    material_id VARCHAR(50) NOT NULL,
    verzia_materialu BIGINT NOT NULL,
    data JSONB NOT NULL,
    kontrolny_sucet CHAR(64) NOT NULL,
    vytvorene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    pokusy INTEGER NOT NULL DEFAULT 0,
    posledna_chyba TEXT
);

-- Stavový panel ich načíta zo všetkých uzlov (GET /db) a zoradí podľa času.
CREATE TABLE IF NOT EXISTS logy (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cas TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    zdroj TEXT NOT NULL,     -- 'app' alebo 'worker'
    uroven TEXT NOT NULL,    -- INFO, WARNING, ERROR
    sprava TEXT NOT NULL
);

-- Stav uzla (jeden riadok):
--   synchronizacia_zapnuta – prepínač v paneli; keď je vypnutá, worker nič neodosiela a zmeny čakajú v outboxe,
--   naplneny – nový uzol (prázdna databáza) si najprv stiahne dáta od ostatných uzlov (worker.py, fill_node); dovtedy odmieta zápisy.
CREATE TABLE IF NOT EXISTS stav_uzla (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    synchronizacia_zapnuta BOOLEAN NOT NULL,
    naplneny BOOLEAN NOT NULL
);
INSERT INTO stav_uzla (id, synchronizacia_zapnuta, naplneny)
VALUES (1, FALSE, FALSE)
ON CONFLICT (id) DO NOTHING;
