"""Stavový panel distribuovaného skladu (Streamlit).

Každé 3 sekundy sa opýta API každého uzla (GET /status a GET /db)
a zobrazí stav všetkých uzlov a obsah ich databáz na jednej stránke.

Dá sa spustiť dvoma spôsobmi:
  * na uzle – kontajner „panel“ v compose.yaml; uzly hľadá v sieti
    sklad-sync podľa zoznamu NODES (http://sklad-a:8000, ...),
  * na počítači – streamlit run frontend/panel.py; adresy uzlov sú
    vo frontend/.env (NODE_URLS). Panel tu zároveň prijíma logy uzlov.
"""

import os
import socketserver
import threading
from datetime import datetime
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# Na počítači sú adresy uzlov vo frontend/.env, v kontajneri nie.
RUNS_ON_PC = "NODE_URLS" in os.environ

if RUNS_ON_PC:
    NODE_URLS = [url.strip() for url in os.environ["NODE_URLS"].split(",") if url.strip()]
else:
    NODE_URLS = [
        f"http://sklad-{node.strip().lower()}:8000"
        for node in os.environ["NODES"].split(",")
        if node.strip()
    ]

# Docker na každom uzle posiela logy kontajnerov (syslog cez UDP) na tento
# port (LOG_ADDRESS v .env uzla); panel ich zapisuje do LOG_FILE.
LOG_PORT = 5514
LOG_FILE = Path(__file__).parent / "logs" / "uzly.log"
# Značka riadkov logu so zmenou dát, ktorú urobil človek (backend/api/materials.py).
CHANGE_MARKER = "ZMENA: "


class SyslogHandler(socketserver.BaseRequestHandler):
    def handle(self):
        # Formát RFC 5424: <PRI>1 ČAS HOST KONTAJNER PID MSGID DATA SPRÁVA
        parts = self.request[0].decode("utf-8", errors="replace").strip().split(" ", 7)
        if len(parts) < 8:
            return

        _, timestamp, _, container, _, _, _, message = parts
        try:
            time = datetime.fromisoformat(timestamp).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            time = timestamp

        with LOG_FILE.open("a", encoding="utf-8") as log:
            log.write(f"{time}\t{container}\t{message}\n")


@st.cache_resource
def start_log_receiver():
    """Prijímač logov uzlov – spustí sa raz so Streamlitom a beží na pozadí."""
    LOG_FILE.parent.mkdir(exist_ok=True)
    LOG_FILE.touch()
    try:
        server = socketserver.UDPServer(("0.0.0.0", LOG_PORT), SyslogHandler)
    except OSError:
        # Port už používa iný spustený panel – ten logy zapisuje do toho istého súboru.
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def load_logs(limit=300):
    """Posledné zmeny dát z logov uzlov, najnovšie navrchu."""
    rows = []
    for line in reversed(LOG_FILE.read_text(encoding="utf-8").splitlines()):
        parts = line.split("\t", 2)
        if len(parts) == 3 and CHANGE_MARKER in parts[2]:
            time, container, message = parts
            # kontajner sklad-a-app-1 -> uzol A
            node = container.split("-")[1].upper() if container.startswith("sklad-") else ""
            rows.append({"Čas": time, "Uzol": node, "Zmena": message.split(CHANGE_MARKER, 1)[1]})
            if len(rows) == limit:
                break
    return rows


def load_node(url):
    """Stav a obsah databázy jedného uzla, alebo None, ak uzol neodpovedá."""
    try:
        response = requests.get(f"{url}/status", timeout=2)
        db = requests.get(f"{url}/db", timeout=2).json()
    except requests.RequestException:
        return None
    return {
        "stav": response.json(),
        "databaza": db,
        # Kontrolný súčet kódu uzla (backend/config.py).
        "verzia": response.headers.get("X-Verzia-Programu"),
    }


def status_row(url, node):
    """Jeden riadok tabuľky „Stav uzlov“."""
    if node is None:
        return {"Uzol": url, "Stav": "nedostupný"}

    status = node["stav"]
    manifest = status["manifest"]
    return {
        "Uzol": status["uzol"],
        "Stav": "online" if status["naplneny"] else "čaká na naplnenie",
        "Synchronizácia": "zapnutá" if status["synchronizacia_zapnuta"] else "vypnutá",
        "Verzia programu": node["verzia"],
        "Materiály": manifest["materialy"]["spolu"],
        "Pohyby": manifest["pohyby"]["spolu"],
        "Kontrolný súčet": manifest["kontrolny_sucet"][:12],
        "Spojenie s uzlami": ", ".join(
            f"{peer}: {'áno' if info['dostupny'] else 'nie'}"
            for peer, info in status["ostatne_uzly"].items()
        ),
        "Neodoslané": ", ".join(f"pre {t}: {o['caka']}" for t, o in status["outbox"].items()),
        "Worker pred (s)": status["worker_posledny_beh_pred_s"],
    }


