#!/usr/bin/env bash
#
# wohnwohlplus-install.sh
# Laeuft INNERHALB des LXC-Containers (als root). Wird vom Host-Script
# ct/wohnwohlplus.sh per `pct exec` bzw. direkt per curl|bash aufgerufen.
#
# Idempotent: kann beliebig oft erneut ausgefuehrt werden (Update-Pfad).
#
set -Eeuo pipefail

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
STAGE_DIR=""
cleanup_tmp() {
  rm -f /tmp/wohnwohlplus-src.tar.gz
  if [[ -n "${STAGE_DIR}" && -d "${STAGE_DIR}" ]]; then
    rm -rf -- "${STAGE_DIR}"
  fi
}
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
  echo "  ACHTUNG: bash -x gibt auch Secrets aus der .env-Erzeugung aus -"
  echo "  das Log vor der Weitergabe geschwaerzt ansehen!"
  echo "############################################################"
  exit "${exit_code}"
}
trap on_error ERR
trap cleanup_tmp EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

msg_info()  { echo -e "\e[36m[INFO]\e[0m $*"; }
msg_ok()    { echo -e "\e[32m[ OK ]\e[0m $*"; }
msg_warn()  { echo -e "\e[33m[WARN]\e[0m $*"; }
msg_error() { echo -e "\e[31m[FAIL]\e[0m $*"; }

if [[ $EUID -ne 0 ]]; then
  msg_error "Dieses Script muss als root laufen (im LXC-Container)."
  exit 1
fi

exec 9>/var/lock/wohnwohlplus-install.lock
if ! flock -n 9; then
  msg_error "Ein anderer WohnWohlPlus-Install laeuft bereits (Lock: /var/lock/wohnwohlplus-install.lock)."
  exit 1
fi

die_config() { msg_error "Ungueltige Konfiguration: $1. Bitte Variable pruefen und erneut starten."; exit 1; }
if ! [[ "${WEB_PORT}" =~ ^[0-9]+$ ]] || (( WEB_PORT < 1 || WEB_PORT > 65535 )); then
  die_config "WWP_WEB_PORT='${WEB_PORT}' (erwartet: 1..65535)"
fi
[[ "${CONTAINER_TZ}" =~ ^[A-Za-z0-9_+\-/]+$ && "${CONTAINER_TZ}" != *".."* ]] || die_config "CONTAINER_TZ='${CONTAINER_TZ}' (erwartet z. B. Europe/Berlin oder UTC)"
[[ "${APP_USER}" =~ ^[a-z_][a-z0-9_-]*$ ]] || die_config "APP_USER='${APP_USER}' (erwartet: Kleinbuchstaben/Ziffern/_/-)"
[[ "${APP_DIR}" =~ ^/[A-Za-z0-9._/-]+$ && "${APP_DIR}" != "/" ]] || die_config "APP_DIR='${APP_DIR}' (erwartet: absoluter Pfad, z. B. /opt/wohnwohlplus)"
case "${APP_DIR}" in
  /|/etc|/usr|/var|/root|/bin|/sbin|/lib|/opt|/srv) die_config "APP_DIR='${APP_DIR}' ist ein Systemverzeichnis und wird nicht akzeptiert." ;;
esac

# ---------------------------------------------------------------------------
# 1) Zeitzone setzen (wichtig: Baseline-/Alert-Logik rechnet in lokaler Zeit)
# ---------------------------------------------------------------------------
msg_info "Setze Zeitzone auf ${CONTAINER_TZ}"
if [[ -f "/usr/share/zoneinfo/${CONTAINER_TZ}" ]]; then
  ln -sf "/usr/share/zoneinfo/${CONTAINER_TZ}" /etc/localtime
  echo "${CONTAINER_TZ}" > /etc/timezone
  DEBIAN_FRONTEND=noninteractive dpkg-reconfigure -f noninteractive tzdata >/dev/null 2>&1 || msg_warn "dpkg-reconfigure tzdata fehlgeschlagen - /etc/localtime wurde gesetzt, pruefen Sie ggf. manuell."
  msg_ok "Zeitzone gesetzt: $(cat /etc/timezone)"
else
  msg_warn "Unbekannte Zeitzone '${CONTAINER_TZ}', ueberspringe (Default-Zeitzone des Images bleibt aktiv)"
