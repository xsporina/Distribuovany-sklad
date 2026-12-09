CREATE SEQUENCE IF NOT EXISTS materialy_id_seq;
CREATE SEQUENCE IF NOT EXISTS pohyby_id_seq;

-- materiály, ID má predponu uzla (A-MAT-1)
CREATE TABLE IF NOT EXISTS materialy (
    id VARCHAR(50) PRIMARY KEY,
    sklad_id TEXT NOT NULL,
    nazov VARCHAR(100) NOT NULL,
    mnozstvo_kg NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (mnozstvo_kg >= 0),
    verzia BIGINT NOT NULL DEFAULT 1,
    upravene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- pohyby (príjem / výdaj), po zmazaní materiálu sa zmažú aj jeho pohyby
CREATE TABLE IF NOT EXISTS pohyby (
    id VARCHAR(50) PRIMARY KEY,
    material_id VARCHAR(50) NOT NULL REFERENCES materialy (id) ON DELETE CASCADE,
    sklad_id TEXT NOT NULL,
    typ VARCHAR(10) NOT NULL CHECK (typ IN ('prijem', 'vydaj')),
    mnozstvo_kg NUMERIC(14, 2) NOT NULL CHECK (mnozstvo_kg > 0),
    vysledna_verzia BIGINT NOT NULL,
    vytvorene TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- outbox: neodoslané operácie, jeden riadok pre každý cieľový uzol
-- zmaže sa až po potvrdení od cieľového uzla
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

-- logy uzla, panel ich berie cez GET /db
CREATE TABLE IF NOT EXISTS logy (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cas TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    zdroj TEXT NOT NULL,     -- 'app' alebo 'worker'
    uroven TEXT NOT NULL,    -- INFO, WARNING, ERROR
    sprava TEXT NOT NULL
);

-- stav uzla (jeden riadok)
--   synchronizacia_zapnuta - prepínač v paneli, keď je vypnutá, zmeny čakajú v outboxe
--   naplneny - nový uzol si najprv stiahne dáta od ostatných, dovtedy odmieta zápisy
CREATE TABLE IF NOT EXISTS stav_uzla (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    synchronizacia_zapnuta BOOLEAN NOT NULL,
    naplneny BOOLEAN NOT NULL
);
INSERT INTO stav_uzla (id, synchronizacia_zapnuta, naplneny)
VALUES (1, FALSE, FALSE)
ON CONFLICT (id) DO NOTHING;
