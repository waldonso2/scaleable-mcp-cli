#!/usr/bin/env bash
# One-click on the Proxmox VE host: an unprivileged Debian 13 LXC with the Momentum-Bot.
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/waldonso2/scaleable-mcp-cli/main/install/proxmox.sh)"
set -euo pipefail

export LC_ALL=C.UTF-8 # the container has no other locale, and pct hands ours in

REPO="${MOMENTUM_REPO:-waldonso2/scaleable-mcp-cli}"
REF="${MOMENTUM_REF:-main}"
RAW="https://raw.githubusercontent.com/$REPO/$REF"

die() { echo "Fehler: $*" >&2; exit 1; }
# Dialogs as in the community scripts; whiptail draws on the terminal and hands the answer back on stdout.
dialog() { whiptail --backtitle "Momentum-Bot · Proxmox VE" --title "$1" "${@:2}" 3>&1 1>&2 2>&3; }
input() { dialog "$1" --inputbox "$2" 10 68 "$3" || die "Abgebrochen."; }
secret() { dialog "$1" --passwordbox "$2" 10 68 || die "Abgebrochen."; }
# step "Text" command...: one line with a tick; the command's output is only shown when it fails.
step() {
  printf '  ⏳ %s ...' "$1"
  if "${@:2}" >>"$LOG" 2>&1; then
    printf '\r  ✔️  %s\033[K\n' "$1"
  else
    printf '\r  ✖️  %s\033[K\n' "$1"
    tail -n 30 "$LOG" >&2
    die "Abgebrochen bei: $1"
  fi
}

