#!/usr/bin/env bash
# Installs or updates the Momentum-Bot inside a Debian 13 container (as root).
#   without MOMENTUM_SRC: fetches the latest signed release (deploy/update) and runs that release's setup.sh
#   with MOMENTUM_SRC:    installs that (verified) tree; on a failed health check the previous version comes back
# Safe to run again: settings and data stay (they are backed up first).
set -euo pipefail

# `pct exec` leaves /usr/local/bin (our commands and sc) out of PATH and hands in the host's locale.
export PATH="$PATH:/usr/local/bin" LC_ALL=C.UTF-8

REPO="${MOMENTUM_REPO:-waldonso2/scaleable-mcp-cli}"
SRC="${MOMENTUM_SRC:-}"
BASE=/opt/momentum
ETC=/etc/momentum
DATA=/var/lib/momentum
UNITS=/etc/systemd/system
# Scalable Capital's minisign release key (README of ScalableCapital/scalable-cli).
SC_KEY=RWRKuuSASIzbSYpuU5gdXeTkXirJBl5+XVXLP6E60hBUUKZ5HPIGjV8b
SC_REPO=https://github.com/ScalableCapital/scalable-cli

die() { echo "Fehler: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "Bitte als root ausführen."

if [ -z "$SRC" ] && [ -z "${MOMENTUM_SC_ONLY:-}" ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null
  script=$(curl -fsSL --proto '=https' "https://raw.githubusercontent.com/$REPO/main/deploy/update")
  exec bash -c "$script"
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates tar minisign openssl >/dev/null
# The post-quantum key exchange (X25519MLKEM768) needs OpenSSL 3.5: Debian 13 or newer.
python3 -c 'import ssl, sys; sys.exit(ssl.OPENSSL_VERSION_INFO < (3, 5))' ||
  die "OpenSSL 3.5 oder neuer ist nötig (Debian 13). Dieses System ist zu alt."

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

install_sc() {
  local arch tag asset sums trusted file
  case "$(uname -m)" in
    x86_64) arch=x86_64 ;;
    aarch64 | arm64) arch=aarch64 ;;
    *) echo "Die Scalable CLI gibt es nicht für $(uname -m)." >&2; return 1 ;;
  esac
  tag="${SC_VERSION:-}" # empty: the newest release; e.g. v1.4.0 to stay on one
  [ -n "$tag" ] || tag=$(curl -fsS -o /dev/null -w '%{redirect_url}' "$SC_REPO/releases/latest" |
    sed -n 's|.*/releases/tag/\(v[0-9A-Za-z._-]*\)$|\1|p')
  [ -n "$tag" ] || { echo "Neueste sc-Version nicht gefunden." >&2; return 1; }
  if [ "v$(sc --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)" = "$tag" ]; then
    echo "sc $tag ist aktuell."
    return 0
  fi
  asset="sc-$tag-linux-$arch-gnu.tar.gz"
  sums="sc-$tag-SHA256SUMS"
  for file in "$sums" "$sums.minisig" "$asset"; do
    curl -fsSL -o "$tmp/$file" "$SC_REPO/releases/download/$tag/$file"
  done
  # The signature must be Scalable's and name this release, the archive must match the signed checksum.
  trusted=$(minisign -V -P "$SC_KEY" -m "$tmp/$sums" -x "$tmp/$sums.minisig" -Q) && [[ "$trusted" == *"$sums"* ]] ||
    { echo "Signatur der sc-Prüfsummen ungültig." >&2; return 1; }
  grep -E "^[0-9a-f]{64}  $asset\$" "$tmp/$sums" >"$tmp/check" ||
    { echo "$asset fehlt in den Prüfsummen." >&2; return 1; }
  (cd "$tmp" && sha256sum -c --quiet check)
  tar -xzf "$tmp/$asset" -C "$tmp" "sc-$tag-linux-$arch-gnu/sc"
  install -m 0755 "$tmp/sc-$tag-linux-$arch-gnu/sc" /usr/local/bin/sc
  echo "sc $tag installiert (Signatur und Prüfsumme geprüft)."
}

if [ -n "${MOMENTUM_SC_ONLY:-}" ]; then
  install_sc
  exit 0
fi

