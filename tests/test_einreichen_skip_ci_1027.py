"""#1027: Einreichen-Merge trägt ``[skip ci]`` im Betreff und warnt vor Push-Deploy-Workflows.

Belegt die Akzeptanz aus Issue #1027:
1. Rot-Beweis / Merge-Betreff: ``to_spawn.py einreichen`` übergibt ``gh pr merge`` einen
   ``--subject``-Betreff mit ``[skip ci]``, sodass der entstehende Merge-Commit auf
   ``origin/main`` immer ``[skip ci]`` trägt (Bau-Session, Aufseher und offener PR).
2. Weg-Test gegen ein Probe-Repo: Ein Repo mit ``.github/workflows/deploy.yml``
   (``on: push: branches: [main]``) löst nach ``einreichen`` keinen Push-Workflow aus.
3. Hinweis beim Einrichten und beim Spec-Start (``startklar``): Push-Deploy-Workflows auf
   ``main``/``master`` werden erkannt und gemeldet, ohne ``einrichten --pruefen`` oder
   ``startklar`` rot zu schalten; reine Test- oder ``workflow_dispatch``-Workflows lösen
   keinen Fehlalarm aus.
"""

# ruff: noqa: F811 — ``welt`` kommt als Fixture aus test_einreichen_411 und wird als Parameter genannt.
from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from test_einreichen_411 import (  # noqa: F401 — ``welt`` ist ein Fixture
    _commit,
    _einreichen,
    _gh_aufrufe,
    _git,
    _remote_main,
    _ticket_wt,
    welt,
)

from conftest import attrappe, stub_pfad
from to_spawn import einreichen, einrichten, startklar

#: Wie GitHub ``gh pr merge``: ohne ``--subject`` entsteht „Merge pull request #41“ (ohne ``[skip ci]``),
#: mit ``--subject`` wird genau dieser Betreff als Merge-Commit-Betreff auf ``origin/main`` geschrieben.
GH_ATTRAPPE_MIT_BETREFF = r"""
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
log = Path(os.environ["EINREICHEN_GH_LOG"])
with log.open("a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
if args[:2] == ["pr", "list"]:
    print(os.environ.get("EINREICHEN_OFFENER_PR", ""))
elif args[:2] == ["pr", "create"]:
    print("https://github.com/test-org/test-repo/pull/41")
elif args[:2] == ["pr", "merge"]:
    head = args[args.index("--match-head-commit") + 1]
    betreff = args[args.index("--subject") + 1] if "--subject" in args else "Merge pull request #41"
    origin = git("remote", "get-url", "origin")
    stand = json.loads(log.with_suffix(".json").read_text(encoding="utf-8"))
    tmp = Path(stand["kratz"])
    if not tmp.exists():
        git("clone", "-q", origin, str(tmp))
        git("config", "user.email", "gh@test", cwd=tmp)
        git("config", "user.name", "gh", cwd=tmp)
    git("fetch", "-q", "origin", cwd=tmp)
    git("checkout", "-q", "-B", stand["haupt"], "origin/" + stand["haupt"], cwd=tmp)
    git("merge", "-q", "--no-ff", "-m", betreff, head, cwd=tmp)
    git("push", "-q", "origin", stand["haupt"], cwd=tmp)
    log.with_suffix(".merged").write_text(head, encoding="utf-8")
elif args[:2] == ["pr", "view"]:
    print("MERGED" if log.with_suffix(".merged").exists() else "OPEN")
else:
    sys.exit(9)
"""

DEPLOY_MAIN_YML = """\
name: Deploy App
on:
  push:
    branches: [main]
  workflow_dispatch:
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: bash scripts/live.sh
"""

DEPLOY_MASTER_YML = """\
name: Live-Auslieferung
on:
  push:
    branches:
      - master
jobs:
  ausliefern:
    runs-on: ubuntu-latest
    environment: production
    steps:
      - run: echo "ausliefern"
"""

TESTS_MAIN_YML = """\
name: Tests
on:
  push:
    branches: [main]
  pull_request:
jobs:
  pytest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pytest -q
"""

DEPLOY_NUR_DISPATCH_YML = """\
name: Deploy Manuell
on:
  workflow_dispatch:
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - run: bash scripts/live.sh
"""