def own_materials(url):
    """Materiály, ktoré vlastní uzol na adrese url.
    None, ak uzol neodpovedá alebo z tejto siete nepovoľuje zmeny."""
    try:
        health = requests.get(f"{url}/health", timeout=2)
        materials = requests.get(f"{url}/materials", timeout=2)
    except requests.RequestException:
        return None
    if not (health.ok and materials.ok):
        return None
    node_id = health.json()["uzol"]
    return [m for m in materials.json() if m["sklad_id"] == node_id]


def call_api(method, url, **kwargs):
    """Zavolá endpoint, ktorý mení dáta, a výsledok ukáže po obnovení stránky."""
    try:
        response = requests.request(method, url, timeout=5, **kwargs)
        if response.ok:
            message = "Hotovo."
        else:
            message = f"Chyba {response.status_code}: {response.json().get('detail')}"
    except requests.RequestException:
        message = f"{url} neodpovedá."
    st.session_state["vysledok"] = message
    st.rerun()


def edit_section():
    """Formuláre na zmenu dát – materiál sa dá meniť iba na uzle, ktorý ho vlastní."""
    st.subheader("Úpravy")
    if "vysledok" in st.session_state:
        st.info(st.session_state.pop("vysledok"))

    url = st.selectbox("Uzol", NODE_URLS)
    materials = own_materials(url)
    if materials is None:
        st.warning("Uzol neodpovedá alebo z tejto siete nepovoľuje zmeny.")
        return

    labels = {f"{m['id']} – {m['nazov']} ({m['mnozstvo_kg']} kg)": m["id"] for m in materials}
    add_tab, move_tab, rename_tab, delete_tab = st.tabs(
        ["Pridať materiál", "Príjem / výdaj", "Premenovať", "Zmazať"]
    )

    with add_tab, st.form("pridat"):
        name = st.text_input("Názov")
        if st.form_submit_button("Pridať"):
            call_api("POST", f"{url}/materials", json={"nazov": name})

    with move_tab, st.form("pohyb"):
        label = st.selectbox("Materiál", labels)
        kind = st.radio("Typ", ["prijem", "vydaj"], horizontal=True)
        amount = st.number_input("Množstvo (kg)", min_value=0.01, value=1.0, format="%.2f")
        if st.form_submit_button("Zapísať") and label:
            call_api(
                "POST",
                f"{url}/materials/{labels[label]}/movement",
                json={"typ": kind, "mnozstvo_kg": f"{amount:.2f}"},
            )

    with rename_tab, st.form("premenovat"):
        label = st.selectbox("Materiál", labels)
        name = st.text_input("Nový názov")
        if st.form_submit_button("Premenovať") and label:
            call_api("PATCH", f"{url}/materials/{labels[label]}", json={"nazov": name})

    with delete_tab, st.form("zmazat"):
        label = st.selectbox("Materiál", labels)
        if st.form_submit_button("Zmazať") and label:
            call_api("DELETE", f"{url}/materials/{labels[label]}")


st.set_page_config(page_title="Stav uzlov", layout="wide")
st.title("Distribuovaný sklad – stav uzlov")

if RUNS_ON_PC:
    start_log_receiver()


def load_sync_states():
    """Stav synchronizácie na uzloch, ktoré odpovedajú: {url: zapnutá}."""
    states = {}
    for url in NODE_URLS:
        try:
            states[url] = requests.get(f"{url}/status", timeout=2).json()["synchronizacia_zapnuta"]
        except (requests.RequestException, ValueError, KeyError):
            pass
    return states


def set_sync(enabled):
    """Zapne alebo vypne synchronizáciu na všetkých uzloch."""
    failed = []
    for url in NODE_URLS:
        try:
            ok = requests.put(f"{url}/sync/stav", json={"zapnuta": enabled}, timeout=5).ok
        except requests.RequestException:
            ok = False
        if not ok:
            failed.append(url)
    if failed:
        st.session_state["vysledok"] = (
            f"Synchronizáciu sa nepodarilo {'zapnúť' if enabled else 'vypnúť'} "
            f"na uzloch: {', '.join(failed)}."
        )


