import os

import psycopg


def get_connection():
    """Spojenie s databázou uzla. Použitie: `with get_connection() as c:` –
    na konci bloku sa transakcia potvrdí (pri chybe sa vráti späť)."""
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=3,
    )
