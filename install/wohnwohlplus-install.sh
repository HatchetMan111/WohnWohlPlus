#!/usr/bin/env bash
#
# wohnwohlplus-install.sh
# Laeuft INNERHALB des LXC-Containers (als root). Wird vom Host-Script
# ct/wohnwohlplus.sh per `pct exec` bzw. direkt per curl|bash aufgerufen.
#
# Idempotent: kann beliebig oft erneut ausgefuehrt werden (Update-Pfad).
#
set -euo pipefail

# ---------------------------------------------------------------------------
# Konfiguration (per Umgebungsvariable ueberschreibbar)
# ---------------------------------------------------------------------------
APP_REPO="${APP_REPO:-https://github.com/HatchetMan111/WohnWohlPlus.git}"
APP_REF="${APP_REF:-main}"
APP_DIR="${APP_DIR:-/opt/wohnwohlplus}"
APP_USER="${APP_USER:-wohnwohlplus}"
WEB_PORT="${WWP_WEB_PORT:-8099}"
CONTAINER_TZ="${CONTAINER_TZ:-Europe/Berlin}"

LOG_FILE="/var/log/wohnwohlplus-install.log"
( umask 077; touch "$LOG_FILE" )  # enthaelt am Ende das generierte Admin-Passwort - nicht world-readable
exec > >(tee -a "$LOG_FILE") 2>&1

# ---------------------------------------------------------------------------
# Fehlerbehandlung: bei jedem Fehler die komplette Kette ausgeben, nicht nur
# die letzte Zeile.
# ---------------------------------------------------------------------------
on_error() {
  local exit_code=$?
  local line_no=${BASH_LINENO[0]:-unknown}
  local cmd=${BASH_COMMAND:-unknown}
  echo
  echo "############################################################"
  echo "FEHLER bei der Installation"
  echo "  Exit-Code : ${exit_code}"
  echo "  Zeile     : ${line_no}"
  echo "  Befehl    : ${cmd}"
  echo "  Call-Stack:"
  local i=0
  while caller "$i" >/dev/null 2>&1; do
    echo "    -> $(caller "$i")"
    i=$((i + 1))
  done
  echo "  Vollstaendiges Log: ${LOG_FILE}"
  echo "  Fuer eine detaillierte Nachvollziehung erneut ausfuehren mit:"
  echo "    bash -x $0"
  echo "############################################################"
  exit "${exit_code}"
}
trap on_error ERR

msg_info()  { echo -e "\e[36m[INFO]\e[0m $*"; }
msg_ok()    { echo -e "\e[32m[ OK ]\e[0m $*"; }
msg_error() { echo -e "\e[31m[FAIL]\e[0m $*"; }

if [[ $EUID -ne 0 ]]; then
  msg_error "Dieses Script muss als root laufen (im LXC-Container)."
  exit 1
fi

# ---------------------------------------------------------------------------
# 1) Zeitzone setzen (wichtig: Baseline-/Alert-Logik rechnet in lokaler Zeit)
# ---------------------------------------------------------------------------
msg_info "Setze Zeitzone auf ${CONTAINER_TZ}"
if [[ -f "/usr/share/zoneinfo/${CONTAINER_TZ}" ]]; then
  ln -sf "/usr/share/zoneinfo/${CONTAINER_TZ}" /etc/localtime
  echo "${CONTAINER_TZ}" > /etc/timezone
  DEBIAN_FRONTEND=noninteractive dpkg-reconfigure -f noninteractive tzdata >/dev/null 2>&1 || true
  msg_ok "Zeitzone gesetzt: $(cat /etc/timezone)"
else
  msg_error "Unbekannte Zeitzone '${CONTAINER_TZ}', ueberspringe (Default-Zeitzone des Images bleibt aktiv)"
fi

# ---------------------------------------------------------------------------
# 2) Systempakete
# ---------------------------------------------------------------------------
msg_info "Aktualisiere Paketquellen"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq

msg_info "Installiere Systemabhaengigkeiten"
apt-get install -qq -y \
  python3 python3-venv python3-pip \
  git curl ca-certificates sqlite3 tar \
  >/dev/null
msg_ok "Systempakete installiert"

# ---------------------------------------------------------------------------
# 3) Systembenutzer
# ---------------------------------------------------------------------------
if ! id "${APP_USER}" >/dev/null 2>&1; then
  msg_info "Lege Systembenutzer '${APP_USER}' an"
  useradd --system --home-dir "${APP_DIR}" --shell /usr/sbin/nologin --create-home "${APP_USER}"
  msg_ok "Benutzer angelegt"
else
  msg_ok "Benutzer '${APP_USER}' existiert bereits"
fi

