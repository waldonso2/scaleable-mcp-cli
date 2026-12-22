"""deploy/update's `fetch_release`: a release is only unpacked when the verifier agrees and every file matches."""

import hashlib
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "deploy" / "update"
pytestmark = pytest.mark.skipif(not shutil.which("sha256sum"), reason="GNU coreutils")


def release(root: Path, files: dict[str, str], listed: dict[str, str] | None = None) -> Path:
    served = root / "served"
    served.mkdir(parents=True)
    tree = root / "momentum-1.0.0"
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    with tarfile.open(served / "momentum-1.0.0.tar.gz", "w:gz") as tar:
        tar.add(tree, arcname="momentum-1.0.0")
    sums = "".join(f"{hashlib.sha256(text.encode()).hexdigest()}  ./{name}\n"
                   for name, text in sorted((listed or files).items()))
    (served / "SHA256SUMS").write_text(sums)
    return served


def fetch(root: Path, served: Path, verifier_status: int = 0,
          version: str = "1.0.0") -> subprocess.CompletedProcess[str]:
    """Runs the shell function with `curl` serving local files and a stand-in verifier."""
    verifier = root / "verify.py"
    verifier.write_text(f"raise SystemExit({verifier_status})\n")
    code = f'''
source "{SCRIPT}"
curl() {{ local out="" url=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2" && shift; url="$1"; shift; done
  cp "{served}/${{url##*/}}" "$out"; }}
fetch_release "{version}" "{root}/work" python3 "{verifier}"
'''
    return subprocess.run(["bash", "-c", code], capture_output=True, text=True, timeout=30)


def test_a_verified_release_is_unpacked(tmp_path):
    served = release(tmp_path, {"install/setup.sh": "echo ok\n", "README.md": "x\n"})
    done = fetch(tmp_path, served)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "work/app/install/setup.sh").read_text() == "echo ok\n"


def test_nothing_is_unpacked_without_provenance(tmp_path):
    served = release(tmp_path, {"a": "1"})
    assert fetch(tmp_path, served, verifier_status=1).returncode != 0
    assert not list((tmp_path / "work/app").iterdir())


@pytest.mark.parametrize("listed", [{"a": "other"}, {}], ids=["changed file", "file not listed"])
def test_files_must_match_the_signed_list(tmp_path, listed):
    served = release(tmp_path, {"a": "1", "b": "2"}, listed={"b": "2", **listed})
    assert fetch(tmp_path, served).returncode != 0


def test_only_versions_reach_a_url(tmp_path):
    for version in ("1.0.0; rm -rf /", "../x", "latest", ""):
        done = subprocess.run(["bash", "-c", f'source "{SCRIPT}"; valid_version "$1"', "x", version], timeout=30)
        assert done.returncode != 0, version
