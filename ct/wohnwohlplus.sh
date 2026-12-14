#!/usr/bin/env bash
#
# wohnwohlplus.sh
# Laeuft AUF DEM PROXMOX-HOST. Erstellt einen LXC-Container und installiert
# darin WohnWohlPlus. Einzeiler:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)"
#
# Erneutes Ausfuehren mit derselben CTID aktualisiert eine bestehende
# Installation (git pull + Service-Neustart), statt einen zweiten
# Container anzulegen.
#
set -Eeuo pipefail

# ---------------------------------------------------------------------------
# Konfiguration (per Umgebungsvariable VOR dem Aufruf ueberschreibbar), z.B.:
#   CTID=150 CT_MEMORY=4096 bash -c "$(curl -fsSL .../wohnwohlplus.sh)"
# ---------------------------------------------------------------------------
CTID="${CTID:-}"                       # leer = naechste freie ID automatisch
CT_HOSTNAME="${CT_HOSTNAME:-wohnwohlplus}"
CT_CORES="${CT_CORES:-2}"
CT_MEMORY="${CT_MEMORY:-2048}"         # MB
CT_SWAP="${CT_SWAP:-512}"              # MB
CT_DISK_GB="${CT_DISK_GB:-8}"          # GB
CT_BRIDGE="${CT_BRIDGE:-vmbr0}"
CT_STORAGE="${CT_STORAGE:-local-lvm}"
CT_TEMPLATE_STORAGE="${CT_TEMPLATE_STORAGE:-local}"
CT_TEMPLATE_NAME="${CT_TEMPLATE_NAME:-}"   # leer = automatisch: debian-13-standard, sonst debian-12-standard (PVE 9 bzw. 8)
CONTAINER_TZ="${CONTAINER_TZ:-Europe/Berlin}"

APP_REPO="${APP_REPO:-https://github.com/HatchetMan111/WohnWohlPlus.git}"
APP_REF="${APP_REF:-main}"
WEB_PORT="${WWP_WEB_PORT:-8099}"
INSTALL_SCRIPT_URL="${INSTALL_SCRIPT_URL:-https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/${APP_REF}/install/wohnwohlplus-install.sh}"
INSTALL_SCRIPT_SHA256="${INSTALL_SCRIPT_SHA256:-}"   # optional: sha256 des Install-Scripts, wird vor der Ausfuehrung geprueft

LOG_FILE="/tmp/wohnwohlplus-host-install.log"
( umask 077; touch "$LOG_FILE" )
if [[ -f "$LOG_FILE" && "$(stat -c %s "$LOG_FILE" 2>/dev/null || echo 0)" -gt 1048576 ]]; then
  mv "$LOG_FILE" "${LOG_FILE}.old" 2>/dev/null || true
  ( umask 077; touch "$LOG_FILE" )
fi
exec > >(tee -a "$LOG_FILE") 2>&1

# ---------------------------------------------------------------------------
# Fehlerbehandlung (komplette Kette statt nur letzter Zeile)
# ---------------------------------------------------------------------------
CT_CREATED=0
on_error() {
  local exit_code=$?
  local line_no=${BASH_LINENO[0]:-unknown}
  local cmd=${BASH_COMMAND:-unknown}
  echo
  echo "############################################################"
  echo "FEHLER beim Erstellen/Konfigurieren des Containers"
  echo "  Exit-Code : ${exit_code}"
  echo "  Zeile     : ${line_no}"
  echo "  Befehl    : ${cmd}"
  echo "  Vollstaendiges Log: ${LOG_FILE}"
  if [[ "${CT_CREATED}" == "1" ]]; then
    echo "  Hinweis: Container ${CTID} wurde in diesem Lauf angelegt und bleibt"
    echo "           bestehen. Erneutes Ausfuehren mit derselben CTID setzt"
    echo "           die Installation fort (Update-Pfad), loescht nichts."
  fi
  echo "  Fuer eine detaillierte Nachvollziehung erneut ausfuehren mit:"
  echo "    bash -x -c \"\$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)\""
  echo "############################################################"
  exit "${exit_code}"
}
trap on_error ERR
trap 'exit 130' INT
trap 'exit 143' TERM

