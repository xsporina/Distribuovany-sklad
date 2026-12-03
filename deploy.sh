#!/usr/bin/env bash
# Nasadenie jedného uzla skladu na Linux server.
#
# Použitie (na serveri, v priečinku projektu, s pripraveným .env):
#   sudo bash deploy.sh
#
# Prvý uzol (prázdny SWARM_JOIN_TOKEN v .env) založí swarm a sieť sklad-sync
# a vypíše token pre ďalšie uzly. Ostatné uzly sa s tokenom pripoja.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ]; then
    echo "Chýba súbor .env s nastavením uzla." >&2
    exit 1
fi
set -a
source .env
set +a

echo "== 1/4 Docker"
if ! command -v docker >/dev/null; then
    curl -fsSL https://get.docker.com | sh
fi

echo "== 2/4 Aktualizácia kódu z GitHubu"
sudo -u "${SUDO_USER:-$USER}" git pull --ff-only

echo "== 3/4 Swarm"
if [ "$(docker info --format '{{.Swarm.LocalNodeState}}')" != "active" ]; then
    if [ -z "${SWARM_JOIN_TOKEN:-}" ]; then
        docker swarm init --advertise-addr "$SWARM_ADDR"
    else
        docker swarm join --advertise-addr "$SWARM_ADDR" \
            --token "$SWARM_JOIN_TOKEN" "$SWARM_MANAGER:2377"
    fi
fi

if [ -z "${SWARM_JOIN_TOKEN:-}" ] && ! docker network inspect sklad-sync >/dev/null 2>&1; then
    docker network create --driver overlay --attachable --opt encrypted \
        --subnet "$SYNC_NETWORK" sklad-sync
fi

echo "== 4/4 Spustenie uzla $NODE_ID"
docker compose up -d --build --wait
docker compose ps

if [ -z "${SWARM_JOIN_TOKEN:-}" ]; then
    echo
    echo "Do .env ďalších uzlov zapíšte:"
    echo "  SWARM_MANAGER=$SWARM_ADDR"
    echo "  SWARM_JOIN_TOKEN=$(docker swarm join-token -q worker)"
fi
