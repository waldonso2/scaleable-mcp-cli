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
  status) exit 0 ;;
  config) echo "hostname: momentum-bot"; cat "$FAKE/notes" 2>/dev/null ;;
  set) printf '%s' "$4" >"$FAKE/set" ;;
  exec) case "$*" in *hostname*) echo "192.168.1.50 " ;; *python3*) echo "https 8443" ;; esac ;;
esac
"""


@pytest.mark.parametrize(("notes", "written"), [
    ("", True), ("description: # Momentum-Bot%0Aalt", True), ("description: meine Notizen", False)])
def test_proxmox_info_box_names_ip_and_port(tmp_path, notes, written):
    for name, script in {"pct": FAKE_PCT, "pveam": "#!/bin/sh\n", "id": "#!/bin/sh\necho 0\n",
                         "pvesh": "#!/bin/sh\necho 101\n"}.items():
        (tmp_path / name).write_text(script)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "notes").write_text(notes)
    subprocess.run(["bash", str(ROOT / "install/proxmox.sh")], input="101\n", text=True, check=True,
                   env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "FAKE": str(tmp_path)}, capture_output=True)
    assert (tmp_path / "set").exists() == written
    if written:
        text = (tmp_path / "set").read_text()
        assert "https://192.168.1.50:8443" in text and "Port: 8443" in text
