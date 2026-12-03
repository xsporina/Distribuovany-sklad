"""Stavový panel distribuovaného skladu (Streamlit).

Každé 3 sekundy sa opýta API každého uzla (GET /status a GET /db)
a zobrazí stav všetkých uzlov a obsah ich databáz na jednej stránke.

Dá sa spustiť dvoma spôsobmi:
  * na uzle – kontajner „panel“ v compose.yaml; uzly hľadá v sieti
    sklad-sync podľa zoznamu NODES (http://sklad-a:8000, ...),
  * na počítači – streamlit run frontend/panel.py; adresy uzlov sú
    vo frontend/.env (NODE_URLS).
"""

import os
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

if "NODE_URLS" in os.environ:
    NODE_URLS = [url.strip() for url in os.environ["NODE_URLS"].split(",") if url.strip()]
else:
    NODE_URLS = [
        f"http://sklad-{node.strip().lower()}:8000"
        for node in os.environ["NODES"].split(",")
        if node.strip()
    ]

# Logy zo všetkých uzlov, ktoré zbiera frontend/log_receiver.py.
LOG_FILE = Path(__file__).parent / "logs" / "uzly.log"
# Pravidelné požiadavky healthchecku a panela – v logoch ich predvolene skryjeme.
ROUTINE_REQUESTS = ('"GET /health ', '"GET /status ', '"GET /db ')


def load_logs(limit=300):
    """Posledné riadky logov, najnovšie navrchu."""
    rows = []
    for line in reversed(LOG_FILE.read_text(encoding="utf-8").splitlines()[-limit:]):
        parts = line.split("\t", 2)
        if len(parts) == 3:
            time, container, message = parts
            # kontajner sklad-a-app-1 -> uzol A
            node = container.split("-")[1].upper() if container.startswith("sklad-") else ""
            rows.append({"Čas": time, "Uzol": node, "Kontajner": container, "Správa": message})
    return rows


def load_node(url):
    """Stav a obsah databázy jedného uzla, alebo None, ak uzol neodpovedá."""
    try:
        status = requests.get(f"{url}/status", timeout=2).json()
        db = requests.get(f"{url}/db", timeout=2).json()
    except requests.RequestException:
        return None
    return {"stav": status, "databaza": db}


def status_row(url, node):
    """Jeden riadok tabuľky „Stav uzlov“."""
    if node is None:
        return {"Uzol": url, "Stav": "nedostupný"}

    status = node["stav"]
    manifest = status["manifest"]
    return {
        "Uzol": status["uzol"],
        "Stav": "online",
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


st.set_page_config(page_title="Stav uzlov", layout="wide")
st.title("Distribuovaný sklad – stav uzlov")

if st.button("Spustiť synchronizáciu na všetkých uzloch"):
    for url in NODE_URLS:
        try:
            requests.post(f"{url}/sync/run", timeout=30)
        except requests.RequestException:
            st.toast(f"{url} neodpovedá")


@st.fragment(run_every=3)
def panel():
    nodes = [load_node(url) for url in NODE_URLS]
    online = [node for node in nodes if node is not None]
    checksums = {node["stav"]["manifest"]["kontrolny_sucet"] for node in online}

    st.write(
        ("Všetky uzly odpovedajú. " if len(online) == len(nodes) else "Niektoré uzly neodpovedajú. ")
        + ("Dáta sú zhodné." if len(checksums) == 1 else "Dáta sa líšia.")
    )

    st.subheader("Stav uzlov")
    st.dataframe([status_row(url, node) for url, node in zip(NODE_URLS, nodes)], hide_index=True)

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
        hide_routine = st.checkbox("Skryť healthcheck a požiadavky panela", value=True)
        st.dataframe(
            [
                row
                for row in logs
                if (node_filter == "všetky" or row["Uzol"] == node_filter)
                and not (hide_routine and any(r in row["Správa"] for r in ROUTINE_REQUESTS))
            ],
            hide_index=True,
        )


panel()
