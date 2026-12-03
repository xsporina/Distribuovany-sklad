"""Konfigurácia uzla.

Uzol potrebuje iba vlastné NODE_ID a zoznam všetkých uzlov NODES.
Adresy ostatných uzlov sa odvodia z ich ID: uzol B je v sieti sklad-sync
dostupný ako http://sklad-b:8000 (alias nastavuje compose.yaml).
"""

import os
from ipaddress import ip_network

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