def sync_section():
    """Prepínač synchronizácie – platí pre všetky uzly naraz."""
    states = load_sync_states()
    sync_on = bool(states) and all(states.values())
    st.toggle(
        "Synchronizácia",
        value=sync_on,
        key=f"synchronizacia_{sync_on}",
        on_change=set_sync,
        args=(not sync_on,),
    )
    if len(set(states.values())) > 1:
        enabled_on = [url for url, enabled in states.items() if enabled]
        st.warning(f"Synchronizácia je zapnutá iba na uzloch: {', '.join(enabled_on)}.")


sync_section()
edit_section()


def sync_messages(online):
    """Stav synchronizácie medzi uzlami slovami – iba dvojice s neodoslanými zmenami."""
    messages = 0
    for node in online:
        status = node["stav"]
        source = status["uzol"]
        if not status["naplneny"]:
            if status["synchronizacia_zapnuta"]:
                st.info(
                    f"Uzol {source} je nový a napĺňa sa dátami od ostatných uzlov "
                    "(čaká, kým odpovedia všetky)."
                )
            else:
                st.info(
                    f"Uzol {source} je nový – naplní sa dátami od ostatných uzlov "
                    "po zapnutí synchronizácie. Dovtedy doň nemožno zapisovať."
                )
            messages += 1
        for target, outbox in status["outbox"].items():
            if outbox["caka"] == 0:
                continue
            if not status["synchronizacia_zapnuta"]:
                st.info(
                    f"{source} → {target}: synchronizácia je vypnutá, "
                    f"neodoslané zmeny čakajú na uzle {source}."
                )
            elif outbox["posledna_chyba"]:
                error = outbox["posledna_chyba"]
                if error.startswith("Uzol je nedostupný"):
                    reason = f"uzol {target} je nedostupný"
                elif "inej verzii programu" in error:
                    reason = f"uzol {target} beží na inej verzii programu"
                else:
                    reason = f"uzol {target} zmeny odmietol"
                st.error(
                    f"{source} → {target}: synchronizácia zlyháva, {reason}. "
                    f"Neodoslané zmeny zostávajú uložené na uzle {source} "
                    "a odošlú sa po obnovení spojenia."
                )
            else:
                st.info(f"{source} → {target}: zmeny sa odosielajú.")
            messages += 1
    if messages == 0:
        st.success("Všetky zmeny sú odoslané.")


@st.fragment(run_every=3)
def panel():
    nodes = [load_node(url) for url in NODE_URLS]
    online = [node for node in nodes if node is not None]
    checksums = {node["stav"]["manifest"]["kontrolny_sucet"] for node in online}
    versions = {node["verzia"] for node in online}

    st.write(
        ("Všetky uzly odpovedajú. " if len(online) == len(nodes) else "Niektoré uzly neodpovedajú. ")
        + ("Dáta sú zhodné." if len(checksums) == 1 else "Dáta sa líšia.")
    )
    if len(versions) > 1:
        st.error(
            "Uzly bežia na rôznych verziách programu – synchronizácia medzi nimi "
            "neprebieha, kým ich neaktualizujete na rovnakú verziu."
        )

    st.subheader("Stav uzlov")
    st.dataframe([status_row(url, node) for url, node in zip(NODE_URLS, nodes)], hide_index=True)

    st.subheader("Synchronizácia")
    sync_messages(online)

    # Obsah databáz – uzly vedľa seba, aby sa dali porovnať.
    for table, title in [("materialy", "Materiály"), ("pohyby", "Pohyby"), ("outbox", "Outbox")]:
        st.subheader(title)
        for column, url, node in zip(st.columns(len(nodes)), NODE_URLS, nodes):
            with column:
                if node is None:
                    st.caption(url)
                    st.error("Uzol neodpovedá.")
                else:
                    st.caption(f"Uzol {node['databaza']['uzol']}")
                    st.dataframe(node["databaza"][table], hide_index=True)

    # Logy sú len v paneli na počítači, kde beží prijímač logov.
    if LOG_FILE.exists():
        st.subheader("Logy uzlov")
        logs = load_logs()
        node_filter = st.selectbox("Uzol", ["všetky", *sorted({row["Uzol"] for row in logs})])
        st.dataframe(
            [row for row in logs if node_filter == "všetky" or row["Uzol"] == node_filter],
            hide_index=True,
        )


panel()