msg_info()  { echo -e "\e[36m[INFO]\e[0m $*"; }
msg_ok()    { echo -e "\e[32m[ OK ]\e[0m $*"; }
msg_warn()  { echo -e "\e[33m[WARN]\e[0m $*"; }
msg_error() { echo -e "\e[31m[FAIL]\e[0m $*"; }

if [[ $EUID -ne 0 ]]; then
  msg_error "Bitte als root auf dem Proxmox-Host ausfuehren."
  exit 1
fi

if ! command -v pct >/dev/null 2>&1; then
  msg_error "'pct' wurde nicht gefunden - dieses Script muss auf einem Proxmox-VE-Host laufen."
  exit 1
fi

exec 9>/var/lock/wohnwohlplus-host-install.lock
if ! flock -n 9; then
  msg_error "Ein anderer WohnWohlPlus-Host-Install laeuft bereits (Lock: /var/lock/wohnwohlplus-host-install.lock)."
  exit 1
fi

is_int_in_range() {
  [[ "$1" =~ ^[0-9]+$ ]] && (( $1 >= $2 && $1 <= $3 ))
}
die_config() { msg_error "Ungueltige Konfiguration: $1. Bitte Umgebungsvariable pruefen und erneut starten."; exit 1; }
if [[ -n "${CTID}" ]]; then is_int_in_range "${CTID}" 100 999999 || die_config "CTID='${CTID}' (erwartet: leer oder 100..999999)"; fi
is_int_in_range "${CT_CORES}" 1 64 || die_config "CT_CORES='${CT_CORES}' (erwartet: 1..64)"
is_int_in_range "${CT_MEMORY}" 256 1048576 || die_config "CT_MEMORY='${CT_MEMORY}' (erwartet: 256..1048576)"
is_int_in_range "${CT_SWAP}" 0 1048576 || die_config "CT_SWAP='${CT_SWAP}' (erwartet: 0..1048576)"
is_int_in_range "${CT_DISK_GB}" 2 10000 || die_config "CT_DISK_GB='${CT_DISK_GB}' (erwartet: 2..10000)"
is_int_in_range "${WEB_PORT}" 1 65535 || die_config "WWP_WEB_PORT='${WEB_PORT}' (erwartet: 1..65535)"
[[ "${CONTAINER_TZ}" =~ ^[A-Za-z0-9_+\-/]+$ && "${CONTAINER_TZ}" != *".."* ]] || die_config "CONTAINER_TZ='${CONTAINER_TZ}' (erwartet z. B. Europe/Berlin oder UTC)"
storage_is_active() {
  # $1 = Storage-ID, $2 = optionaler Content-Typ (z. B. vztmpl).
  # ACHTUNG: 'pvesm status' nimmt KEIN Positionsargument - der Storage
  # wird per --storage gefiltert (s. PVE Admin Guide, pvesm status).
  if [[ -n "${2:-}" ]]; then
    pvesm status --storage "$1" --content "$2" 2>/dev/null | awk -v s="$1" 'NR > 1 && $1 == s && $3 == "active" {found = 1} END {exit !found}'
  else
    pvesm status --storage "$1" 2>/dev/null | awk -v s="$1" 'NR > 1 && $1 == s && $3 == "active" {found = 1} END {exit !found}'
  fi
}
storage_is_active "${CT_STORAGE}" || die_config "CT_STORAGE='${CT_STORAGE}' nicht gefunden oder inaktiv ('pvesm status --storage ${CT_STORAGE}' pruefen)"
storage_is_active "${CT_TEMPLATE_STORAGE}" vztmpl || die_config "CT_TEMPLATE_STORAGE='${CT_TEMPLATE_STORAGE}' nicht gefunden, inaktiv oder ohne 'vztmpl'-Content ('pvesm status --storage ${CT_TEMPLATE_STORAGE}' pruefen)"
ip link show "${CT_BRIDGE}" >/dev/null 2>&1 || die_config "CT_BRIDGE='${CT_BRIDGE}' nicht vorhanden ('ip link show type bridge' pruefen)"