# The app is built into a new directory; the running version stays untouched until it is complete.
build() {
  release="$BASE/releases/$(date +%Y%m%d%H%M%S)-$$"
  mkdir -p "$release/src"
  cp -a "$SRC"/. "$release/src/"
  python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' \
    "$release/src/pyproject.toml" >"$release/VERSION"
  local env
  for env in venv:requirements.txt verify:requirements-verify.txt; do
    python3 -m venv "$release/${env%:*}"
    "$release/${env%:*}/bin/pip" install -q --require-hashes --only-binary :all: -r "$release/src/${env#*:}"
  done
  "$release/venv/bin/pip" install -q --no-deps --no-build-isolation "$release/src"
  chmod -R go+rX "$release"
}

# The service key: encrypted for this container by systemd-creds where possible, else a file only root reads.
# The services get it from systemd; it is never in the data directory.
service_key() {
  install -d -m 0700 "$ETC/tls"
  if [ ! -f "$ETC/key.cred" ] && [ ! -f "$ETC/key" ]; then
    (umask 077 && python3 -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())' >"$tmp/key")
    if command -v systemd-creds >/dev/null &&
      systemd-creds encrypt --with-key=host --name=momentum-key "$tmp/key" "$ETC/key.cred" 2>/dev/null &&
      systemd-creds decrypt --name=momentum-key "$ETC/key.cred" - 2>/dev/null | cmp -s - "$tmp/key"; then
      echo "Schlüssel mit systemd-creds verschlüsselt."
    else
      rm -f "$ETC/key.cred"
      install -m 0600 "$tmp/key" "$ETC/key"
      echo "Schlüssel als nur für root lesbare Datei gespeichert."
    fi
    shred -u "$tmp/key"
  fi
  local line="LoadCredential=momentum-key:$ETC/key" unit
  [ -f "$ETC/key.cred" ] && line="LoadCredentialEncrypted=momentum-key:$ETC/key.cred"
  for unit in momentum-web momentum-plan; do
    install -d -m 0755 "$UNITS/$unit.service.d"
    printf '[Service]\n%s\n' "$line" >"$UNITS/$unit.service.d/10-key.conf"
  done
}

settings() {
  if [ ! -f "$ETC/config.json" ]; then
    NOTIFY_URL="${NOTIFY_URL:-}" PUBLIC_URL="${PUBLIC_URL:-}" python3 - "$BASE/current/src/deploy/config.default.json" "$ETC/config.json" <<'PY'
import json, os, sys
config = json.load(open(sys.argv[1]))
config["notify_url"] = os.environ["NOTIFY_URL"]
config["public_url"] = os.environ["PUBLIC_URL"]
json.dump(config, open(sys.argv[2], "w"), indent=2)
PY
  else
    # From 0.1.0 (plain HTTP on 8000): HTTPS on 8443, port 8000 redirects. Behind a proxy (secure_cookie) HTTP stays.
    python3 - "$ETC/config.json" <<'PY'
import json, sys
config = json.load(open(sys.argv[1]))
if "tls" not in config:
    if config.get("secure_cookie"):
        config["tls"] = False
    else:
        config |= {"tls": True, "port": 8443, "redirect_port": 8000}
        url = str(config.get("public_url") or "")
        if url.startswith("http://") and url.endswith(":8000"):
            config["public_url"] = "https://" + url[len("http://"):-len(":8000")] + ":8443"
    json.dump(config, open(sys.argv[1], "w"), indent=2)
PY
  fi
  chown root:momentum "$ETC/config.json"
  chmod 0640 "$ETC/config.json"
}

configure() {
  service_key
  settings
  install -m 0755 "$BASE/current/src/deploy/momentum" /usr/local/bin/momentum
  install -m 0755 "$BASE/current/src/deploy/update" /usr/local/bin/update
  ln -sfn /usr/local/bin/momentum /usr/bin/momentum # for `pct exec <ID> -- momentum ...` and `-- update`
  ln -sfn /usr/local/bin/update /usr/bin/update
  console_banner
  momentum renew-cert
  # Encrypts what 0.1.0 stored readable and moves the password hash out of config.json.
  momentum migrate
  python3 - "$ETC/config.json" <<'PY'
import json, sys
config = json.load(open(sys.argv[1]))
if config.pop("password_hash", None) is not None:
    json.dump(config, open(sys.argv[1], "w"), indent=2)
PY
  install -m 0644 "$BASE"/current/src/deploy/momentum-*.service "$BASE"/current/src/deploy/momentum-*.timer "$UNITS/"
}

address_parts() {
  python3 -c 'import json, sys
c = json.load(open(sys.argv[1]))
print("https" if c.get("tls", True) else "http", c.get("port", 8443))' "$ETC/config.json"
}