# ---------------------------------------------------------------------------
# 4) App-Code holen (git clone, falls schon vorhanden, git pull -> das ist
#    der Update-Pfad). Wenn 'git clone' scheitert (z.B. weil das Git-
#    Protokoll/github.com in diesem Netzwerk blockiert oder eingeschraenkt
#    ist, waehrend reines HTTPS per curl funktioniert - das war der
#    urspruengliche Fehlerfall hier), wird automatisch auf einen
#    Tarball-Download per curl von codeload.github.com ausgewichen. Das
#    nutzt exakt den Transportweg, der zum Laden dieses Scripts bereits
#    nachweislich funktioniert hat.
# ---------------------------------------------------------------------------
if [[ -d "${APP_DIR}/.git" ]]; then
  msg_info "Bestehende Installation gefunden, aktualisiere Code (git pull)"
  if ! GIT_PULL_OUTPUT=$(
    git -C "${APP_DIR}" fetch --quiet origin "${APP_REF}" 2>&1 \
    && git -C "${APP_DIR}" checkout --quiet "${APP_REF}" 2>&1 \
    && git -C "${APP_DIR}" reset --quiet --hard "origin/${APP_REF}" 2>&1
  ); then
    msg_error "git pull fehlgeschlagen:"
    echo "${GIT_PULL_OUTPUT}"
    exit 1
  fi
  msg_ok "Code aktualisiert auf $(git -C "${APP_DIR}" rev-parse --short HEAD)"
