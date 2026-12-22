"""Everything the install scripts copy must be in git: an ignored file works on the developer's disk and is missing
from the download (0.1.0 shipped without its default config, and new installations stopped)."""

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
