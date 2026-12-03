#!/usr/bin/env bash
# Instalación/actualización de WhatsApp MCP en el VPS (idempotente).
# Uso: sudo bash deploy/install.sh   (desde la raíz del repositorio copiado en /opt/whatsapp-mcp)
set -euo pipefail
cd "$(dirname "$0")"

umask 077
if [ ! -f .env ]; then
  cp .env.example .env
  key="$(head -c 32 /dev/urandom | base64)"
  sed -i "s|^WMCP_DATA_KEY=.*|WMCP_DATA_KEY=${key}|" .env
  echo "Creado deploy/.env con una clave de cifrado nueva (guárdala en un lugar seguro: sin ella los datos no se pueden leer)."
fi
chmod 600 .env
mkdir -p data
chown 10001:10001 data
chmod 700 data

docker compose build -q
docker compose up -d
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${WMCP_HOST_PORT:-8787}/healthz" >/dev/null 2>&1; then
    echo "Servidor en marcha:"; curl -s "http://127.0.0.1:${WMCP_HOST_PORT:-8787}/healthz"; echo
    exit 0
  fi
  sleep 1
done
echo "El servidor no respondió; revisa: docker compose logs" >&2
exit 1
