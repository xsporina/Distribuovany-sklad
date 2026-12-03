"""Prijímač logov uzlov – beží na počítači spolu s panelom.

Docker na každom uzle posiela logy kontajnerov (syslog cez UDP) na port 5514.
Prijímač ich zapisuje do frontend/logs/uzly.log, odkiaľ ich zobrazuje panel.

Spustenie:  python frontend/log_receiver.py
"""

import socketserver
from datetime import datetime
from pathlib import Path

PORT = 5514
LOG_FILE = Path(__file__).parent / "logs" / "uzly.log"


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


LOG_FILE.parent.mkdir(exist_ok=True)
with socketserver.UDPServer(("0.0.0.0", PORT), SyslogHandler) as server:
    print(f"Prijímam logy na UDP porte {PORT} -> {LOG_FILE}")
    server.serve_forever()
