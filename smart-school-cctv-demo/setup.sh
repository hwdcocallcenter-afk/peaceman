#!/usr/bin/env bash
# One-time setup (macOS/Linux): venv, dependencies, face models, .env, frontend build.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
cd "$root/backend"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python scripts/download_models.py
if [ ! -f "$root/.env" ]; then
  pw="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 14)"
  sec="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  sed -e "s/^ADMIN_PASSWORD=.*/ADMIN_PASSWORD=$pw/" -e "s/^SESSION_SECRET=.*/SESSION_SECRET=$sec/" "$root/.env.example" > "$root/.env"
  echo "Created .env. Admin login: admin / $pw"
fi
cd "$root/frontend" && npm install && npm run build
echo "Setup complete. Run ./start.sh"
