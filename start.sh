#!/usr/bin/env bash
# spustenie uzla v kontajneri app: API (hlavný proces) + stavový panel
# panel beží v tom istom kontajneri, aby volal API cez 127.0.0.1 (access.py tam povoľuje všetko)
set -u

# panel sa pri páde sám znovu spustí, API tým nie je dotknuté
(
    while true; do
        streamlit run frontend/panel.py --server.headless true \
            --server.port 8501 --browser.gatherUsageStats false
        sleep 2
    done
) &

# API ako hlavný proces kontajnera (pri jeho páde sa kontajner reštartuje)
exec python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
