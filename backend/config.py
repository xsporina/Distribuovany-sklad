"""Konfigurácia uzla.

Uzol potrebuje iba vlastné NODE_ID a zoznam všetkých uzlov NODES.
Adresy ostatných uzlov sa odvodia z ich ID: uzol B je v sieti sklad-sync
dostupný ako http://sklad-b:8000 (alias nastavuje compose.yaml).
"""

import hashlib
import os
from ipaddress import ip_network
from pathlib import Path


def _program_version() -> str:
    """Kontrolný súčet kódu uzla (všetky .py a .sql v backend/).
    Rovnaký kód = rovnaká verzia; každá zmena kódu = iná verzia."""
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in (".py", ".sql"):
            digest.update(path.relative_to(root).as_posix().encode())
            # Konce riadkov podľa systému (Windows / Linux) verziu nemenia.
            digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:12]


# Uzly si synchronizáciu vymieňajú iba pri rovnakej verzii programu
# (hlavička VERSION_HEADER – posiela ju sender.py, kontroluje main.py).
APP_VERSION = _program_version()
VERSION_HEADER = "X-Verzia-Programu"

NODE_ID = os.environ["NODE_ID"]
NODES = [node.strip() for node in os.environ["NODES"].split(",") if node.strip()]

if NODE_ID not in NODES:
    raise RuntimeError(f"NODE_ID={NODE_ID} nie je v zozname NODES={NODES}.")

PEER_IDS = [node for node in NODES if node != NODE_ID]

# Siete, z ktorých uzol prijíma požiadavky (pozri backend/access.py).
SYNC_NETWORK = ip_network(os.environ["SYNC_NETWORK"])
LOCAL_NETWORK = ip_network(os.environ["LOCAL_NETWORK"])


PEER_PORT = 8000


def peer_host(node_id: str) -> str:
    return f"sklad-{node_id.lower()}"


def peer_url(node_id: str) -> str:
    return f"http://{peer_host(node_id)}:{PEER_PORT}"