fi

# ---------------------------------------------------------------------------
# 2) Systempakete
# ---------------------------------------------------------------------------
msg_info "Aktualisiere Paketquellen"
export DEBIAN_FRONTEND=noninteractive
if ! APT_OUTPUT=$(apt-get update -qq 2>&1); then
  msg_error "apt-get update fehlgeschlagen:"
  echo "${APT_OUTPUT}"
  exit 1
fi

msg_info "Installiere Systemabhaengigkeiten"
if ! APT_OUTPUT=$(apt-get install -qq -y \
  python3 python3-venv python3-pip \
  git curl ca-certificates sqlite3 tar 2>&1); then
  msg_error "apt-get install fehlgeschlagen:"
  echo "${APT_OUTPUT}"
  exit 1
fi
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

    if ! curl -fsSL --proto '=https' --retry 3 "${TARBALL_URL}" -o /tmp/wohnwohlplus-src.tar.gz; then
      msg_error "Tarball-Download ebenfalls fehlgeschlagen: ${TARBALL_URL}"
      msg_error "Weder 'git clone' noch curl-Tarball-Download funktionieren."
      msg_error "Bitte im Container manuell pruefen:"
      msg_error "  curl -v https://github.com"
      msg_error "  getent hosts github.com codeload.github.com"
      exit 1
    fi
    STAGE_DIR="$(mktemp -d /tmp/wohnwohlplus-stage.XXXXXX)"
    tar -xzf /tmp/wohnwohlplus-src.tar.gz -C "${STAGE_DIR}" --strip-components=1
    rm -f /tmp/wohnwohlplus-src.tar.gz
    # Nur Code austauschen: data/ (DB!), .env und .venv bleiben erhalten -
    # sonst wuerde ein Update per Tarball die Datenbank loeschen.
    find "${APP_DIR}" -mindepth 1 -maxdepth 1 ! -name 'data' ! -name '.env' ! -name '.venv' -exec rm -rf -- {} +
    cp -a "${STAGE_DIR}/." "${APP_DIR}/"
    rm -rf -- "${STAGE_DIR}"
    STAGE_DIR=""
    msg_ok "Code per Tarball geladen (kein Git-Protokoll noetig)"
    msg_info "Hinweis: Ohne '.git'-Verzeichnis laedt ein spaeteres Update den Code komplett neu statt inkrementell per 'git pull' - 'data/' und '.env' bleiben dabei erhalten."
  fi
fi

mkdir -p "${APP_DIR}/data"

# ---------------------------------------------------------------------------
# 5) Python-Umgebung
# ---------------------------------------------------------------------------
if [[ ! -x "${APP_DIR}/.venv/bin/python" ]] || ! "${APP_DIR}/.venv/bin/python" -c 'import sys' >/dev/null 2>&1; then
  if [[ -e "${APP_DIR}/.venv" ]]; then
    msg_warn "Bestehende .venv ist unbrauchbar (z. B. abgebrochener Lauf) - lege sie neu an."
    rm -rf -- "${APP_DIR}/.venv"
  fi
  msg_info "Erzeuge Python-venv"
  python3 -m venv "${APP_DIR}/.venv"
fi

msg_info "Installiere/aktualisiere Python-Abhaengigkeiten"
if ! PIP_OUTPUT=$("${APP_DIR}/.venv/bin/pip" install --quiet -r "${APP_DIR}/app/requirements.txt" 2>&1); then
  msg_error "pip install fehlgeschlagen:"
  echo "${PIP_OUTPUT}"
  exit 1
fi
msg_ok "Python-Abhaengigkeiten installiert"

# ---------------------------------------------------------------------------
# 6) Konfigurationsdatei (.env) - wird NUR beim allerersten Lauf angelegt,
#    damit ein Update bestehende HA/MQTT/Telegram-Zugangsdaten nicht ueberschreibt.
#    Das Admin-Passwort wird hier als Zufallswert generiert und der App
#    per WWP_ADMIN_PASSWORD als Startwert uebergeben (die App seedet es
#    beim allerersten Start in die DB, siehe
#    app/core/db.py::_seed_admin_password). Kein hartcodiertes
#    Default-Passwort mehr. WWP_SESSION_SECRET (Cookie-Signierschluessel,
#    nicht nutzerseitig relevant) wird ebenfalls hier generiert.
# ---------------------------------------------------------------------------
ENV_JUST_CREATED=0
if [[ ! -f "${APP_DIR}/.env" ]]; then
  msg_info "Lege Standard-Konfiguration ${APP_DIR}/.env an"
  GENERATED_SESSION_SECRET="$("${APP_DIR}/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  GENERATED_ADMIN_PASSWORD="$("${APP_DIR}/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(18))')"
  cat > "${APP_DIR}/.env" <<EOF
