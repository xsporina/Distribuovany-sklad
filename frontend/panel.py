"""Stavový panel (Streamlit).

Beží na každom uzle ako samostatná služba `panel` (compose.yaml) so sieťou zdieľanou s API.
Prístup iba z LOCAL_NETWORK uzla (kontrola na začiatku stránky).
Dáta sa dajú meniť iba v databáze tohto uzla (cez API na 127.0.0.1:8000).
Stav a databázy ostatných uzlov panel iba zobrazuje, každé 3 sekundy. Ak neodpovedajú,
panel funguje ďalej a ukazuje iba tento uzol.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from ipaddress import ip_address, ip_network

import requests
import streamlit as st

NODE_ID = os.environ["NODE_ID"]
LOCAL_NETWORK = ip_network(os.environ["LOCAL_NETWORK"])
NODES = [node.strip() for node in os.environ["NODES"].split(",") if node.strip()]
if NODE_ID not in NODES:
    NODES.insert(0, NODE_ID)

# vlastný uzol cez loopback, ostatné cez sieť sklad-sync (uzol X je na http://sklad-x:8000)
OWN_URL = "http://127.0.0.1:8000"
NODE_URLS = {node: OWN_URL if node == NODE_ID else f"http://sklad-{node.lower()}:8000"
             for node in NODES}


# komunikácia s uzlami

def load_node(url):
    """Stav a databáza uzla, alebo None ak neodpovedá."""
    try:
        status = requests.get(f"{url}/status", timeout=1)
        status.raise_for_status()
        db = requests.get(f"{url}/db", timeout=1)
        db.raise_for_status()
        return {"stav": status.json(), "db": db.json()}
    except (requests.RequestException, ValueError):
        return None


def load_all_nodes():
    """Načíta všetky uzly naraz, aby nedostupný uzol nezdržiaval ostatné."""
    with ThreadPoolExecutor(max_workers=len(NODES)) as pool:
        return list(pool.map(load_node, NODE_URLS.values()))


def call_api(method, path, **kwargs):
    """Zmena dát vždy iba na vlastnom uzle."""
    try:
        response = requests.request(method, f"{OWN_URL}{path}", timeout=5, **kwargs)
        message = "Hotovo." if response.ok else f"Chyba {response.status_code}: {response.json().get('detail')}"
    except (requests.RequestException, ValueError):
        message = f"Uzol {NODE_ID} neodpovedá."
    st.session_state["vysledok"] = message
    st.rerun()


# stránka

st.set_page_config(page_title=f"Stav uzlov – uzol {NODE_ID}", layout="wide")

# panel volá API cez 127.0.0.1, kde access.py povolí všetko, preto sa sieť klienta kontroluje tu:
# do panelu sa dostane iba prehliadač z LOCAL_NETWORK tohto uzla (neznáma adresa = zamietnuté)
try:
    client = ip_address(st.context.ip_address)
    if client.version == 6 and client.ipv4_mapped:  # ::ffff:10.1.0.10 je IPv4 adresa 10.1.0.10
        client = client.ipv4_mapped
except (TypeError, ValueError):
    client = None
if client is None or not (client in LOCAL_NETWORK or client.is_loopback):
    st.error(f"Prístup do panelu uzla {NODE_ID} je povolený iba z lokálnej siete {LOCAL_NETWORK}. "
             f"Vaša adresa: {client or 'neznáma'}.")
    st.stop()

st.markdown("<style>[data-stale='true'] { opacity: 1 !important; }</style>", unsafe_allow_html=True)  # bez blikania
st.title("Distribuovaný sklad – stav uzlov")


def edit_section():
    """Formuláre na úpravu dát tohto uzla (materiál sa dá meniť iba na uzle, ktorý ho vlastní)."""
    st.subheader(f"Úpravy – uzol {NODE_ID}")
    if "vysledok" in st.session_state:
        st.info(st.session_state.pop("vysledok"))

    try:
        response = requests.get(f"{OWN_URL}/materials", timeout=2)
        response.raise_for_status()
        materials = response.json()
    except (requests.RequestException, ValueError):
        st.warning(f"Uzol {NODE_ID} neodpovedá.")
        return
    own = {f"{m['id']} – {m['nazov']} ({m['mnozstvo_kg']} kg)": m["id"]
           for m in materials if m["sklad_id"] == NODE_ID}

    add_tab, move_tab, rename_tab, delete_tab = st.tabs(
        ["Pridať materiál", "Príjem / výdaj", "Premenovať", "Zmazať"])

    with add_tab, st.form("pridat"):
        name = st.text_input("Názov")
        if st.form_submit_button("Pridať"):
            call_api("POST", "/materials", json={"nazov": name})

    with move_tab, st.form("pohyb"):
        label = st.selectbox("Materiál", own)
        kind = st.radio("Typ", ["prijem", "vydaj"], horizontal=True)
        amount = st.number_input("Množstvo (kg)", min_value=0.01, value=1.0, format="%.2f")
        if st.form_submit_button("Zapísať") and label:
            call_api("POST", f"/materials/{own[label]}/movement",
                     json={"typ": kind, "mnozstvo_kg": f"{amount:.2f}"})

    with rename_tab, st.form("premenovat"):
        label = st.selectbox("Materiál", own)
        name = st.text_input("Nový názov")
        if st.form_submit_button("Premenovať") and label:
            call_api("PATCH", f"/materials/{own[label]}", json={"nazov": name})

    with delete_tab, st.form("zmazat"):
        label = st.selectbox("Materiál", own)
        if st.form_submit_button("Zmazať") and label:
            call_api("DELETE", f"/materials/{own[label]}")


edit_section()


@st.fragment(run_every=3)
def panel():
    nodes = load_all_nodes()
    online = [n for n in nodes if n]
    offline_ids = [node_id for node_id, n in zip(NODES, nodes) if n is None]

    summary = ["Všetky uzly odpovedajú." if not offline_ids
               else f"Neodpovedajú uzly: {', '.join(offline_ids)}."]
    if len(online) > 1:  # porovnávať sa dá, až keď odpovedajú aspoň dva uzly
        checksums = {n["stav"]["manifest"]["kontrolny_sucet"] for n in online}
        summary.append("**Dáta sú zhodné.**" if len(checksums) == 1 else "**Dáta sa líšia.**")
    st.write(" ".join(summary))

    # stav uzlov
    st.subheader("Stav uzlov")
    for column, node_id, node in zip(st.columns(len(NODES)), NODES, nodes):
        with column:
            if node is None:
                st.error(f"Uzol {node_id} – nedostupný")
                continue
            s = node["stav"]
            m = s["manifest"]
            own = node_id == NODE_ID
            st.markdown(f"**Uzol {s['uzol']}**" + (" (tento uzol)" if own else ""))
            if not s["naplneny"]:
                st.warning("Nový uzol – čaká na naplnenie dátami od ostatných uzlov")
            st.text(f"Materiály: {m['pocet_materialov']}   Pohyby: {m['pocet_pohybov']}\n"
                    f"Kontrolný súčet: {m['kontrolny_sucet'][:12]}")
            for target, info in s["outbox"].items():
                if info["caka"] == 0:
                    st.success(f"→ {target}: všetko odoslané")
                elif info["chyba"]:
                    st.error(f"→ {target}: čaká {info['caka']}, {info['chyba']}")
                else:
                    st.info(f"→ {target}: odosiela sa {info['caka']}")

    # databázy vedľa seba
    for table, title in [("materialy", "Materiály"), ("pohyby", "Pohyby"), ("outbox", "Outbox")]:
        st.subheader(title)
        for column, node_id, node in zip(st.columns(len(NODES)), NODES, nodes):
            with column:
                if node is None:
                    st.caption(f"Uzol {node_id} neodpovedá")
                else:
                    st.caption(f"Uzol {node['db']['uzol']}")
                    st.dataframe(node["db"][table], hide_index=True)

    # logy zo všetkých uzlov, ktoré odpovedajú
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
