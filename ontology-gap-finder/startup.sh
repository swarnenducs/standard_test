#!/usr/bin/env bash
# Startup script for Azure App Service (Linux, Python 3.12).
# Set it as the startup command:  bash startup.sh
#
# 1. Installs ODBC Driver 18 for SQL Server (needed for "Execute in Fabric").
#    The container filesystem outside /home is reset on restart, so this runs on
#    every cold start; it is skipped when the driver is already present.
# 2. Uses the Python environment built during deployment (antenv).
# 3. Keeps uploaded ontology versions and results under /home (persistent).
# 4. Starts the UI on 0.0.0.0:$PORT so https://<app>.azurewebsites.net serves it.
#
# A failed ODBC install does not stop the app: the UI still runs, only
# "Execute in Fabric" reports that the driver is missing.
set -uo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"
echo "[startup] $(date) app dir: $APP_DIR"

# --- 1. ODBC Driver 18 for SQL Server ----------------------------------------
install_odbc() {
  if odbcinst -q -d -n "ODBC Driver 18 for SQL Server" >/dev/null 2>&1; then
    echo "[startup] ODBC Driver 18 already installed"
    return 0
  fi
  if [ "$(id -u)" != "0" ]; then
    echo "[startup] WARN not root; cannot install ODBC Driver 18"
    return 1
  fi
  # shellcheck disable=SC1091
  . /etc/os-release
  echo "[startup] Installing ODBC Driver 18 for ${ID} ${VERSION_ID}"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq || return 1
  apt-get install -y -qq curl ca-certificates gnupg unixodbc >/dev/null || return 1
  # Microsoft's repo config package for this distro/version (Debian 11/12, Ubuntu 20.04/22.04/24.04).
  curl -fsSL "https://packages.microsoft.com/config/${ID}/${VERSION_ID}/packages-microsoft-prod.deb" \
    -o /tmp/packages-microsoft-prod.deb || return 1
  dpkg -i /tmp/packages-microsoft-prod.deb >/dev/null || return 1
  rm -f /tmp/packages-microsoft-prod.deb
  apt-get update -qq || return 1
  ACCEPT_EULA=Y apt-get install -y -qq msodbcsql18 >/dev/null || return 1
  echo "[startup] ODBC Driver 18 installed"
}

if [ "${SKIP_ODBC_INSTALL:-false}" != "true" ]; then
  install_odbc || echo "[startup] WARN ODBC Driver 18 install failed; Execute in Fabric will not work"
fi

# --- 2. Python environment -----------------------------------------------------
# With SCM_DO_BUILD_DURING_DEPLOYMENT=true, Oryx installs requirements.txt into
# ./antenv during deployment. Use it if present; otherwise install now.
if [ -d "antenv" ]; then
  # shellcheck disable=SC1091
  source antenv/bin/activate
elif [ -z "${VIRTUAL_ENV:-}" ]; then
  echo "[startup] antenv not found: installing requirements"
  python -m pip install --no-cache-dir -q -r requirements.txt || { echo "[startup] pip install failed"; exit 1; }
fi

python - <<'PY' || true
try:
    import pyodbc
    print("[startup] pyodbc", pyodbc.version, "drivers:", pyodbc.drivers())
except Exception as exc:  # noqa: BLE001
    print("[startup] WARN pyodbc not usable:", exc)
PY

# --- 3. Persistent storage -----------------------------------------------------
# /home is persistent on App Service; the app folder may be replaced on deploy.
if [ -d "/home/site" ]; then
  export ONTOLOGY_DIR="${ONTOLOGY_DIR:-/home/data/ontology}"
  export RESULTS_DIR="${RESULTS_DIR:-/home/data/results}"
fi
mkdir -p "${ONTOLOGY_DIR:-data/ontology}" "${RESULTS_DIR:-data/results}"

# --- 4. Server -----------------------------------------------------------------
export HOST="0.0.0.0"
export PORT="${PORT:-${WEBSITES_PORT:-8000}}"
export GRADIO_ANALYTICS_ENABLED="False"
export PYTHONUNBUFFERED=1

echo "[startup] Ontology Gap Finder on ${HOST}:${PORT}"
echo "[startup] ONTOLOGY_DIR=${ONTOLOGY_DIR:-data/ontology} RESULTS_DIR=${RESULTS_DIR:-data/results}"
exec python main.py