# ---------------------------------------------------------------------------
# 1) CTID bestimmen
# ---------------------------------------------------------------------------
if [[ -z "${CTID}" ]]; then
  CTID="$(pvesh get /cluster/nextid)"
  msg_info "Keine CTID angegeben, verwende naechste freie ID: ${CTID}"
fi

# ---------------------------------------------------------------------------
# 2) Container-Template sicherstellen
# ---------------------------------------------------------------------------
# WICHTIG: `pveam list <storage>` liefert in Spalte 1 bereits die volle
# Volume-ID im Format "<storage>:vztmpl/<dateiname>" (z.B.
# "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst"), NICHT nur den
# Dateinamen. Wird das direkt weiterverwendet, entsteht beim pct-create-
# Aufruf weiter unten ein doppelt praefigierter, ungueltiger Pfad wie
# "local:vztmpl/local:vztmpl/...". Deshalb hier zuerst die volle Volume-ID
# ermitteln (aus `pveam list`, falls schon vorhanden, oder nach dem
# Download selbst zusammensetzen) und erst danach sauber auf den reinen
# Dateinamen reduzieren.
declare -a TEMPLATE_CANDIDATES=()
if [[ -n "${CT_TEMPLATE_NAME}" ]]; then
  TEMPLATE_CANDIDATES=("${CT_TEMPLATE_NAME}")
else
  TEMPLATE_CANDIDATES=(debian-13-standard debian-12-standard)
fi
TEMPLATE_VOLID=""
for candidate in "${TEMPLATE_CANDIDATES[@]}"; do
  TEMPLATE_VOLID="$(pveam list "${CT_TEMPLATE_STORAGE}" 2>/dev/null | awk -v n="${candidate}" 'index($1, n) {print $1; exit}')"
  [[ -n "${TEMPLATE_VOLID}" ]] && break
done
if [[ -z "${TEMPLATE_VOLID}" ]]; then
  msg_info "Kein passendes Template vorhanden (${TEMPLATE_CANDIDATES[*]}), aktualisiere Template-Liste und lade es herunter"
  pveam update
  TEMPLATE_TO_DOWNLOAD=""
  for candidate in "${TEMPLATE_CANDIDATES[@]}"; do
    TEMPLATE_TO_DOWNLOAD="$(pveam available --section system | awk -v n="${candidate}" 'index($0, n) {print $2; exit}')"
    [[ -n "${TEMPLATE_TO_DOWNLOAD}" ]] && break
  done
  if [[ -z "${TEMPLATE_TO_DOWNLOAD}" ]]; then
    msg_error "Kein Template gefunden, das auf '${TEMPLATE_CANDIDATES[*]}' passt. 'pveam available' pruefen oder CT_TEMPLATE_NAME setzen."
    exit 1
  fi
  pveam download "${CT_TEMPLATE_STORAGE}" "${TEMPLATE_TO_DOWNLOAD}"
  TEMPLATE_VOLID="${CT_TEMPLATE_STORAGE}:vztmpl/${TEMPLATE_TO_DOWNLOAD}"
  msg_ok "Template heruntergeladen: ${TEMPLATE_VOLID}"
else
  msg_ok "Template bereits vorhanden: ${TEMPLATE_VOLID}"
fi
# Reinen Dateinamen extrahieren (alles nach dem letzten "/"), damit der
# pct-create-Aufruf unten ihn wieder korrekt mit "<storage>:vztmpl/" vor
# anstellen kann - unabhaengig davon, aus welchem der beiden Zweige oben
# TEMPLATE_VOLID stammt.
TEMPLATE_FILE="${TEMPLATE_VOLID##*/}"

# Sicherheitscheck: die zusammengebaute Volume-ID muss exakt so in
# `pveam list` auftauchen - sonst lieber jetzt mit klarer Meldung
# abbrechen statt mit Proxmox' kryptischer "unable to parse"-Fehlermeldung
# bei pct create.
EXPECTED_VOLID="${CT_TEMPLATE_STORAGE}:vztmpl/${TEMPLATE_FILE}"
if ! pveam list "${CT_TEMPLATE_STORAGE}" 2>/dev/null | awk '{print $1}' | grep -qxF "${EXPECTED_VOLID}"; then
  msg_error "Template-Volume-ID '${EXPECTED_VOLID}' nicht in 'pveam list ${CT_TEMPLATE_STORAGE}' gefunden."
  msg_error "Bitte manuell pruefen: pveam list ${CT_TEMPLATE_STORAGE}"
  exit 1
