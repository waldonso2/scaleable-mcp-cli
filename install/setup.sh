#!/usr/bin/env bash
# Installs or updates the Momentum-Bot inside a Debian 13 / Ubuntu 24.04 container (as root).
# Safe to run again: config.json and everything in /var/lib/momentum stay.
set -euo pipefail

REPO="${MOMENTUM_REPO:-waldonso2/scaleable-mcp-cli}"
REF="${MOMENTUM_REF:-main}"
SRC="${MOMENTUM_SRC:-}" # a checked-out source tree instead of the download (tests)
BASE=/opt/momentum
ETC=/etc/momentum
DATA=/var/lib/momentum
# Scalable Capital's minisign release key (README of ScalableCapital/scalable-cli).
SC_KEY=RWRKuuSASIzbSYpuU5gdXeTkXirJBl5+XVXLP6E60hBUUKZ5HPIGjV8b
SC_REPO=https://github.com/ScalableCapital/scalable-cli

[ "$(id -u)" = 0 ] || { echo "Bitte als root ausführen." >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates tar minisign >/dev/null

install_sc() {
  local arch tag asset sums trusted
  case "$(uname -m)" in
    x86_64) arch=x86_64 ;;
    aarch64 | arm64) arch=aarch64 ;;
    *) echo "Die Scalable CLI gibt es nicht für $(uname -m)." >&2; return 1 ;;
  esac
  tag="${SC_VERSION:-}" # empty: the newest release; e.g. v1.1.0 to stay on one
  [ -n "$tag" ] || tag=$(curl -fsS -o /dev/null -w '%{redirect_url}' "$SC_REPO/releases/latest" |
    sed -n 's|.*/releases/tag/\(v[0-9A-Za-z._-]*\)$|\1|p')
  [ -n "$tag" ] || { echo "Neueste sc-Version nicht gefunden." >&2; return 1; }
  if [ "v$(sc --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1)" = "$tag" ]; then
    echo "sc $tag ist aktuell."
    return 0
  fi
  asset="sc-$tag-linux-$arch-gnu.tar.gz"
  sums="sc-$tag-SHA256SUMS"
  local file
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

# The app is built into a new directory and switched only when it is complete.
install_app() {
  local release
  release="$BASE/releases/$(date +%Y%m%d%H%M%S)-$$"
  mkdir -p "$release/src"
  if [ -n "$SRC" ]; then
    cp -a "$SRC"/pyproject.toml "$SRC"/requirements.txt "$SRC"/LICENSE "$SRC"/src "$SRC"/install "$SRC"/deploy "$release/src/"
  else
    curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz --strip-components=1 -C "$release/src"
  fi
  python3 -m venv "$release/venv"
  "$release/venv/bin/pip" install -q --require-hashes --only-binary :all: -r "$release/src/requirements.txt"
  "$release/venv/bin/pip" install -q --no-deps --no-build-isolation "$release/src"
  ln -sfn "$release" "$BASE/current"
  # keep the running and the previous one
  find "$BASE/releases" -mindepth 1 -maxdepth 1 -type d | sort | head -n -2 | xargs -r rm -rf
}

id momentum >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin momentum
install -d -m 0755 "$BASE" "$BASE/releases"
install -d -m 0750 -o root -g momentum "$ETC"
install -d -m 0700 -o momentum -g momentum "$DATA"

install_sc
install_app

# Defaults only for a new installation.
if [ ! -f "$ETC/config.json" ]; then
  NOTIFY_URL="${NOTIFY_URL:-}" PUBLIC_URL="${PUBLIC_URL:-}" python3 - "$BASE/current/src/deploy/config.json" "$ETC/config.json" <<'PY'
import json, os, sys
config = json.load(open(sys.argv[1]))
config["notify_url"] = os.environ["NOTIFY_URL"]
config["public_url"] = os.environ["PUBLIC_URL"]
json.dump(config, open(sys.argv[2], "w"), indent=2)
PY
fi
chown root:momentum "$ETC/config.json"
chmod 0640 "$ETC/config.json"

install -m 0644 "$BASE"/current/src/deploy/momentum-*.service "$BASE"/current/src/deploy/momentum-plan.timer /etc/systemd/system/
install -m 0755 "$BASE/current/src/deploy/update" /usr/local/bin/update
install -m 0755 "$BASE/current/src/deploy/momentum" /usr/local/bin/momentum

if [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable -q momentum-web.service momentum-plan.timer
  systemctl restart momentum-web.service
  systemctl start momentum-plan.timer
fi
echo "Fertig."
