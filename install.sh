#!/usr/bin/env bash
# Luxury Glass Admin — installer for PasarGuard servers.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "Run as root: sudo bash install.sh"; exit 1; fi
cd "$(dirname "$0")"

read -rp "Panel domain (e.g. panel.example.com): " DOMAIN
read -rp "PasarGuard panel URL [https://127.0.0.1:8000]: " PG_URL
PG_URL="${PG_URL:-https://127.0.0.1:8000}"
read -rsp "PasarGuard API Key: " API_KEY; echo
[ -n "$DOMAIN" ] && [ -n "$API_KEY" ] || { echo "Domain and API key are required."; exit 1; }

echo "==> Installing files"
mkdir -p /opt/luxury-panel/logs /var/www/luxury-panel
cp backend/backend.py backend/collector.py /opt/luxury-panel/
cp frontend/index.html frontend/style.css frontend/app.js \
   frontend/manifest.json frontend/sw.js frontend/icon.svg /var/www/luxury-panel/
chmod 644 /var/www/luxury-panel/*
chmod 700 /opt/luxury-panel/backend.py /opt/luxury-panel/collector.py

# PWA icons (generated locally, no binary assets in the repo)
python3 - <<'PY'
import struct, zlib
def png(size, path):
    rows = []
    for y in range(size):
        t = y / size
        r, g, b = int(124 + (67 - 124) * t), int(58 - 2 * t), int(237 - 35 * t)
        rows.append(b"\x00" + bytes([r, g, b]) * size)
    raw = b"".join(rows)
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    data = (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))
    open(path, "wb").write(data)
png(192, "/var/www/luxury-panel/icon-192.png")
png(512, "/var/www/luxury-panel/icon-512.png")
PY
chmod 644 /var/www/luxury-panel/icon-*.png

echo "==> Saving API key (root-only)"
printf '%s' "$API_KEY" > /root/.pg_api_key
chmod 600 /root/.pg_api_key

echo "==> systemd services"
sed "s|__PG_URL__|$PG_URL|g" deploy/luxury-panel.service > /etc/systemd/system/luxury-panel.service
cp deploy/luxury-collector.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now luxury-panel luxury-collector

echo "==> nginx"
sed "s|__DOMAIN__|$DOMAIN|g" deploy/nginx.conf.example > /etc/nginx/sites-available/luxury-panel
ln -sf /etc/nginx/sites-available/luxury-panel /etc/nginx/sites-enabled/luxury-panel
nginx -t && systemctl reload nginx

echo
echo "Done. Panel is live at http://$DOMAIN"
echo "Get SSL:  certbot --nginx -d $DOMAIN"
echo "Login with your PasarGuard admin username/password."
