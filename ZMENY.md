# Zmeny oproti pôvodnej verzii

Cieľ: jednoduchší kód na obhajobu bez straty bodovaných funkcií.
Backend + panel: z ~1 860 na ~950 riadkov.

## Odstránené (za tieto veci nie sú body)

| Čo | Kde bolo | Prečo |
|---|---|---|
| Kontrola verzie programu (hash kódu, hlavička `X-Verzia-Programu`, odmietnutie pri rôznej verzii) | `config.py`, `main.py`, `worker.py`, panel | nie je v zadaní |
| Samostatné vlákna pre každý uzol (kontrola spojenia + odosielanie) | `worker.py` | nahradené jedným cyklom každé 2 s |
| `sender.py` (advisory lock, dávky, odklad pokusu `dalsi_pokus`) | `node_sync/sender.py` | zlúčené do `worker.py`, beží iba jeden worker na uzol, preto zámok netreba |
| Tabuľky `dostupnost_uzlov` a `stav_workera` | `schema.sql`, `status.py` | chybu spojenia ukazuje outbox; stav workera ukazuje Docker healthcheck |
| Kontroly „rovnaká verzia – iný obsah“, „pohyb nepatrí k materiálu“, „konflikt vlastníka“ pri príjme | `sync.py` | pri ID s predponou uzla a úpravách iba vlastníkom nemôžu nastať |
| Limit `MAX_QUANTITY_KG`, `UNIQUE` obmedzenia navyše, `fetch_one` | `materials.py`, `schema.sql`, `connection.py` | zbytočná zložitosť |
| Manifest podľa vlastníka (`podla_vlastnika`) | `status.py` | stačí celkový súčet + položky |
| Centrálne logovanie cez syslog (UDP) na notebook, `LOG_ADDRESS`, prijímač logov v paneli | `compose.yaml`, `.env`, `panel.py` | nahradené logmi v databáze uzla (pozri Zjednodušené) |

## Zjednodušené

| Čo | Pôvodne | Teraz |
|---|---|---|
| **Naplnenie nového uzla** (`fill_node`) | ~150 riadkov: čaká na všetky uzly, rozlišuje naplnené/nenaplnené uzly, vlastné materiály berie z kópií, znova posiela všetky vlastné materiály do outboxu | ~50 riadkov: stiahne `/db` od všetkých uzlov, novšia verzia vyhrá, posunie číslovanie ID, hotovo |
| Blokovanie zápisov kým uzol nie je naplnený | blokovalo všetko okrem GET a `/sync/stav` (aj replikáciu) | blokuje iba zápisy materiálov (replikácia je bezpečná vďaka verziám) |
| Worker | 2 vlákna na uzol + vlákno naplnenia + heartbeat do DB | jeden `while True` cyklus |
| Príjem replikácie | ~160 riadkov | ~60 riadkov: kontrolný súčet → vlastník → `INSERT … ON CONFLICT` |
| Panel | stavová tabuľka + samostatné hlásenia | jeden stĺpec na uzol: počty, súčet, prepínač, stav outboxu |
| Synchronizácia po štarte | vypnutá (treba zapnúť v paneli) | zapnutá |
| Logovanie | Docker posiela logy kontajnerov cez syslog na notebook (`LOG_ADDRESS`), panel ich prijíma na UDP 5514 a ukladá do súboru | každý uzol ukladá svoje logy trvalo do tabuľky `logy` vo svojej databáze; panel ich načíta cez `GET /db` a zoradí podľa času; žiadna IP adresa log servera |

## Zachované (bodované)

outbox v rovnakej transakcii ako zmena · doručenie „at least once“ · idempotentný
príjem (verzie, `ON CONFLICT`) · ID s predponou uzla · úpravy iba vlastníkom ·
kontrolný súčet SHA-256 · manifest (`/status`) · naplnenie nového uzla ·
obmedzenie prístupu podľa siete (`access.py`, bez zmeny) · healthchecky · volume · Swarm overlay sieť · `deploy.sh` · stavový panel

## Pridané

- `README.md` (bol prázdny) – architektúra, pravidlá, nasadenie, API, scenár obhajoby
- `tests/scenar_obhajoby.py` – automatický test jednotného scenára (10 krokov) + krok 11: nový uzol
- `backend/db/logs.py` + tabuľka `logy` – trvalé logy uzla v jeho databáze
- `ZMENY.md` – tento súbor

## Pozor pri nasadení

Zmenila sa schéma databázy → pred prvým spustením novej verzie zmazať staré
volumes na každom uzle: `docker compose down -v`.