else
  mkdir -p "${APP_DIR}"
  msg_info "Klone Repository ${APP_REPO} (${APP_REF}) nach ${APP_DIR}"
  if CLONE_OUTPUT=$(git clone --branch "${APP_REF}" "${APP_REPO}" "${APP_DIR}" 2>&1); then
    msg_ok "Repository geklont (git)"
  else
    msg_error "git clone fehlgeschlagen:"
    echo "${CLONE_OUTPUT}"
    msg_info "Fallback: lade Code stattdessen als Tarball per curl (umgeht das Git-Protokoll)"

    # "https://github.com/OWNER/REPO.git" bzw. ohne ".git" -> "OWNER/REPO"
    OWNER_REPO="$(echo "${APP_REPO}" | sed -E 's#^https://github\.com/##; s#\.git$##')"
    TARBALL_URL="https://codeload.github.com/${OWNER_REPO}/tar.gz/refs/heads/${APP_REF}"

    rm -rf "${APP_DIR:?}"/*
    if ! curl -fsSL "${TARBALL_URL}" -o /tmp/wohnwohlplus-src.tar.gz; then
      msg_error "Tarball-Download ebenfalls fehlgeschlagen: ${TARBALL_URL}"
      msg_error "Weder 'git clone' noch curl-Tarball-Download funktionieren."
      msg_error "Bitte im Container manuell pruefen:"
      msg_error "  curl -v https://github.com"
      msg_error "  getent hosts github.com codeload.github.com"
      exit 1
    fi
    tar -xzf /tmp/wohnwohlplus-src.tar.gz -C "${APP_DIR}" --strip-components=1
    rm -f /tmp/wohnwohlplus-src.tar.gz
    msg_ok "Code per Tarball geladen (kein Git-Protokoll noetig)"
    msg_info "Hinweis: Ohne '.git'-Verzeichnis laedt ein spaeteres Update den Code komplett neu statt inkrementell per 'git pull' - bei diesem kleinen Projekt unproblematisch."
  fi
fi

mkdir -p "${APP_DIR}/data"

# ---------------------------------------------------------------------------
# 5) Python-Umgebung
# ---------------------------------------------------------------------------
if [[ ! -d "${APP_DIR}/.venv" ]]; then
  msg_info "Erzeuge Python-venv"
  python3 -m venv "${APP_DIR}/.venv"
fi

msg_info "Installiere/aktualisiere Python-Abhaengigkeiten"
"${APP_DIR}/.venv/bin/pip" install --quiet --upgrade pip
"${APP_DIR}/.venv/bin/pip" install --quiet -r "${APP_DIR}/app/requirements.txt"
msg_ok "Python-Abhaengigkeiten installiert"

# ---------------------------------------------------------------------------
# 6) Konfigurationsdatei (.env) - wird NUR beim allerersten Lauf angelegt,
#    damit ein Update bestehende HA/MQTT/Telegram-Zugangsdaten nicht ueberschreibt.
#    Das Admin-Passwort wird NICHT hier generiert: die App legt beim ersten
#    Start selbst einen Standard-Login ('admin') in der Datenbank an, der
#    direkt im Web-UI unter Einstellungen geaendert werden kann (siehe
#    app/core/db.py::_seed_admin_password). WWP_SESSION_SECRET (Cookie-
#    Signierschluessel, nicht nutzerseitig relevant) wird weiterhin hier
#    generiert und persistiert.
# ---------------------------------------------------------------------------
ENV_JUST_CREATED=0
if [[ ! -f "${APP_DIR}/.env" ]]; then
  msg_info "Lege Standard-Konfiguration ${APP_DIR}/.env an"
  GENERATED_SESSION_SECRET="$("${APP_DIR}/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  cat > "${APP_DIR}/.env" <<EOF
# WohnWohlPlus Konfiguration - bitte anpassen und danach:
#   systemctl restart wohnwohlplus
WWP_WEB_HOST=0.0.0.0
WWP_WEB_PORT=${WEB_PORT}
WWP_DATA_DIR=${APP_DIR}/data
WWP_DB_PATH=${APP_DIR}/data/wohnwohlplus.db

# Web-UI-Login: Standard-Passwort ist "admin" (in der Datenbank hinterlegt,
# NICHT hier) - bitte direkt nach dem ersten Login unter Einstellungen
# aendern. WWP_ADMIN_PASSWORD hier wird nur beim ALLERERSTEN Start als
# abweichender Startwert beruecksichtigt, falls gesetzt.
WWP_ADMIN_PASSWORD=
WWP_SESSION_SECRET=${GENERATED_SESSION_SECRET}

# Sensor-Backend: home_assistant | mqtt | both
WWP_BACKEND_MODE=both

# Home Assistant (Long-Lived Access Token: HA Profil -> Sicherheit -> Token)
WWP_HA_URL=
WWP_HA_TOKEN=

# MQTT (z.B. Zigbee2MQTT, auch ohne Home Assistant nutzbar)
WWP_MQTT_HOST=
WWP_MQTT_PORT=1883
WWP_MQTT_USERNAME=
WWP_MQTT_PASSWORD=
WWP_MQTT_PREFIX=zigbee2mqtt

# Telegram-Benachrichtigung (Bot ueber @BotFather anlegen)
WWP_TELEGRAM_TOKEN=
WWP_TELEGRAM_CHAT_IDS=

# Watchdog-Schwellwerte (Stunden)
WWP_DEVICE_OFFLINE_HOURS=24
WWP_BACKEND_SILENCE_HOURS=12

# Feature 2 (Sturzerkennung/Notruf): Basis-URL fuer die Bestaetigen-/
# Abbrechen-Links in den Telegram-Notfallnachrichten, z.B.
# http://192.168.1.50:8099 - ohne Eintrag wird versucht, die Container-IP
# selbst zu ermitteln (weniger zuverlaessig).
WWP_PUBLIC_URL=
EOF
  chmod 600 "${APP_DIR}/.env"
  ENV_JUST_CREATED=1
  msg_ok ".env angelegt (bitte HA/MQTT/Telegram-Zugangsdaten ergaenzen)"
else
  msg_ok "Bestehende .env gefunden, wird nicht ueberschrieben"
  chmod 600 "${APP_DIR}/.env"
fi

chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

# ---------------------------------------------------------------------------
# 7) systemd-Service
# ---------------------------------------------------------------------------
msg_info "Richte systemd-Service ein"
cp "${APP_DIR}/systemd/wohnwohlplus.service" /etc/systemd/system/wohnwohlplus.service
systemctl daemon-reload
systemctl enable --quiet wohnwohlplus
systemctl restart wohnwohlplus
msg_ok "systemd-Service (wohnwohlplus) aktiviert und gestartet"

# ---------------------------------------------------------------------------
# 8) Verifikation
# ---------------------------------------------------------------------------
msg_info "Warte auf Service-Start"
ATTEMPTS=0
until systemctl is-active --quiet wohnwohlplus || [[ $ATTEMPTS -ge 15 ]]; do
  sleep 1
  ATTEMPTS=$((ATTEMPTS + 1))
done

if ! systemctl is-active --quiet wohnwohlplus; then
  msg_error "Service 'wohnwohlplus' ist nicht aktiv. Journal-Auszug:"
  journalctl -u wohnwohlplus -n 50 --no-pager || true
  exit 1
fi
msg_ok "Service laeuft (systemctl is-active: $(systemctl is-active wohnwohlplus))"

msg_info "Pruefe Web-UI (HTTP-Check auf localhost:${WEB_PORT}/healthz)"
ATTEMPTS=0
until curl -fsS "http://127.0.0.1:${WEB_PORT}/healthz" >/dev/null 2>&1 || [[ $ATTEMPTS -ge 20 ]]; do
  sleep 1
  ATTEMPTS=$((ATTEMPTS + 1))
done

if ! curl -fsS "http://127.0.0.1:${WEB_PORT}/healthz" >/dev/null 2>&1; then
  msg_error "Web-UI antwortet nicht auf Port ${WEB_PORT}. Journal-Auszug:"
  journalctl -u wohnwohlplus -n 50 --no-pager || true
  exit 1
fi
msg_ok "Web-UI antwortet"

IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "############################################################"
msg_ok "Installation abgeschlossen"
echo "  Web-UI      : http://${IP_ADDR}:${WEB_PORT}"
if [[ "${ENV_JUST_CREATED}" == "1" ]]; then
  echo "  Login       : Passwort 'admin' -> bitte SOFORT unter"
  echo "                Einstellungen -> Login-Passwort aendern"
fi
echo "  Konfig-Datei: ${APP_DIR}/.env  (HA/MQTT/Telegram eintragen,"
echo "                dann: systemctl restart wohnwohlplus)"
echo "  Logs        : journalctl -u wohnwohlplus -f"
echo
echo "  Hinweis: Kein Medizinprodukt/zertifiziertes Hausnotrufsystem -"
echo "  Alerts sind statistische Hinweise, keine Diagnosen. Bei akuten"
echo "  Notfaellen immer zusaetzlich den Notruf (112) rufen."
echo "############################################################"