# IP and port in the container's info box (Proxmox "Notes"). Notes of your own are never overwritten.
note() {
  local config address scheme port
  config=$(pct config "$CTID")
  if grep -q '^description:' <<<"$config" && ! grep -q '^description:.*Momentum-Bot' <<<"$config"; then
    return 0
  fi
  address=$(pct exec "$CTID" -- hostname -I | awk '{print $1}')
  read -r scheme port < <(pct exec "$CTID" -- python3 -c 'import json
c = json.load(open("/etc/momentum/config.json"))
print("https" if c.get("tls", True) else "http", c.get("port", 8443))')
  pct set "$CTID" --description "$(printf '# Momentum-Bot\n\n**Web-App:** [%s://%s:%s](%s://%s:%s)\n\nIP: %s · Port: %s\n\nBei neuer IP (DHCP) den Installationsbefehl erneut ausführen; die Konsole zeigt immer die aktuelle.' \
    "$scheme" "$address" "$port" "$scheme" "$address" "$port" "$address" "$port")"
}

{ command -v pct && command -v pveam && command -v whiptail; } >/dev/null || die "Dieses Skript läuft auf dem Proxmox-Host."
[ "$(id -u)" = 0 ] || die "Bitte als root ausführen."
LOG=$(mktemp)
created=""
# A container this run created and could not finish is offered for removal: it would block the next attempt.
cleanup() {
  local status=$?
  rm -f "$LOG"
  if [ "$status" != 0 ] && [ -n "$created" ] &&
    dialog "Installation gescheitert" --yesno "Den halb eingerichteten Container $created löschen?" 9 68; then
    pct stop "$created" >/dev/null 2>&1 || true
    pct destroy "$created" >/dev/null && echo "Container $created gelöscht." >&2
  fi
}
trap cleanup EXIT

# An existing bot is offered for an update first; a foreign container is never touched.
CTID=$(pct list 2>/dev/null | awk '$NF == "momentum-bot" {print $1; exit}')
if [ -n "$CTID" ] && dialog "Momentum-Bot" --yesno "Container $CTID ist schon da.\n\nAktualisieren? (Nein = einen weiteren anlegen)" 11 68; then
  grep -q '^hostname: momentum-bot$' <<<"$(pct config "$CTID")" || die "Container $CTID gehört nicht zum Momentum-Bot."
  pct start "$CTID" 2>/dev/null || true
  pct exec "$CTID" -- env MOMENTUM_REPO="$REPO" MOMENTUM_REF="$REF" /usr/local/bin/update
  note
  exit 0
fi

mode=$(dialog "Einstellungen" --menu "Wie soll installiert werden?" 12 68 2 \
  standard "Standard: DHCP, 1 Kern, 512 MB, 4 GB" \
  erweitert "Erweitert: alles selbst wählen") || die "Abgebrochen."
CTID=$(pvesh get /cluster/nextid)
STORAGE=$(pvesm status -content rootdir | awk 'NR==2 {print $1}')
BRIDGE=vmbr0 NET=dhcp CORES=1 MEMORY=512 DISK=4 gateway=""
if [ "$mode" = erweitert ]; then
  CTID=$(input "Container-ID" "Nummer des neuen Containers" "$CTID")
  mapfile -t stores < <(pvesm status -content rootdir | awk 'NR>1 {print $1; print $2}')
  STORAGE=$(dialog "Speicher" --menu "Speicher für den Container" 16 68 6 "${stores[@]}") || die "Abgebrochen."
  DISK=$(input "Festplatte" "Größe in GB" "$DISK")
  CORES=$(input "CPU" "Anzahl Kerne" "$CORES")
  MEMORY=$(input "Arbeitsspeicher" "Größe in MB" "$MEMORY")
  BRIDGE=$(input "Netzwerk" "Bridge" "$BRIDGE")
  NET=$(input "IP-Adresse" "dhcp oder IP/Maske, z. B. 192.168.1.50/24" "$NET")
  [ "$NET" = dhcp ] || gateway=$(input "Gateway" "Gateway-Adresse (bei fester IP nötig)" "")
fi
for number in "$CTID" "$DISK" "$CORES" "$MEMORY"; do
  [[ "$number" =~ ^[0-9]+$ ]] || die "Container-ID, Festplatte, Kerne und Speicher müssen Zahlen sein."
done
netconf="name=eth0,bridge=$BRIDGE,ip=$NET"
if [ "$NET" != dhcp ]; then
  [ -n "$gateway" ] || die "Bei fester IP ist ein Gateway nötig."
  netconf="$netconf,gw=$gateway"
fi
! pct status "$CTID" >/dev/null 2>&1 || die "Die Container-ID $CTID ist schon vergeben."

hint="Mindestens 8 Zeichen"
while :; do
  PASSWORD=$(secret "App-Passwort" "$hint")
  again=$(secret "App-Passwort" "Passwort wiederholen")
  [ "${#PASSWORD}" -ge 8 ] && [ "$PASSWORD" = "$again" ] && break
  hint="Zu kurz oder nicht gleich. Mindestens 8 Zeichen"
done
NOTIFY_URL=$(input "Benachrichtigung" "ntfy-Topic oder Home-Assistant-Webhook (leer = keine)" "")

dialog "Zusammenfassung" --yesno "Container $CTID (momentum-bot, Debian 13, unprivilegiert)
Speicher: $STORAGE, $DISK GB
CPU/RAM:  $CORES Kern(e), $MEMORY MB
Netzwerk: $BRIDGE, $NET

Jetzt erstellen?" 14 68 || die "Abgebrochen."

step "Vorlagenliste laden" pveam update
# The list holds every architecture: only the host's own can start.
arch=$(dpkg --print-architecture)
template=$(pveam available --section system | awk '{print $2}' | grep "^debian-13-standard.*_${arch}\\.tar" |
  sort -V | tail -n1 || true)
[ -n "$template" ] || die "Keine Debian-13-Vorlage für $arch gefunden."
template_storage=$(pvesm status -content vztmpl | awk 'NR==2 {print $1}')
grep -qF "$template" <<<"$(pveam list "$template_storage")" ||
  step "Debian-13-Vorlage herunterladen" pveam download "$template_storage" "$template"

step "Container $CTID anlegen" pct create "$CTID" "$template_storage:vztmpl/$template" \
  --hostname momentum-bot --unprivileged 1 --features nesting=1 \
  --cores "$CORES" --memory "$MEMORY" --swap 256 --rootfs "$STORAGE:$DISK" \
  --net0 "$netconf" --onboot 1 --timezone Europe/Berlin
created="$CTID"
step "Container starten" pct start "$CTID"

network() {
  for _ in $(seq 60); do
    pct exec "$CTID" -- getent hosts github.com && return 0
    sleep 2
  done
  return 1
}
step "Auf das Netzwerk warten" network
address=$(pct exec "$CTID" -- hostname -I | awk '{print $1}')
[ -n "$address" ] || die "Der Container hat keine IP-Adresse."

step "Grundpakete installieren" pct exec "$CTID" -- bash -c "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates >/dev/null"
step "Momentum-Bot installieren (einige Minuten)" pct exec "$CTID" -- env MOMENTUM_REPO="$REPO" MOMENTUM_REF="$REF" NOTIFY_URL="$NOTIFY_URL" PUBLIC_URL="https://$address:8443" \
  bash -c "s=\$(curl -fsSL '$RAW/install/setup.sh') && bash -c \"\$s\""
# The password goes through stdin: it never appears in a process list or a file.
printf '%s\n' "$PASSWORD" | pct exec "$CTID" -- bash -c '
  set -e
  /usr/local/bin/momentum set-password'
note
created=""
fingerprint=$(pct exec "$CTID" -- openssl x509 -in /etc/momentum/tls/ca.pem -noout -fingerprint -sha256 | cut -d= -f2)

cat <<DONE

Momentum-Bot läuft:  https://$address:8443

Der Browser warnt beim ersten Mal (eigene Zertifizierungsstelle dieses Containers). Das CA-Zertifikat unter
"Sicherheit" herunterladen und importieren; sein Fingerabdruck (SHA-256):
  $fingerprint

Nächste Schritte:
  1. Im Scalable-Web: Profil > Sicherheit > Agentic Investing > Scalable CLI aktivieren
     und die Zugriffsstufe wählen ("Voll" ist für Orders nötig).
  2. Die Seite öffnen, mit dem App-Passwort anmelden, unter "Anmelden" bei Scalable anmelden.
  3. Unter "Plan" den Plan berechnen - beim ersten Mal jede Order nur ansehen und verwerfen.
Update später: pct exec $CTID -- update
DONE