fi

# ---------------------------------------------------------------------------
# 3) Container anlegen (idempotent: existiert er schon, wird nur aktualisiert)
# ---------------------------------------------------------------------------
msg_info "Verwendete Konfiguration: CTID=${CTID} Hostname=${CT_HOSTNAME} ${CT_CORES} vCPU / ${CT_MEMORY}MB RAM / ${CT_DISK_GB}GB Disk auf Storage=${CT_STORAGE}, Bridge=${CT_BRIDGE}, Template=${TEMPLATE_VOLID}, Web-Port=${WEB_PORT}, TZ=${CONTAINER_TZ}"
if pct status "${CTID}" >/dev/null 2>&1; then
  existing_hostname="$(pct config "${CTID}" 2>/dev/null | awk -F': ' '/^hostname:/{print $2; exit}')"
  if [[ "${existing_hostname}" != "${CT_HOSTNAME}" ]]; then
    msg_error "Container ${CTID} existiert bereits, gehoert aber zu Hostname '${existing_hostname}' (erwartet: '${CT_HOSTNAME}'). Zu Ihrer Sicherheit keine Installation in eine fremde CT."
    msg_error "Bitte CTID korrigieren oder CT_HOSTNAME an den bestehenden Container anpassen."
    exit 1
  fi
  msg_info "Container ${CTID} existiert bereits - ueberspringe 'pct create', fahre mit Update fort"
  if [[ "$(pct status "${CTID}")" != "status: running" ]]; then
    pct start "${CTID}"
  fi
  msg_info "Warte, bis Container ${CTID} per 'pct exec' erreichbar ist"
  ATTEMPTS=0
  until pct exec "${CTID}" -- true >/dev/null 2>&1 || [[ $ATTEMPTS -ge 30 ]]; do
    sleep 2
    ATTEMPTS=$((ATTEMPTS + 1))
  done
  if ! pct exec "${CTID}" -- true >/dev/null 2>&1; then
    msg_error "Container ${CTID} ist nach 60s nicht per 'pct exec' erreichbar. Bitte 'pct status ${CTID}' und 'pct enter ${CTID}' manuell pruefen."
    exit 1
  fi
else
  msg_info "Erstelle LXC-Container ${CTID} (${CT_HOSTNAME}), ${CT_CORES} vCPU / ${CT_MEMORY}MB RAM / ${CT_DISK_GB}GB Disk"
  pct create "${CTID}" "${CT_TEMPLATE_STORAGE}:vztmpl/${TEMPLATE_FILE}" \
    --hostname "${CT_HOSTNAME}" \
    --cores "${CT_CORES}" \
    --memory "${CT_MEMORY}" \
    --swap "${CT_SWAP}" \
    --rootfs "${CT_STORAGE}:${CT_DISK_GB}" \
    --net0 "name=eth0,bridge=${CT_BRIDGE},ip=dhcp" \
    --unprivileged 1 \
    --onboot 1 \
    --timezone "${CONTAINER_TZ}" \
    --start 1
  CT_CREATED=1
  msg_ok "Container ${CTID} erstellt und gestartet"

  msg_info "Warte auf Netzwerk/DNS im Container (github.com, raw.githubusercontent.com, codeload.github.com)"
  ATTEMPTS=0
  until pct exec "${CTID}" -- bash -c 'getent hosts github.com >/dev/null && getent hosts raw.githubusercontent.com >/dev/null && getent hosts codeload.github.com >/dev/null' >/dev/null 2>&1 || [[ $ATTEMPTS -ge 30 ]]; do
    sleep 2
    ATTEMPTS=$((ATTEMPTS + 1))
  done
  if ! pct exec "${CTID}" -- bash -c 'getent hosts github.com >/dev/null && getent hosts raw.githubusercontent.com >/dev/null && getent hosts codeload.github.com >/dev/null' >/dev/null 2>&1; then
    msg_error "Container hat nach 60s keine funktionierende DNS-Aufloesung fuer GitHub. Netzwerk-Setup pruefen (Bridge '${CT_BRIDGE}', DHCP?)."
    exit 1
  fi
  msg_ok "Netzwerk im Container verfuegbar"
