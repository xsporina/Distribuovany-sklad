# Distribuovaný sklad

Evidencia materiálov v troch skladoch (uzly **A, B, C**). Každý uzol má vlastnú
aplikáciu a vlastnú databázu. Zmena urobená na ľubovoľnom uzle sa replikuje na
ostatné. Pri výpadku siete uzol pracuje ďalej a chýbajúce zmeny sa doplnia, keď
je spojenie späť.

## Architektúra

```
        Uzol A (server 1)               Uzol B (server 2)              Uzol C (server 3)
  ┌──────────────────────────┐    ┌──────────────────────────┐    ┌───────────────────────┐
  │ app (FastAPI, port 8000) │    │ app                      │    │ app                   │
  │ worker (synchronizácia)  │◄──►│ worker                   │◄──►│ worker                │
  │ db (PostgreSQL + volume) │    │ db                       │    │ db                    │
  └──────────────────────────┘    └──────────────────────────┘    └───────────────────────┘
            ▲          Docker Swarm overlay sieť „sklad-sync“ (šifrovaná)       ▲
            └──────────── stavový panel (Streamlit): dáta, stav a logy uzlov ───┘
```

Všetky uzly používajú **rovnaký obraz**, líšia sa iba súborom `.env` (`NODE_ID`).

### Ako funguje replikácia (outbox)

1. Používateľ zmení materiál na uzle A (`POST /materials` …).
2. V **tej istej transakcii** sa zmena zapíše do tabuľky `outbox` – jeden riadok pre B a jeden pre C.
3. **Worker** každé 2 s pošle čakajúce riadky ostatným uzlom (`POST /sync/materials`), v poradí, v akom vznikli.
4. Až keď cieľ odpovie OK, riadok sa z outboxu zmaže → doručenie *at least once*.
5. Ak cieľ nie je dostupný, riadok zostane v outboxe (zapíše sa chyba a počet pokusov) a pošle sa v ďalšom kole.

### Pravidlá, vďaka ktorým nevznikajú konflikty ani duplicity

| Pravidlo | Kde |
|---|---|
| ID obsahuje uzol, ktorý záznam vytvoril (`A-MAT-1`, `B-POH-3`) → jedinečné v celom systéme | `api/materials.py` |
| Materiál smie meniť iba jeho **vlastník** (`sklad_id`) → dva uzly nemôžu meniť to isté | `api/materials.py`, `api/sync.py` |
| Každá zmena zvýši **verziu**; príjemca prepíše materiál iba novšou verziou | `api/sync.py` |
| Pohyb sa vloží iba ak ešte neexistuje (`ON CONFLICT DO NOTHING`) | `api/sync.py` |
| Každá operácia má **kontrolný súčet SHA-256**; pri nezhode ju príjemca odmietne | `node_sync/payload.py` |
| Prístup podľa siete: zo siete budovy (`LOCAL_NETWORK`) práca so skladom, zo siete uzlov (`SYNC_NETWORK`) iba replikácia a čítanie stavu, inak 403 | `api/access.py` |

Opakované doručenie tej istej operácie preto nič nepokazí – príjemca odpovie `uz_aktualna`.

### Nový uzol (prázdna databáza)

Uzol s novou databázou (prvé spustenie, alebo zmazaný volume) sa najprv naplní:

1. Kým nie je naplnený, odmieta zápisy materiálov (HTTP 503) – `main.py`.
2. Worker si od **všetkých** ostatných uzlov stiahne obsah databázy (`GET /db`)
   a uloží ho k sebe; pri rovnakom materiáli vyhrá novšia verzia – `worker.py`, `fill_node`.
3. Číslovanie vlastných ID posunie za obnovené záznamy (po `C-MAT-1` príde `C-MAT-2`).
4. Nastaví `naplneny = true` a odvtedy pracuje normálne.

Pri prvom spustení celého systému sú všetky uzly prázdne, takže sa naplnia
„ničím“, hneď ako sa navzájom vidia.

## Štruktúra projektu

```
backend/
  main.py              štart aplikácie, vytvorenie tabuliek
  config.py            NODE_ID, zoznam uzlov
  db/schema.sql        tabuľky: materialy, pohyby, outbox, logy, stav_uzla
  db/logs.py           logovanie do tabuľky logy
  api/materials.py     práca s materiálmi (vytvoriť, pohyb, premenovať, zmazať)
  api/sync.py          príjem replikácie, prepínač synchronizácie
  api/status.py        /health, /status (manifest), /db
  api/access.py        obmedzenie prístupu podľa siete
  node_sync/outbox.py  zápis zmeny do outboxu
  node_sync/payload.py kontrolný súčet
  node_sync/worker.py  odosielanie outboxu
frontend/panel.py      stavový panel (dáta, stav a logy všetkých uzlov)
tests/scenar_obhajoby.py  automatický test scenára z obhajoby
compose.yaml, Dockerfile, deploy.sh, .env
```

