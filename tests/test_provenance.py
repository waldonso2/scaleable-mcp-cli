"""The release verifier of install and update, offline against a real recorded GitHub answer (public data of the
sibling project's release 0.1.0a4, same workflow layout): real Sigstore verification, expected identity swapped."""

import io
import json
import urllib.error
from pathlib import Path

import pytest

from momentum import provenance

FIXTURES = Path(__file__).parent / "fixtures" / "provenance"
SUMS = (FIXTURES / "SHA256SUMS-0.1.0a4").read_bytes()
ANSWER = (FIXTURES / "attestations-0.1.0a4.json").read_bytes()
OWN = provenance.IDENTITY


@pytest.fixture(autouse=True)
def _recorded_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(provenance, "IDENTITY", OWN.replace("scaleable-mcp-cli", "wealthfolio-companion"))


def test_the_release_workflows_attestation_proves_the_checksums():
    provenance.verify({"SHA256SUMS": SUMS}, ANSWER)


def test_changed_or_renamed_files_fail():
    for files in ({"SHA256SUMS": SUMS + b" "}, {"SHA256SUMS.txt": SUMS}, {}):
        with pytest.raises(provenance.ProvenanceError):
            provenance.verify(files, ANSWER)


def test_another_repository_fails(monkeypatch):
    monkeypatch.setattr(provenance, "IDENTITY", OWN)  # this project's release workflow did not sign that one
    with pytest.raises(provenance.ProvenanceError, match="SANs do not match"):
        provenance.verify({"SHA256SUMS": SUMS}, ANSWER)


@pytest.mark.parametrize("answer", [b'{"attestations": []}', b"{}", b"not json", b'{"attestations": [{}]}',
                                    b" " * (provenance.MAX_BYTES + 1)])
def test_no_usable_attestation_fails(answer):
    with pytest.raises(provenance.ProvenanceError):
        provenance.verify({"SHA256SUMS": SUMS}, answer)


@pytest.mark.parametrize(("code", "text"), [(404, "no attestation"), (429, "rate limit"), (500, "answered 500")])
def test_fetch_errors_say_why(monkeypatch, code, text):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO())

    monkeypatch.setattr(provenance.urllib.request, "urlopen", refuse)
    with pytest.raises(provenance.ProvenanceError, match=text):
        provenance.fetch("0" * 64)


def test_command_line(tmp_path, monkeypatch, capsys):
    sums = tmp_path / "SHA256SUMS"
    sums.write_bytes(SUMS)
    monkeypatch.setattr(provenance.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(ANSWER))
    assert provenance.main([str(sums)]) == 0
    monkeypatch.setattr(provenance.urllib.request, "urlopen",
                        lambda request, timeout: io.BytesIO(json.dumps({"attestations": []}).encode()))
    assert provenance.main([str(sums)]) == 1
    assert "NOT verified" in capsys.readouterr().err
    assert provenance.main(["other"]) == 2 and provenance.main([]) == 2
