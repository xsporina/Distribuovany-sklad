"""Stavový panel distribuovaného skladu (Streamlit).

Každé 3 sekundy sa opýta všetkých uzlov (GET /status a GET /db) a zobrazí
ich stav a obsah databáz vedľa seba, aby sa dali porovnať. Logy, ktoré si
každý uzol ukladá do svojej databázy, spojí do jednej tabuľky podľa času.

Spustenie:
  * na uzle – kontajner „panel“ (docker compose --profile panel up -d);
    uzly nájde v sieti sklad-sync podľa NODES (http://sklad-a:8000, ...),
  * na notebooku – streamlit run frontend/panel.py; adresy uzlov sú vo
    frontend/.env (NODE_URLS=http://10.1.0.10:8000,...).
"""

import os
from datetime import datetime
from pathlib import Path

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

if "NODE_URLS" in os.environ:
    NODE_URLS = [u.strip() for u in os.environ["NODE_URLS"].split(",") if u.strip()]
else:
    NODE_URLS = [f"http://sklad-{n.strip().lower()}:8000" for n in os.environ["NODES"].split(",")]


# --- Komunikácia s uzlami ---------------------------------------------------

def load_node(url):
    """Stav a obsah databázy uzla, alebo None, ak uzol neodpovedá."""
    try:
        status = requests.get(f"{url}/status", timeout=2).json()
        db = requests.get(f"{url}/db", timeout=2).json()
    except (requests.RequestException, ValueError):
        return None
    return {"stav": status, "db": db}


def call_api(method, url, **kwargs):
    try:
        response = requests.request(method, url, timeout=5, **kwargs)
        message = "Hotovo." if response.ok else f"Chyba {response.status_code}: {response.json().get('detail')}"
    except requests.RequestException:
        message = f"{url} neodpovedá."
    st.session_state["vysledok"] = message
    st.rerun()


# --- Stránka ---------------------------------------------------------------

st.set_page_config(page_title="Stav uzlov", layout="wide")
st.title("Distribuovaný sklad – stav uzlov")


def edit_section():
    """Formuláre na zmenu dát – materiál sa dá meniť iba na uzle, ktorý ho vlastní."""
    st.subheader("Úpravy")
    if "vysledok" in st.session_state:
        st.info(st.session_state.pop("vysledok"))

    url = st.selectbox("Uzol", NODE_URLS)
    try:
        node_id = requests.get(f"{url}/health", timeout=2).json()["uzol"]
        materials = requests.get(f"{url}/materials", timeout=2).json()
    except (requests.RequestException, ValueError, KeyError):
        st.warning("Uzol neodpovedá.")
        return
    own = {f"{m['id']} – {m['nazov']} ({m['mnozstvo_kg']} kg)": m["id"]
           for m in materials if m["sklad_id"] == node_id}

    add_tab, move_tab, rename_tab, delete_tab = st.tabs(
        ["Pridať materiál", "Príjem / výdaj", "Premenovať", "Zmazať"])

    with add_tab, st.form("pridat"):
        name = st.text_input("Názov")
        if st.form_submit_button("Pridať"):
            call_api("POST", f"{url}/materials", json={"nazov": name})

    with move_tab, st.form("pohyb"):
        label = st.selectbox("Materiál", own)
        kind = st.radio("Typ", ["prijem", "vydaj"], horizontal=True)
        amount = st.number_input("Množstvo (kg)", min_value=0.01, value=1.0, format="%.2f")
        if st.form_submit_button("Zapísať") and label:
            call_api("POST", f"{url}/materials/{own[label]}/movement",
                     json={"typ": kind, "mnozstvo_kg": f"{amount:.2f}"})

    with rename_tab, st.form("premenovat"):
        label = st.selectbox("Materiál", own)
        name = st.text_input("Nový názov")
        if st.form_submit_button("Premenovať") and label:
            call_api("PATCH", f"{url}/materials/{own[label]}", json={"nazov": name})

    with delete_tab, st.form("zmazat"):
        label = st.selectbox("Materiál", own)
        if st.form_submit_button("Zmazať") and label:
            call_api("DELETE", f"{url}/materials/{own[label]}")


edit_section()


@st.fragment(run_every=3)
def panel():
    nodes = [load_node(url) for url in NODE_URLS]
    online = [n for n in nodes if n]
    checksums = {n["stav"]["manifest"]["kontrolny_sucet"] for n in online}
    st.write(
        ("Všetky uzly odpovedajú. " if len(online) == len(nodes) else "Niektoré uzly neodpovedajú. ")
        + ("**Dáta sú zhodné.**" if len(checksums) == 1 else "**Dáta sa líšia.**")
    )

    # Stav uzlov + prepínač synchronizácie
    st.subheader("Stav uzlov")
    for column, url, node in zip(st.columns(len(nodes)), NODE_URLS, nodes):
        with column:
            if node is None:
                st.error(f"{url} – nedostupný")
                continue
            s = node["stav"]
            m = s["manifest"]
            st.markdown(f"**Uzol {s['uzol']}**")
            if not s["naplneny"]:
                st.warning("Nový uzol – čaká na naplnenie dátami od ostatných uzlov")
            st.text(f"Materiály: {m['pocet_materialov']}   Pohyby: {m['pocet_pohybov']}\n"
                    f"Kontrolný súčet: {m['kontrolny_sucet'][:12]}")
            enabled = s["synchronizacia_zapnuta"]
            if st.toggle("Synchronizácia", value=enabled, key=f"sync_{url}_{enabled}") != enabled:
                requests.put(f"{url}/sync/stav", json={"zapnuta": not enabled}, timeout=5)
            for target, info in s["outbox"].items():
                if info["caka"] == 0:
                    st.success(f"→ {target}: všetko odoslané")
                elif not enabled:
                    st.info(f"→ {target}: čaká {info['caka']} (synchronizácia vypnutá)")
                elif info["chyba"]:
                    st.error(f"→ {target}: čaká {info['caka']}, {info['chyba']}")
                else:
                    st.info(f"→ {target}: odosiela sa {info['caka']}")

    # Obsah databáz vedľa seba
    for table, title in [("materialy", "Materiály"), ("pohyby", "Pohyby"), ("outbox", "Outbox")]:
        st.subheader(title)
        for column, url, node in zip(st.columns(len(nodes)), NODE_URLS, nodes):
            with column:
                if node is None:
                    st.caption(f"{url} neodpovedá")
                else:
                    st.caption(f"Uzol {node['db']['uzol']}")
                    st.dataframe(node["db"][table], hide_index=True)

    # Logy všetkých uzlov spolu, najnovšie navrchu
    st.subheader("Logy uzlov")
    logs = [
        {"Čas": datetime.fromisoformat(row["cas"]).astimezone(), "Uzol": node["db"]["uzol"],
         "Zdroj": row["zdroj"], "Úroveň": row["uroven"], "Správa": row["sprava"]}
        for node in online for row in node["db"]["logy"]
    ]
    logs.sort(key=lambda row: row["Čas"], reverse=True)
    for row in logs:
        row["Čas"] = row["Čas"].strftime("%Y-%m-%d %H:%M:%S")
    st.dataframe(logs, hide_index=True, use_container_width=True)


panel()
