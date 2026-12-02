from __future__ import annotations

import os
from pathlib import Path

import pytest

from agentbrain import api, scaffold
from agentbrain.doctor import doctor
from agentbrain.frontmatter import dump
from agentbrain.vault import Vault


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    root = tmp_path / "vault"
    scaffold.init(root)
    return Vault.open(root=root)


def test_verify_deduplicates_case_aliases_and_missing(vault: Vault):
    api.memory_ingest(case_id="CaseA", lesson="verify deduplication check", tags=["ops"], vault=vault)
    verified, missing = vault.verify(["CaseA-lesson-01", "casea-lesson-01", "no-such-lesson"])
    if os.path.normcase("CaseA") == os.path.normcase("casea"):
        assert verified == ["CaseA-lesson-01"]
        verify_logs = [e for e in vault.log_entries() if e["action"] == "verify"]
        assert len(verify_logs) == 1
    else:
        assert "CaseA-lesson-01" in verified
    assert missing == ["no-such-lesson"]


def test_index_sanitizes_pipe_and_newline_in_metadata(vault: Vault):
    p = vault.learnings_dir / "pipe-lesson-01.md"
    p.write_text(
        dump(
            {
                "case_id": "a|b\nc",
                "tags": ["t1|t2"],
                "source_summary": "summary|with|pipes",
                "created_at": "2026-12-01",
                "last_verified_at": "2026-12-01|note",
                "valid_until": "",
                "confidence": 0.8,
                "verified": True,
                "superseded_by": "",
                "use_count": 0,
            },
            "body text",
        ),
        encoding="utf-8",
    )
    vault.rebuild_index()
    row = next(
        ln for ln in vault.index_md.read_text(encoding="utf-8").splitlines()
        if ln.startswith("| pipe-lesson-01 |")
    )
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert len(cells) == 5
    assert cells[3] == "a/b c"
    assert cells[4] == "2026-12-01/note"
    assert "index: fresh" in doctor(vault)


def test_query_gist_tail_window_retains_full_context(vault: Vault):
    prefix = "background context " * 14
    content = f"{prefix}TARGET_TOKEN_END."
    api.memory_ingest(
        case_id="tail",
        lesson=content,
        tags=["search"],
        source_summary="Tail window context",
        vault=vault,
    )
    out = api.memory_query("TARGET_TOKEN_END", vault=vault)
    gist = next(ln for ln in out.splitlines() if ln.startswith("   gist: ")).removeprefix("   gist: ")
    assert "TARGET_TOKEN_END" in gist
    assert len(gist) >= 140


def test_ingest_nan_confidence_defaults_safely(vault: Vault):
    out = api.memory_ingest(
        case_id="nanconf",
        lesson="confidence finite check",
        tags=["ops"],
        confidence=float("nan"),
        vault=vault,
    )
    assert "confidence 0.8" in out
    assert vault.get("nanconf-lesson-01").confidence == 0.8


def test_ingest_updates_index_with_existing_and_new_lessons(vault: Vault):
    api.memory_ingest(case_id="first", lesson="alpha unique lesson", tags=["a"], vault=vault)
    api.memory_ingest(case_id="second", lesson="beta unique lesson", tags=["b"], vault=vault)
    index_text = vault.index_md.read_text(encoding="utf-8")
    assert "first-lesson-01" in index_text
    assert "second-lesson-01" in index_text


def test_distill_clamps_non_positive_bounds(vault: Vault):
    api.memory_ingest(case_id="hot", lesson="one", tags=["t"], vault=vault)
    out = api.memory_distill(window_days=0, min_repeat=0, vault=vault)
    assert "Window: 1" in (vault.consolidations_dir / sorted(vault.consolidations_dir.glob("distill-*.md"))[0].name).read_text(encoding="utf-8")
    assert "Distill analysis (window 1d," in out


def test_doctor_reports_active_and_broken_lessons(vault: Vault):
    broken = vault.learnings_dir / "broken.md"
    broken.write_text("---\ncase_id: \x00\n---\nbroken\n", encoding="utf-8")
    report = doctor(vault)
    assert "broken file(s) — broken.md" in report
    assert "issue(s) found:" in report
