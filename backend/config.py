"""Konfigurácia uzla – berie sa z premenných prostredia (nastavuje compose.yaml).

Uzol potrebuje iba vlastné NODE_ID a zoznam všetkých uzlov NODES.
Ostatné uzly nájde v sieti sklad-sync podľa mena: uzol B = http://sklad-b:8000.
"""

import os
from ipaddress import ip_network

NODE_ID = os.environ["NODE_ID"]
NODES = [node.strip() for node in os.environ["NODES"].split(",") if node.strip()]
PEER_IDS = [node for node in NODES if node != NODE_ID]

# Siete, z ktorých uzol prijíma požiadavky (backend/api/access.py):
# zo siete uzlov replikáciu, zo siete budovy prácu so skladom.
SYNC_NETWORK = ip_network(os.environ["SYNC_NETWORK"])
LOCAL_NETWORK = ip_network(os.environ["LOCAL_NETWORK"])


def peer_url(node_id: str) -> str:
    return f"http://sklad-{node_id.lower()}:8000"