# Shown above the console's login prompt; agetty fills in \4 (the current IPv4 address) each time.
console_banner() {
  local scheme port
  read -r scheme port < <(address_parts)
  install -d -m 0755 /etc/issue.d
  printf 'Momentum-Bot:  %s://\\4:%s\n\n' "$scheme" "$port" >/etc/issue.d/momentum.issue
  console_autologin
}

# The Proxmox console opens as root without asking, as with the community scripts: whoever may open it there can
# `pct enter` anyway. The unit only exists in a container; the web app keeps its own password.
console_autologin() {
  local dir="$UNITS/container-getty@1.service.d" file
  file="$dir/autologin.conf"
  [ -f "$file" ] && return 0
  install -d -m 0755 "$dir"
  # shellcheck disable=SC2016 # $TERM is for systemd to fill in
  printf '[Service]\nExecStart=\nExecStart=-/sbin/agetty --autologin root --noclear --keep-baud tty%%I 115200,38400,9600 $TERM\n' >"$file"
  systemctl daemon-reload 2>/dev/null || return 0
  # Restarting the console would kill what runs in it (an `update` typed there): only while nobody is logged in.
  pidof login >/dev/null || systemctl try-restart container-getty@1.service 2>/dev/null || true
}

healthy() {
  local port scheme waited=0
  read -r scheme port < <(address_parts)
  until systemctl is-active --quiet momentum-web &&
    [[ "$(curl -fsSk --noproxy "*" --max-time 5 "$scheme://127.0.0.1:$port/healthz" 2>/dev/null)" == *'"ok":true'* ]]; do
    ((waited >= 90)) && return 1
    sleep 2
    waited=$((waited + 2))
  done
}

start() {
  [ -d /run/systemd/system ] || return 0
  systemctl daemon-reload
  systemctl enable -q momentum-web.service momentum-plan.timer momentum-cert.timer momentum-update.timer
  systemctl restart momentum-web.service
  systemctl start momentum-plan.timer momentum-cert.timer momentum-update.timer
  healthy
}

rollback() {
  local previous="$1" backup="$2"
  echo "Die neue Version läuft nicht - zurück zur vorherigen." >&2
  systemctl stop momentum-web.service momentum-plan.timer 2>/dev/null || true
  ln -sfn "$previous" "$BASE/current"
  rm -rf "$DATA" "$UNITS"/momentum-web.service.d "$UNITS"/momentum-plan.service.d
  tar -xzpf "$backup" -C /
  [ -f "$previous/VERSION" ] && service_key # 0.1.0 had no key
  install -m 0644 "$previous"/src/deploy/momentum-*.service "$previous"/src/deploy/momentum-*.timer "$UNITS/"
  install -m 0755 "$previous/src/deploy/momentum" /usr/local/bin/momentum
  install -m 0755 "$previous/src/deploy/update" /usr/local/bin/update
  systemctl daemon-reload
  systemctl restart momentum-web.service momentum-plan.timer
}

id momentum >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin momentum
install -d -m 0755 "$BASE" "$BASE/releases"
install -d -m 0750 -o root -g momentum "$ETC"
install -d -m 0700 -o momentum -g momentum "$DATA"

install_sc
build
previous=$(readlink -f "$BASE/current" 2>/dev/null || true)
backup=""
if [ -n "$previous" ] && [ -d "$previous" ]; then
  [ -d /run/systemd/system ] && systemctl stop momentum-plan.timer momentum-web.service 2>/dev/null || true
  backup="$BASE/backup-before-update.tar.gz"
  # Data and settings, not the key: it stays where it is.
  (umask 077 && tar -czf "$backup" -C / "${DATA#/}" "${ETC#/}/config.json")
fi
ln -sfn "$release" "$BASE/current"
# Not in an `if`: there bash would ignore `set -e` inside configure.
set +e
(
  set -e
  configure
  start
)
status=$?
set -e
if [ "$status" != 0 ]; then
  if [ -n "$backup" ]; then
    rollback "$previous" "$backup"
  fi
  die "Installation fehlgeschlagen (journalctl -u momentum-web)."
fi
# keep the running and the previous one
find "$BASE/releases" -mindepth 1 -maxdepth 1 -type d | sort | head -n -2 | xargs -r rm -rf
echo "Fertig: Momentum-Bot $(cat "$release/VERSION")."
