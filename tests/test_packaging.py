"""Everything the install scripts copy must be in git: an ignored file works on the developer's disk and is missing
from the download (0.1.0 shipped without its default config, and new installations stopped)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


@pytest.mark.skipif(not shutil.which("git") or not (ROOT / ".git").exists(), reason="needs a git checkout")
def test_every_file_the_scripts_use_is_in_git():
    tracked = set(subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout.split())
    scripts = [ROOT / "install/setup.sh", ROOT / "install/proxmox.sh", ROOT / "deploy/update"]
    used = {m for s in scripts for m in re.findall(r"(?:deploy|install|src/momentum)/[\w.-]+\.\w+", s.read_text())}
    used |= {"deploy/momentum", "deploy/update", "requirements.txt", "requirements-verify.txt"}
    used |= {f"deploy/{p.name}" for p in (ROOT / "deploy").iterdir()}
    assert not used - tracked


FAKE_PCT = """#!/bin/sh
case "$1" in
  list) echo "101 running momentum-bot" ;;
  config) echo "hostname: momentum-bot"; cat "$FAKE/notes" 2>/dev/null ;;
  set) printf '%s' "$4" >"$FAKE/set" ;;
  exec) case "$*" in *hostname*) echo "192.168.1.50 " ;; *python3*) echo "https 8443" ;; esac ;;
esac
"""


@pytest.mark.parametrize(("notes", "written"), [
    ("", True), ("description: # Momentum-Bot%0Aalt", True), ("description: meine Notizen", False)])
def test_proxmox_info_box_names_ip_and_port(tmp_path, notes, written):
    for name, script in {"pct": FAKE_PCT, "pveam": "#!/bin/sh\n", "id": "#!/bin/sh\necho 0\n",
                         "pvesh": "#!/bin/sh\necho 101\n",
                         "whiptail": "#!/bin/sh\n"}.items():
        (tmp_path / name).write_text(script)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "notes").write_text(notes)
    subprocess.run(["bash", str(ROOT / "install/proxmox.sh")], text=True, check=True,
                   env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE": str(tmp_path)}, capture_output=True)
    assert (tmp_path / "set").exists() == written
    if written:
        text = (tmp_path / "set").read_text()
        assert "https://192.168.1.50:8443" in text and "Port: 8443" in text


# Answers every dialog: the advanced menu entry, a password, everything else with the offered default.
FAKE_WHIPTAIL = """#!/bin/bash
args=("$@")
for i in "${!args[@]}"; do
  case "${args[$i]}" in
    --menu) case "$*" in *"den Container"*) echo -n local-lvm >&2 ;; *) echo -n "$MODE" >&2 ;; esac ;;
    --inputbox) echo -n "${args[$((i + 4))]:-}" >&2 ;;
    --passwordbox) echo -n geheim-genug >&2 ;;
  esac
done
"""

FAKE_HOST = """#!/bin/sh
case "$1" in
  list) ;;
  status) exit 1 ;;
  create) echo "$@" >"$FAKE/create" ;;
  config) echo "hostname: momentum-bot" ;;
  set) printf '%s' "$4" >"$FAKE/set" ;;
  start) [ "$MODE" != start-fails ] ;;
  destroy) echo "$2" >"$FAKE/destroyed" ;;
  exec) case "$*" in
      *"hostname -I"*) echo "192.168.1.50 " ;;
      *python3*) echo "https 8443" ;;
      *set-password*) cat >"$FAKE/password" ;;
      *openssl*) echo "SHA256 Fingerprint=AA:BB" ;;
    esac ;;
esac
"""


@pytest.mark.parametrize("mode", ["standard", "erweitert", "start-fails"])
def test_proxmox_install_dialogs_build_the_container(tmp_path, mode):
    scripts = {"pct": FAKE_HOST, "whiptail": FAKE_WHIPTAIL, "id": "#!/bin/sh\necho 0\n",
               "pvesh": "#!/bin/sh\necho 105\n",
               "pveam": "#!/bin/sh\necho 'system debian-13-standard_13.1-1_amd64.tar.zst'\n"
                        "echo 'system debian-13-standard_13.6-1_arm64.tar.zst'\n",
               "dpkg": "#!/bin/sh\necho amd64\n",
               "pvesm": "#!/bin/sh\necho 'Name Type'\necho 'local-lvm lvmthin'\n"}
    for name, script in scripts.items():
        (tmp_path / name).write_text(script)
        (tmp_path / name).chmod(0o755)
    done = subprocess.run(["bash", str(ROOT / "install/proxmox.sh")], text=True, check=False, capture_output=True,
                          env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE": str(tmp_path), "MODE": mode})
    created = (tmp_path / "create").read_text()
    if mode == "start-fails":
        assert done.returncode != 0 and (tmp_path / "destroyed").read_text() == "105\n"
        return
    assert done.returncode == 0, done.stderr
    assert "create 105" in created and "--rootfs local-lvm:4" in created and "ip=dhcp" in created
    assert (tmp_path / "password").read_text() == "geheim-genug\n"
    assert "13.1-1_amd64" in created and "destroy" not in done.stdout + done.stderr
    assert "geheim-genug" not in done.stdout + done.stderr
    assert "https://192.168.1.50:8443" in done.stdout


def test_commands_work_without_usr_local_bin_in_path():
    """`pct exec` has a PATH without it; 0.2.4 installed everything and then did not find `momentum`."""
    assert 'export PATH="$PATH:/usr/local/bin"' in (ROOT / "install/setup.sh").read_text()
    host = (ROOT / "install/proxmox.sh").read_text()
    assert "/usr/local/bin/momentum set-password" in host and '"$REF" /usr/local/bin/update' in host


def test_console_logs_in_without_asking():
    script = (ROOT / "install/setup.sh").read_text()
    assert "--autologin root" in script and "  console_autologin\n" in script


def test_the_nightly_update_skips_what_it_must_not_install(tmp_path):
    script = f"""source {ROOT}/deploy/update
BASE={tmp_path}
systemctl() {{ return $busy; }}
busy=1; skip_auto 1.0.0 1.0.0 || exit 1
skip_auto 1.0.1 1.0.0 || exit 5
skip_auto 1.0.0 1.0.1 && exit 2
echo 1.0.1 >"$BASE/auto-failed"; skip_auto 1.0.0 1.0.1 || exit 3
busy=0; skip_auto 1.0.0 1.0.2 || exit 4
exit 0"""
    assert subprocess.run(["bash", "-c", script], check=False).returncode == 0
    unit = (ROOT / "deploy/momentum-update.service").read_text()
    assert "ConditionPathExists=/var/lib/momentum/auto_update" in unit and "MOMENTUM_AUTO=1" in unit