fi

# ---------------------------------------------------------------------------
# 4) Installations-Script im Container ausfuehren
# ---------------------------------------------------------------------------
msg_info "Fuehre WohnWohlPlus-Installation im Container aus"
# shellcheck disable=SC2016 # Variablen gehoeren zur Container-bash (bewusst single-quoted, ENV kommt per pct-exec-env)
pct exec "${CTID}" -- env \
  APP_REPO="${APP_REPO}" \
  APP_REF="${APP_REF}" \
  WWP_WEB_PORT="${WEB_PORT}" \
  CONTAINER_TZ="${CONTAINER_TZ}" \
  INSTALL_SCRIPT_URL="${INSTALL_SCRIPT_URL}" \
  INSTALL_SCRIPT_SHA256="${INSTALL_SCRIPT_SHA256}" \
  bash -c '
  set -Eeuo pipefail
  export DEBIAN_FRONTEND=noninteractive
  # Frische Standardtemplates haben KEIN curl vorinstalliert -
  # das brauchen wir aber, um ueberhaupt erst das Install-Script zu laden.
  # Das Install-Script selbst installiert curl erst DANACH (zu spaet fuer
  # diesen Schritt hier), daher hier separat und idempotent nachruesten.
  if ! command -v curl >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -qq -y curl ca-certificates
  fi
  curl -fsSL --proto "=https" --retry 3 "${INSTALL_SCRIPT_URL}" -o /tmp/wohnwohlplus-install.sh
  if [[ -n "${INSTALL_SCRIPT_SHA256}" ]]; then
    printf "%s  %s\n" "${INSTALL_SCRIPT_SHA256}" /tmp/wohnwohlplus-install.sh | sha256sum -c -
  fi
  bash /tmp/wohnwohlplus-install.sh
'
msg_ok "Installations-Script im Container abgeschlossen"

# ---------------------------------------------------------------------------
# 5) Verifikation vom Host aus
# ---------------------------------------------------------------------------
CT_IP="$(pct exec "${CTID}" -- hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true)"
if [[ -z "${CT_IP}" ]]; then
  msg_error "Keine IPv4-Adresse im Container ${CTID} ermittelt (hostname -I). Bitte 'pct exec ${CTID} -- ip -4 addr' pruefen."
  exit 1
fi

msg_info "Pruefe Erreichbarkeit vom Host aus: http://${CT_IP}:${WEB_PORT}/healthz"
if curl -fsS --max-time 5 "http://${CT_IP}:${WEB_PORT}/healthz" >/dev/null 2>&1; then
  msg_ok "Web-UI vom Host aus erreichbar"
else
  msg_error "Web-UI vom Host aus NICHT erreichbar (Firewall/Netzwerk pruefen: http://${CT_IP}:${WEB_PORT}/healthz)."
  msg_error "Der Installations-Check *im* Container war erfolgreich - Problem liegt vermutlich in Netzwerk/Routing zwischen Host und CT."
  exit 1
fi

echo
echo "############################################################"
msg_ok "WohnWohlPlus-Setup abgeschlossen"
echo "  Container-ID : ${CTID}"
echo "  Hostname     : ${CT_HOSTNAME}"
echo "  Web-UI       : http://${CT_IP}:${WEB_PORT}"
echo "  Login        : Das generierte Admin-Passwort steht in der Install-Ausgabe"
echo "                 oben bzw. im Log - BITTE SOFORT unter Einstellungen aendern."
echo "  Update       : CTID=${CTID} bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/main/ct/wohnwohlplus.sh)\""
echo "  Container betreten: pct enter ${CTID}"
echo "  Logs         : pct exec ${CTID} -- journalctl -u wohnwohlplus -f"
echo "  Konfiguration: pct exec ${CTID} -- nano /opt/wohnwohlplus/.env"
echo "############################################################"