## Nasadenie

Na každom zo 3 serverov (v priečinku projektu, s vlastným `.env`):

```bash
sudo bash deploy.sh
```

Prvý uzol založí Docker Swarm a overlay sieť `sklad-sync` a vypíše token,
ktorý sa zapíše do `.env` ostatných uzlov. Kontajnery majú healthchecky
a `restart: unless-stopped`; dáta databázy sú vo volume `postgres_data`.

Stavový panel na notebooku: `frontend/.env` s
`NODE_URLS=http://<A>:8000,http://<B>:8000,http://<C>:8000`, potom
`streamlit run frontend/panel.py`.

### Logovanie

Každý uzol si svoje logy (API aj workera) ukladá trvalo do vlastnej databázy,
do tabuľky `logy` (`backend/db/logs.py`). Zapisujú sa zmeny dát, odoslanie
operácií, chyby spojenia (rovnaká chyba iba raz, kým sa nezmení) a naplnenie
uzla. Logy sa nereplikujú – každý uzol má iba svoje. Panel ich načíta zo
všetkých uzlov cez `GET /db` a zobrazí v jednej tabuľke zoradené podľa času.
Žiadna adresa log servera netreba. Výstup kontajnerov je ďalej v `docker logs`.

## API

| Metóda | Cesta | Popis |
|---|---|---|
| GET | `/materials` | zoznam materiálov |
| POST | `/materials` | nový materiál `{"nazov": "Oceľ"}` |
| PATCH | `/materials/{id}` | premenovanie |
| POST | `/materials/{id}/movement` | príjem / výdaj `{"typ": "prijem", "mnozstvo_kg": "10.50"}` |
| DELETE | `/materials/{id}` | zmazanie |
| GET | `/status` | outbox + manifest (počty, ID, verzie, kontrolné súčty) |
| GET | `/health` | healthcheck |
| PUT | `/sync/stav` | zapnutie / vypnutie synchronizácie |
| POST | `/sync/materials` | príjem replikácie (iba zo siete uzlov) |

Z adresy mimo siete budovy a siete uzlov odpovie uzol na všetko `403`
(okrem `127.0.0.1` – healthcheck). Overenie: z notebooku `http://<uzol>:8000/docs`
→ `POST /sync/materials` → *Execute* → `403`.

## Scenár obhajoby

Automaticky (pri odpojení / pripojení / reštarte počká na Enter):

```bash
python tests/scenar_obhajoby.py http://<A>:8000 http://<B>:8000 http://<C>:8000
```

Odpojenie uzla B (na serveri B):

```bash
docker network disconnect sklad-sync sklad-b-app-1
docker network disconnect sklad-sync sklad-b-worker-1
```

Pripojenie späť:

```bash
docker network connect --alias sklad-b sklad-sync sklad-b-app-1
docker network connect sklad-sync sklad-b-worker-1
```

Reštart uzla: `docker compose restart` v priečinku uzla.

| Krok | Čo ukázať |
|---|---|
| 1. Spustenie A, B, C | panel: všetky uzly odpovedajú |
| 2. Údaj na A → replikácia | materiál sa objaví v stĺpcoch B a C |
| 3. Odpojenie B | panel: B nedostupný zo siete uzlov |
| 4. Rôzne údaje na A aj B | B zapisuje ďalej lokálne |
| 5. Synchronizácia počas výpadku | panel: „→ B: čaká N, Uzol je nedostupný“ – nič sa nestratilo |
| 6.–7. Pripojenie B | outboxy sa vyprázdnia, „Dáta sú zhodné“ |
| 8. Opakovaná synchronizácia | prepínač vypnúť/zapnúť – počty a súčty sa nezmenia |
| 9. Porovnanie manifestov | `/status` – rovnaký kontrolný súčet na všetkých uzloch |
| 10. Reštart uzla | dáta zostanú (volume) |
| 11. (navyše) Nový uzol | `docker compose down -v && docker compose up -d` na C → C sa naplní od A a B |

## Obmedzenia

- Nový uzol čaká na naplnenie, kým neodpovedajú všetky ostatné uzly.
- Materiál môže upravovať iba sklad, ktorý ho vytvoril (zámerne – tým sa vyhneme konfliktom).