DEPLOY_DEVELOP_YML = """\
name: Deploy Staging
on:
  push:
    branches: [develop]
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - run: bash scripts/staging.sh
"""


def _welt_mit_betreff(welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    stub = attrappe(welt["tmp"] / "gh-bin-1027", "gh", GH_ATTRAPPE_MIT_BETREFF)
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub_pfad(stub)))
    return welt


def _push_workflow_wuerde_starten(repo: Path, zweig: str) -> bool:
    """Bildet die GitHub-Actions-Skip-Regel nach: Push-Workflows starten nicht bei ``[skip ci]``."""
    nachricht = _git(repo, "log", "-1", "--format=%B", zweig)
    niedrig = nachricht.lower()
    marker = ("[skip ci]", "[ci skip]", "[no ci]", "[skip actions]", "[actions skip]")
    return not any(m in niedrig for m in marker)


# --- 1. Merge-Commit-Betreff trägt [skip ci] -------------------------------------------------


def test_einreichen_merge_commit_traegt_skip_ci_und_startet_keinen_push_workflow(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Weg-Test gegen ein Probe-Repo mit ``deploy.yml``: Merge-Betreff trägt ``[skip ci]`` (#1027)."""
    _welt_mit_betreff(welt, monkeypatch)
    klon = welt["klon"]
    _commit(klon, ".github/workflows/deploy.yml", DEPLOY_MAIN_YML, "ci: Deploy-Workflow")
    _git(klon, "push", "-q", "origin", "main")

    wt = _ticket_wt(welt)
    _commit(wt, "README.md", "Stand 145\n", "feat: Ticket 145 (#7) [skip ci]")
    erg = _einreichen(wt, "7")
    assert erg.returncode == 0, erg.stdout + erg.stderr

    merge_aufruf = next(a for a in _gh_aufrufe(welt) if a[:2] == ["pr", "merge"])
    assert "--subject" in merge_aufruf, f"gh pr merge ohne --subject: {merge_aufruf}"
    betreff = merge_aufruf[merge_aufruf.index("--subject") + 1]
    assert "[skip ci]" in betreff
    assert betreff.lower().count("[skip ci]") == 1

    remote_betreff = _git(welt["remote"], "log", "-1", "--format=%s", "main")
    assert "[skip ci]" in remote_betreff
    assert not _push_workflow_wuerde_starten(welt["remote"], "main")


def test_einreichen_ticket_ohne_skip_ci_im_commit_ergaenzt_skip_ci_im_merge_betreff(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch wenn der Ticket-Commit selbst kein ``[skip ci]`` trägt, bekommt der Merge-Commit ``[skip ci]``."""
    _welt_mit_betreff(welt, monkeypatch)
    wt = _ticket_wt(welt)
    _commit(wt, "README.md", "ohne Marker\n", "docs: Erklärung (#7)")
    erg = _einreichen(wt, "7")
    assert erg.returncode == 0, erg.stdout + erg.stderr

    remote_betreff = _git(welt["remote"], "log", "-1", "--format=%s", "main")
    assert "[skip ci]" in remote_betreff
    assert "#41" in remote_betreff
    assert not _push_workflow_wuerde_starten(welt["remote"], "main")


def test_einreichen_aufseher_und_offener_pr_tragen_skip_ci(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aufseher-Übergabe und bereits offener Pull-Request mergen ebenfalls mit ``[skip ci]``."""
    _welt_mit_betreff(welt, monkeypatch)
    monkeypatch.setenv("EINREICHEN_OFFENER_PR", "88")
    klon = welt["klon"]
    _commit(klon, "docs/HANDOFF_2026-12-02_waechter_1.md", "Stand\n", "docs(aufseher): Handoff [skip ci]")
    erg = _einreichen(klon, "1")
    assert erg.returncode == 0, erg.stdout + erg.stderr

    remote_betreff = _git(welt["remote"], "log", "-1", "--format=%s", "main")
    assert "[skip ci]" in remote_betreff
    assert "#88" in remote_betreff
    assert not _push_workflow_wuerde_starten(welt["remote"], "main")


def test_merge_betreff_helfer_einheitlich_und_ohne_doppelung() -> None:
    assert (
        einreichen.merge_betreff("175", "feat: Teil (#145)") == "Merge pull request #175: feat: Teil (#145) [skip ci]"
    )
    assert (
        einreichen.merge_betreff("175", "feat: Teil (#145) [skip ci]")
        == "Merge pull request #175: feat: Teil (#145) [skip ci]"
    )
    assert einreichen.merge_betreff("175", "") == "Merge pull request #175 [skip ci]"
    assert "\n" not in einreichen.merge_betreff("175", "Zeile 1\nZeile 2")


# --- 2. Push-Deploy-Workflow-Erkennung -------------------------------------------------------


def test_push_deploy_workflows_erkennt_main_und_master_ohne_fehlalarm(tmp_path: Path) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "deploy.yml").write_text(DEPLOY_MAIN_YML, encoding="utf-8")
    (wf / "live.yaml").write_text(DEPLOY_MASTER_YML, encoding="utf-8")
    (wf / "tests.yml").write_text(TESTS_MAIN_YML, encoding="utf-8")
    (wf / "deploy-manuell.yml").write_text(DEPLOY_NUR_DISPATCH_YML, encoding="utf-8")
    (wf / "deploy-develop.yml").write_text(DEPLOY_DEVELOP_YML, encoding="utf-8")

    gefunden = einreichen.push_deploy_workflows(tmp_path)
    assert gefunden == [".github/workflows/deploy.yml", ".github/workflows/live.yaml"]


def test_push_deploy_workflows_text_fallback_ohne_pyyaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ohne installiertes PyYAML greift der Text-Fallback zuverlässig."""
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "deploy.yml").write_text(DEPLOY_MAIN_YML, encoding="utf-8")
    (wf / "tests.yml").write_text(TESTS_MAIN_YML, encoding="utf-8")
    (wf / "deploy-manuell.yml").write_text(DEPLOY_NUR_DISPATCH_YML, encoding="utf-8")
    monkeypatch.setattr(einreichen, "_lade_yaml", lambda _text: None)

    assert einreichen.push_deploy_workflows(tmp_path) == [".github/workflows/deploy.yml"]


# --- 3. Hinweis beim Einrichten und beim Spec-Start (startklar) ------------------------------


def test_einrichten_meldet_hinweis_bei_push_deploy_workflow_und_bleibt_gruen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/test-org/app.git"],
        check=True,
    )
    wf = repo / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "deploy.yml").write_text(DEPLOY_MAIN_YML, encoding="utf-8")
    (repo / "README.md").write_text("app\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "start"], check=True)

    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))

    aus_ein = io.StringIO()
    assert einrichten.einrichten(repo, ausgabe=aus_ein) == 0
    assert "deploy.yml" in aus_ein.getvalue()
    assert "[skip ci]" in aus_ein.getvalue()

    aus_pruef = io.StringIO()
    code = einrichten.einrichten(repo, pruefen=True, ausgabe=aus_pruef)
    assert code == 0, aus_pruef.getvalue()
    assert "deploy.yml" in aus_pruef.getvalue()
    assert "[skip ci]" in aus_pruef.getvalue()


def test_startklar_meldet_push_deploy_hinweis_ohne_blockade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "deploy.yml").write_text(DEPLOY_MAIN_YML, encoding="utf-8")

    monkeypatch.setattr(startklar, "venv_sicherstellen", lambda *_a, **_k: startklar.Befund("venv", True, "ok"))
    monkeypatch.setattr(startklar, "konfig_pruefen", lambda *_a, **_k: [])
    monkeypatch.setattr(startklar, "schluessel_pruefen", lambda *_a, **_k: [])
    monkeypatch.setattr(startklar, "werkzeug_probe", lambda *_a, **_k: [])

    befunde = startklar.pruefe(tmp_path, 144)
    hinweise = [b for b in befunde if b.bereich == "push_deploy"]
    assert len(hinweise) == 1
    assert hinweise[0].ok is True
    assert "deploy.yml" in hinweise[0].text
    assert "[skip ci]" in hinweise[0].text
    code, text = startklar.ausgabe(befunde)
    assert code == 0
    assert "deploy.yml" in text
