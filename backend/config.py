"""Nastavenie uzla z premenných prostredia."""

import os
from ipaddress import ip_network

NODE_ID = os.environ["NODE_ID"]
NODES = [node.strip() for node in os.environ["NODES"].split(",") if node.strip()]
PEER_IDS = [node for node in NODES if node != NODE_ID]

# siete pre access.py
SYNC_NETWORK = ip_network(os.environ["SYNC_NETWORK"])
LOCAL_NETWORK = ip_network(os.environ["LOCAL_NETWORK"])


def peer_url(node_id: str) -> str:
    return f"http://sklad-{node_id.lower()}:8000"