# WohnWohlPlus Konfiguration - bitte anpassen und danach:
#   systemctl restart wohnwohlplus
WWP_WEB_HOST=0.0.0.0
WWP_WEB_PORT=${WEB_PORT}
WWP_DATA_DIR=${APP_DIR}/data
WWP_DB_PATH=${APP_DIR}/data/wohnwohlplus.db

# Web-UI-Login: Das Zufalls-Startpasswort wird bei der Installation
# generiert, am Ende der Ausgabe angezeigt und hier als Startwert
# gespeichert (App seedet es nur beim ALLERERSTEN Start in die DB).
# Bitte direkt nach dem ersten Login unter Einstellungen aendern -
# danach ist die UI-Aenderung massgeblich, dieser Wert wirkungslos.
WWP_ADMIN_PASSWORD=${GENERATED_ADMIN_PASSWORD}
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
if [[ -f /etc/systemd/system/wohnwohlplus.service ]] \
  && ! cmp -s "${APP_DIR}/systemd/wohnwohlplus.service" /etc/systemd/system/wohnwohlplus.service; then
  cp /etc/systemd/system/wohnwohlplus.service \
    "/etc/systemd/system/wohnwohlplus.service.bak-$(date +%Y%m%d%H%M%S)"
  msg_warn "Bestehende systemd-Unit wurde gesichert (.bak-Zeitstempel daneben)."
fi
cp "${APP_DIR}/systemd/wohnwohlplus.service" /etc/systemd/system/wohnwohlplus.service
if [[ "${APP_DIR}" != "/opt/wohnwohlplus" ]]; then
  sed -i "s|/opt/wohnwohlplus|${APP_DIR}|g" /etc/systemd/system/wohnwohlplus.service
  msg_info "systemd-Unit auf APP_DIR=${APP_DIR} angepasst"
fi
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
HEALTH_OK=0
for _ in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${WEB_PORT}/healthz" >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  sleep 1
done

if [[ "${HEALTH_OK}" != "1" ]]; then
  msg_error "Web-UI antwortet nicht auf Port ${WEB_PORT}. Journal-Auszug:"
  journalctl -u wohnwohlplus -n 50 --no-pager || true
  exit 1
fi
msg_ok "Web-UI antwortet"

IP_ADDR="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true)"
echo
echo "############################################################"
msg_ok "Installation abgeschlossen"
echo "  Web-UI      : http://${IP_ADDR}:${WEB_PORT}"
if [[ "${ENV_JUST_CREATED}" == "1" ]]; then
  echo "  Login       : Benutzer 'admin' mit dem generierten Zufallspasswort:"
  echo "                ${GENERATED_ADMIN_PASSWORD}"
  echo "                -> bitte SOFORT unter Einstellungen -> Login-Passwort aendern"
elif ! grep -qE '^WWP_ADMIN_PASSWORD=.+' "${APP_DIR}/.env" 2>/dev/null; then
  msg_warn "In der bestehenden .env ist kein WWP_ADMIN_PASSWORD gesetzt - falls das Passwort noch nie geaendert wurde, lautet es evtl. noch 'admin'. Bitte unter Einstellungen sofort aendern!"
fi
echo "  Konfig-Datei: ${APP_DIR}/.env  (HA/MQTT/Telegram eintragen,"
echo "                dann: systemctl restart wohnwohlplus)"
echo "  Logs        : journalctl -u wohnwohlplus -f"
echo
echo "  Hinweis: Kein Medizinprodukt/zertifiziertes Hausnotrufsystem -"
echo "  Alerts sind statistische Hinweise, keine Diagnosen. Bei akuten"
echo "  Notfaellen immer zusaetzlich den Notruf (112) rufen."
echo "############################################################"
