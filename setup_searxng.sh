#!/usr/bin/env bash
set -e

echo "🔧 SearXNG OSINT setup (Recon mode)"

# dossiers
mkdir -p searxng-osint/{config,data}
cd searxng-osint

# settings.yml optimisé OSINT
cat > config/settings.yml <<'YAML'
use_default_settings: true

general:
  debug: false
  instance_name: "LeakScan OSINT Search"

server:
  bind_address: "0.0.0.0"
  port: 8080
  secret_key: "change-me-super-secret"
  limiter: false
  public_instance: false

search:
  safe_search: 0
  autocomplete: ""
  default_lang: "en"
  formats:
    - html
    - json

ui:
  static_use_hash: true
  default_theme: simple

engines:
  - name: google
    enabled: true
  - name: bing
    enabled: true
  - name: duckduckgo
    enabled: true
  - name: brave
    enabled: true
  - name: mojeek
    enabled: true
  - name: yandex
    enabled: true
  - name: ahmia
    enabled: true

outgoing:
  request_timeout: 15
  max_request_timeout: 30
  pool_connections: 100
  pool_maxsize: 100

redis:
  url: false
YAML

# docker-compose
cat > docker-compose.yml <<'YAML'
services:
  searxng:
    image: searxng/searxng:latest
    container_name: searxng-osint
    ports:
      - "8080:8080"
    volumes:
      - ./config:/etc/searxng
      - ./data:/var/lib/searxng
    environment:
      - SEARXNG_SETTINGS_PATH=/etc/searxng/settings.yml
    restart: unless-stopped
YAML

docker compose up -d

echo ""
echo "✅ SearXNG lancé"
echo "🌐 URL : http://localhost:8080"
echo "�� LeakScan : SEARX_URL=http://localhost:8080"
