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
set -euo pipefail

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
CT_TEMPLATE_NAME="${CT_TEMPLATE_NAME:-debian-12-standard}"
CONTAINER_TZ="${CONTAINER_TZ:-Europe/Berlin}"

APP_REPO="${APP_REPO:-https://github.com/HatchetMan111/WohnWohlPlus.git}"
APP_REF="${APP_REF:-main}"
WEB_PORT="${WWP_WEB_PORT:-8099}"
INSTALL_SCRIPT_URL="${INSTALL_SCRIPT_URL:-https://raw.githubusercontent.com/HatchetMan111/WohnWohlPlus/${APP_REF}/install/wohnwohlplus-install.sh}"

LOG_FILE="/tmp/wohnwohlplus-host-install.log"
exec > >(tee -a "$LOG_FILE") 2>&1

# ---------------------------------------------------------------------------
# Fehlerbehandlung (komplette Kette statt nur letzter Zeile)
# ---------------------------------------------------------------------------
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
  msg_error "Bitte als root auf dem Proxmox-Host ausfuehren."
  exit 1
fi

if ! command -v pct >/dev/null 2>&1; then
  msg_error "'pct' wurde nicht gefunden - dieses Script muss auf einem Proxmox-VE-Host laufen."
  exit 1
fi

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
TEMPLATE_VOLID="$(pveam list "${CT_TEMPLATE_STORAGE}" 2>/dev/null | awk -v n="${CT_TEMPLATE_NAME}" '$1 ~ n {print $1; exit}')"
if [[ -z "${TEMPLATE_VOLID}" ]]; then
  msg_info "Debian-12-Template nicht gefunden, aktualisiere Template-Liste und lade es herunter"
  pveam update >/dev/null
  TEMPLATE_TO_DOWNLOAD="$(pveam available --section system | awk -v n="${CT_TEMPLATE_NAME}" '$0 ~ n {print $2; exit}')"
  if [[ -z "${TEMPLATE_TO_DOWNLOAD}" ]]; then
    msg_error "Kein Template gefunden, das auf '${CT_TEMPLATE_NAME}' passt. 'pveam available' pruefen."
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
if pct status "${CTID}" >/dev/null 2>&1; then
  msg_info "Container ${CTID} existiert bereits - ueberspringe 'pct create', fahre mit Update fort"
  if [[ "$(pct status "${CTID}")" != "status: running" ]]; then
    pct start "${CTID}"
    sleep 3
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
    --features "nesting=1" \
    --onboot 1 \
    --timezone "${CONTAINER_TZ}" \
    --start 1
  msg_ok "Container ${CTID} erstellt und gestartet"

  msg_info "Warte auf Netzwerk im Container"
  ATTEMPTS=0
  until pct exec "${CTID}" -- getent hosts github.com >/dev/null 2>&1 || [[ $ATTEMPTS -ge 30 ]]; do
    sleep 2
    ATTEMPTS=$((ATTEMPTS + 1))
  done
  if ! pct exec "${CTID}" -- getent hosts github.com >/dev/null 2>&1; then
    msg_error "Container hat nach 60s keine funktionierende DNS-/Internetverbindung. Netzwerk-Setup pruefen (Bridge '${CT_BRIDGE}', DHCP?)."
    exit 1
  fi
  msg_ok "Netzwerk im Container verfuegbar"
fi

# ---------------------------------------------------------------------------
# 4) Installations-Script im Container ausfuehren
# ---------------------------------------------------------------------------
msg_info "Fuehre WohnWohlPlus-Installation im Container aus"
pct exec "${CTID}" -- bash -c "
  set -e
  export DEBIAN_FRONTEND=noninteractive
  # Frische Debian-12-Standardtemplates haben KEIN curl vorinstalliert -
  # das brauchen wir aber, um ueberhaupt erst das Install-Script zu laden.
  # Das Install-Script selbst installiert curl erst DANACH (zu spaet fuer
  # diesen Schritt hier), daher hier separat und idempotent nachruesten.
  if ! command -v curl >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -qq -y curl ca-certificates
  fi
  export APP_REPO='${APP_REPO}'
  export APP_REF='${APP_REF}'
  export WWP_WEB_PORT='${WEB_PORT}'
  export CONTAINER_TZ='${CONTAINER_TZ}'
  curl -fsSL '${INSTALL_SCRIPT_URL}' -o /tmp/wohnwohlplus-install.sh
  bash /tmp/wohnwohlplus-install.sh
"
msg_ok "Installations-Script im Container abgeschlossen"

# ---------------------------------------------------------------------------
# 5) Verifikation vom Host aus
# ---------------------------------------------------------------------------
CT_IP="$(pct exec "${CTID}" -- hostname -I | awk '{print $1}')"

msg_info "Pruefe Erreichbarkeit vom Host aus: http://${CT_IP}:${WEB_PORT}/healthz"
if curl -fsS --max-time 5 "http://${CT_IP}:${WEB_PORT}/healthz" >/dev/null 2>&1; then
  msg_ok "Web-UI vom Host aus erreichbar"
else
  msg_error "Web-UI vom Host aus NICHT erreichbar (Firewall/Netzwerk pruefen). Im Container selbst lief der Check jedoch erfolgreich."
fi

echo
echo "############################################################"
msg_ok "WohnWohlPlus-Setup abgeschlossen"
echo "  Container-ID : ${CTID}"
echo "  Hostname     : ${CT_HOSTNAME}"
echo "  Web-UI       : http://${CT_IP}:${WEB_PORT}"
echo "  Container betreten: pct enter ${CTID}"
echo "  Logs         : pct exec ${CTID} -- journalctl -u wohnwohlplus -f"
echo "  Konfiguration: pct exec ${CTID} -- nano /opt/wohnwohlplus/.env"
echo "############################################################"
