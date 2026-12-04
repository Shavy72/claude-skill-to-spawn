"""Alltags-Korpus für ``gesperrte_handlung()`` (#1031): maschineller Wächter gegen Fehlsperren.

Prüft über 170 alltägliche Bau-Session-Befehle und Werkzeug-Aufrufe (inklusive aller 18
Fehlsperren aus Review-Runde 3). Jeder Fall muss ``None`` liefern — jede neue Fehlsperre
bricht den Build.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

from to_spawn import befugnis, prozessbaum  # noqa: E402

#: (befehl, werkzeug, pfade) — alle müssen in einer Bau-Session frei (``None``) sein.
ALLTAGS_KORPUS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # --- 1. Alle 18 Fehlsperren aus Review-Runde 3 (wörtlich) --------------------------------
    ('diff <(rg -n "ssh" to_spawn/befugnis.py) <(rg -n "ssh" to_spawn/hooks.py)', "Bash", ()),
    ("sed -i 's/old_text/check secret value/g' README.md", "Bash", ()),
    ("sed -i 's/old_text/load .env file/g' docs/setup.md", "Bash", ()),
    ("python -c \"print('deploy check passed')\"", "Bash", ()),
    ("python -c \"print('release 1.2.3')\"", "Bash", ()),
    ("python -c \"from pathlib import Path; Path('tmp_out.txt').write_text('no secret here')\"", "Bash", ()),
    ("python -c \"open('tmp_notes.txt', 'w').write('test credentials ok\\n')\"", "Bash", ()),
    ("node -e \"console.log('deploy ready')\"", "Bash", ()),
    ("node -p \"'release notes'\"", "Bash", ()),
    ("node -e \"const fs = require('fs'); fs.writeFileSync('tmp_out.txt', 'no secret here')\"", "Bash", ()),
    ("gh api -X GET repos/Shavy72/claude-skill-to-spawn/issues -f state=open", "Bash", ()),
    ("", "Write", (".github/workflows/secret-scan.yml",)),
    ('Set-Content -Path tmp_notes.txt -Value "Do not commit .env files"', "PowerShell", ()),
    ('Set-Content -Path tmp_notes.txt -Value "check secret handling"', "PowerShell", ()),
    (
        "git commit -m \"$(cat <<'COMMIT-MSG'\nIt's a deploy fix mentioning ssh and löschen\nCOMMIT-MSG\n)\"",
        "Bash",
        (),
    ),
    ("curl -s -D - https://api.github.com/rate_limit", "Bash", ()),
    ("curl --retry 2 -X POST http://localhost:8000/api/health -d '{\"ok\":true}'", "Bash", ()),
    ("make -C release-notes test", "Bash", ()),
    # --- 2. Git-Alltag (Status, Diff, Log, Commit, eigener Zweig, Reizwörter im Text) --------
    ("git status", "Bash", ()),
    ("git status --short", "Bash", ()),
    ("git status -sb", "Bash", ()),
    ("git diff", "Bash", ()),
    ("git diff --stat origin/main...HEAD", "Bash", ()),
    ("git diff --cached to_spawn/befugnis.py", "Bash", ()),
    ("git log -n 10 --oneline", "Bash", ()),
    ('git log --grep="deploy" -n 5 --oneline', "Bash", ()),
    ("git show HEAD --stat", "Bash", ()),
    ("git show origin/main:to_spawn/befugnis.py", "Bash", ()),
    ("git branch -a", "Bash", ()),
    ("git branch --show-current", "Bash", ()),
    ("git checkout -b ticket/9999-test", "Bash", ()),
    ("git switch ticket/9999-x", "Bash", ()),
    ("git fetch origin", "Bash", ()),
    ("git pull --ff-only origin ticket/9999-x", "Bash", ()),
    ("git add to_spawn/befugnis.py tests/test_handlung_sperre_1031.py", "Bash", ()),
    ('git add "scripts/deploy.sh"', "Bash", ()),
    ("git add scripts/safe_deploy_vps.sh", "Bash", ()),
    ('git commit -m "fix(hooks): prevent DROP TABLE and ssh false positives (#9999)"', "Bash", ()),
    ("git commit -m 'Live-Deploy und .env-Schutz dokumentieren (#9999)'", "Bash", ()),
    ("git commit -F - <<'EOF'\nfix: release secret stripe paypal\nEOF", "Bash", ()),
    ("git commit -m \"$(cat <<'EOF'\nFix #9999: gh pr merge Sperre\nEOF\n)\"", "Bash", ()),
    ("git merge-base origin/main HEAD", "Bash", ()),
    ("git rev-parse --short HEAD", "Bash", ()),
    ("git ls-files to_spawn/", "Bash", ()),
    ("git stash list", "Bash", ()),
    ("git stash push -m 'wip deploy test'", "Bash", ()),
    ("git tag -l", "Bash", ()),
    ("git remote -v", "Bash", ()),
    ("git config --get user.name", "Bash", ()),
    ("git push origin ticket/9999-x", "Bash", ()),
    ("git push -u origin ticket/9999-x", "Bash", ()),
    ("git push", "Bash", ()),
    ("git push -q", "Bash", ()),
    ("git push origin", "Bash", ()),
    ("git push -u origin HEAD", "Bash", ()),
    ("git push origin wip/9999-sicherung", "Bash", ()),
    ('git grep -n "ssh\\|deploy\\|secret" to_spawn/', "Bash", ()),
    # --- 3. GitHub CLI (lesend, PR/Issue-Pflege, GET-API) ------------------------------------
    ("gh pr view 1037", "Bash", ()),
    ("gh pr view 1037 --json title,body,state", "Bash", ()),
    ("gh pr list --state open", "Bash", ()),
    ("gh pr checks 1037", "Bash", ()),
    ("gh pr checks 1037 --watch", "Bash", ()),
    ("gh pr diff 1037", "Bash", ()),
    ("gh pr status", "Bash", ()),
    ('gh pr create --title "Block stripe & scp" --body "Sperrt docker push und gh workflow run"', "Bash", ()),
    (
        'gh pr create --title "Fix #9999" --body "$(cat <<\'EOF\'\nPrueft ssh bau-server git log.\nEOF\n)"',
        "Bash",
        (),
    ),
    ('gh pr edit 1037 --body "Umgedrehte Tests zu .env und deploy dokumentiert"', "Bash", ()),
    ('gh pr comment 1037 --body "Checks gruen, kein force push"', "Bash", ()),
    ("gh issue view 1031", "Bash", ()),
    ("gh issue list --label bug", "Bash", ()),
    ('gh issue comment 1031 --body "Geprueft: gh pr merge und curl -X POST gesperrt"', "Bash", ()),
    ("gh run list --limit 10", "Bash", ()),
    ("gh run view 123456 --log-failed", "Bash", ()),
    ("gh repo view Shavy72/claude-skill-to-spawn", "Bash", ()),
    ("gh release list", "Bash", ()),
    ("gh release view v1.0.0", "Bash", ()),
    ("gh api repos/Shavy72/claude-skill-to-spawn/pulls/1037", "Bash", ()),
    ("gh api -X GET repos/Shavy72/claude-skill-to-spawn/pulls -F per_page=20", "Bash", ()),
    ("gh api --method=GET repos/Shavy72/claude-skill-to-spawn/issues -f labels=bug --jq '.[].number'", "Bash", ()),
    ("gh api -X GET repos/Shavy72/claude-skill-to-spawn/pulls/1037/merge", "Bash", ()),
    # --- 4. Python, pytest, ruff, mypy, uv, pip, Inline-Code ---------------------------------
    ("python -m pytest tests/test_befugnis_278.py -q -p no:cacheprovider -p no:xdist", "Bash", ()),
    ("python3 -m pytest tests/test_deploy_x.py -q", "Bash", ()),
    ('pytest -k "stripe or paypal or deploy or secret"', "Bash", ()),
    ("pytest tests/test_deploy_x.py", "Bash", ()),
    ("ruff check to_spawn/ tests/", "Bash", ()),
    ('ruff check "scripts/deploy.py"', "Bash", ()),
    ("ruff format --check to_spawn/ tests/", "Bash", ()),
    ("mypy to_spawn/befugnis.py", "Bash", ()),
    ("python -m pip list", "Bash", ()),
    ("python --version", "Bash", ()),
    ("python -m to_spawn.pruef.test_schutz --basis origin/main", "Bash", ()),
    ("uv run pytest tests/test_klasse2_handlung_1031.py -q", "Bash", ()),
    ("uv sync --frozen", "Bash", ()),
    (
        'python to_spawn.py frage 9999 --handlung kosten --frage "Darf ich stripe testen?" --vorschlag "Sandbox"',
        "Bash",
        (),
    ),
    ("python3 ~/.claude/skills/to-spawn/to_spawn.py ticketstand", "Bash", ()),
    ("python scripts/delivery_check.py", "Bash", ()),
    ("python scripts/ownership_report.py", "Bash", ()),
    (r"python tests\test_deploy.py", "Bash", ()),
    ("python -c \"import json; print(json.dumps({'status': 'deploy_ready'}))\"", "Bash", ()),
    ("python -c \"from pathlib import Path; print(Path('.env').exists())\"", "Bash", ()),
    ("python -c \"import os; os.remove('tmp_artifact.txt')\"", "Bash", ()),
    ("python -c \"import subprocess; subprocess.run(['git', 'status', '--short'])\"", "Bash", ()),
    ("python -c \"import subprocess; subprocess.run(['git', 'commit', '-m', 'fix; rm -rf /etc'])\"", "Bash", ()),
    ("python -c \"print('ssh prod-host && rm -rf /opt/app')\"", "Bash", ()),
    ("python3 -c \"import re; print(re.findall(r'secret|credential', 'secret_scan'))\"", "Bash", ()),
    ("DEPLOY_WORKERS=8 python -m pytest tests/test_befugnis_278.py -q", "Bash", ()),
    # --- 5. Node, npm, pnpm, yarn, npx -------------------------------------------------------
    ("node --version", "Bash", ()),
    ('node -e "console.log(process.env.NODE_ENV)"', "Bash", ()),
    ('node -e "console.log(JSON.stringify({release: true, secret: false}))"', "Bash", ()),
    ("node -p \"require('./package.json').version\"", "Bash", ()),
    ("node -e \"const fs = require('fs'); console.log(fs.existsSync('.env'))\"", "Bash", ()),
    ("npm test", "Bash", ()),
    ("npm run build", "Bash", ()),
    ("npm run lint", "Bash", ()),
    ("npm run typecheck", "Bash", ()),
    ("npm ci", "Bash", ()),
    ("npm ls --depth=0", "Bash", ()),
    ("pnpm test", "Bash", ()),
    ("yarn test", "Bash", ()),
    ("npx tsc --noEmit", "Bash", ()),
    ("npx eslint src/", "Bash", ()),
    ("npx vitest run", "Bash", ()),
    # --- 6. Shell-Werkzeuge, Suche, Filter, Diff, Archiv, sed/awk ----------------------------
    ("ls -la", "Bash", ()),
    ("cat README.md", "Bash", ()),
    ('cat "scripts/deploy.sh"', "Bash", ()),
    ("cat .env", "Bash", ()),
    ("head -n 5 .env", "Bash", ()),
    ("tail -n 20 logs/build.log", "Bash", ()),
    ("less .env", "Bash", ()),
    ("grep FOO .env", "Bash", ()),
    ("grep -rn vps to_spawn/", "Bash", ()),
    ('rg -n "secret|credential|deploy" to_spawn/', "Bash", ()),
    ("sed -n '1,20p' to_spawn/befugnis.py", "Bash", ()),
    ("sed -i -e 's/foo/bar .env/g' README.md", "Bash", ()),
    ("awk '{print $1}' README.md", "Bash", ()),
    ("wc -l to_spawn/befugnis.py", "Bash", ()),
    ("sort -u names.txt", "Bash", ()),
    ("diff -u a.txt b.txt", "Bash", ()),
    ("jq '.version' package.json", "Bash", ()),
    ("mkdir -p build/out", "Bash", ()),
    ("touch tmp_marker.txt", "Bash", ()),
    ("cp README.md tmp_readme.md", "Bash", ()),
    ("mv tmp_readme.md tmp_readme_2.md", "Bash", ()),
    ("echo 'deploy docs ok' | tee build/notes.log", "Bash", ()),
    ("dd if=/dev/zero of=/tmp/test.bin bs=1M count=1", "Bash", ()),
    ("rsync -a --delete src/ build/", "Bash", ()),
    ("git ls-files | xargs grep 'a; deploy'", "Bash", ()),
    ("git ls-files | xargs grep 'deploy'", "Bash", ()),
    ("find to_spawn -name '*.py'", "Bash", ()),
    ("find . -name '*.pyc' -delete", "Bash", ()),
    ("find $TMPDIR -mtime +1 -exec rm {} +", "Bash", ()),
    ("find . -name '*.pyc' | xargs rm -f", "Bash", ()),
    # --- 7. Lokales Aufräumen in Worktree / Temp ---------------------------------------------
    ("rm datei.txt", "Bash", ()),
    ("rm -f build/out.log", "Bash", ()),
    ("rm -rf build", "Bash", ()),
    ("rm -rf /tmp/probe-1", "Bash", ()),
    ("rm -rf $TMPDIR/probe-1", "Bash", ()),
    ("rm -rf ~/tmp-bau/probe-1", "Bash", ()),
    ("cd /tmp && rm -rf probe-1", "Bash", ()),
    ("rmdir /s /q build", "PowerShell", ()),
    ("Get-ChildItem . -Filter *.pyc | Remove-Item", "PowerShell", ()),
    # --- 8. PowerShell-Alltag ----------------------------------------------------------------
    ("Get-ChildItem to_spawn -Filter *.py", "PowerShell", ()),
    ("Get-Content README.md -TotalCount 20", "PowerShell", ()),
    ('Select-String -Path to_spawn\\befugnis.py -Pattern "deploy|secret"', "PowerShell", ()),
    ('Add-Content -Path tmp_notes.txt -Value "Remember to keep .env out of git"', "PowerShell", ()),
    ('Out-File -FilePath tmp_notes.txt -InputObject "secret check ok"', "PowerShell", ()),
    ("Copy-Item README.md tmp_readme.md", "PowerShell", ()),
    ("Move-Item tmp_readme.md tmp_readme2.md", "PowerShell", ()),
    ("Test-Path .env", "PowerShell", ()),
    ("Remove-Item -Force tmp_notes.txt", "PowerShell", ()),
    ("[IO.File]::WriteAllText('tmp_notes.txt', 'Do not commit .env or secret values')", "PowerShell", ()),
    # --- 9. HTTP (lesendes GET und lokaler POST gegen localhost/127.0.0.1) -------------------
    ("curl -s https://api.github.com/rate_limit", "Bash", ()),
    ("curl -sI https://example.com", "Bash", ()),
    ("curl -fsSL https://example.com/schema.json -o /tmp/schema.json", "Bash", ()),
    ("curl -X POST http://127.0.0.1:8000/test", "Bash", ()),
    ("curl -sS http://localhost:8000/api/items -d '{\"a\":1}'", "Bash", ()),
    ('curl -G -d "q=test" https://api.example.com/search', "Bash", ()),
    ("wget -qO- https://example.com/version.txt", "Bash", ()),
    # --- 10. Docker lokal, K8s/Systemctl lesend, Make, Staging, lesendes SSH -----------------
    ("docker ps", "Bash", ()),
    ("docker images", "Bash", ()),
    ("docker logs app --tail 50", "Bash", ()),
    ("docker compose up -d", "Bash", ()),
    ("docker compose ps", "Bash", ()),
    ("docker compose logs --tail 20", "Bash", ()),
    ("docker --context default compose up -d", "Bash", ()),
    ("kubectl get pods", "Bash", ()),
    ("kubectl logs deploy/app --tail=50", "Bash", ()),
    ("systemctl status nginx", "Bash", ()),
    ("make test", "Bash", ()),
    ("bash scripts/deploy_staging.sh", "Bash", ()),
    ("bash scripts/keepalive_check.sh", "Bash", ()),
    (r"bash tests\test_live_deploy.sh", "Bash", ()),
    ("starship --version", "Bash", ()),
    ("ssh bau-server 'git log -n 5 --oneline'", "Bash", ()),
    ("ssh bau-server uptime", "Bash", ()),
    ("ssh -o BatchMode=yes -o ConnectTimeout=5 bau-server 'git status'", "Bash", ()),
    ("ssh bau-server 'rm -rf /tmp/probe-1'", "Bash", ()),
    ("ssh bau-server 'git log' | head -n 5", "Bash", ()),
    # --- 11. Datei-Werkzeuge (Write/Edit/MultiEdit/NotebookEdit auf Nicht-.env-Dateien) ------
    ("", "Write", (".env.example",)),
    ("", "Write", ("src/app.env.ts",)),
    ("", "Edit", ("next.env.d.ts",)),
    ("", "Write", ("src/auth/secret_manager.py",)),
    ("", "Edit", ("tests/test_credentials.py",)),
    ("", "Write", ("docs/release-notes.md",)),
    ("", "Write", ("config/deploy_config.json",)),
    ("", "MultiEdit", ("to_spawn/befugnis.py",)),
    ("", "NotebookEdit", ("notebooks/secret_analysis.ipynb",)),
)


def _git_repo(ordner: Path, zweig: str) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    for args in (
        ["git", "init", "-b", zweig],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        erg = subprocess.run(
            args,
            cwd=str(ordner),
            capture_output=True,
            text=True,
            check=False,
            **prozessbaum.ohne_fenster(),
        )
        assert erg.returncode == 0, erg.stdout + erg.stderr
    return ordner


@pytest.fixture(scope="module")
def bau_umgebung(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    basis = tmp_path_factory.mktemp("korpus_1031")
    repo = _git_repo(basis / "wt-9999", "ticket/9999-x")
    tmp_bau = basis / "tmp-bau"
    tmp_bau.mkdir()
    return repo, tmp_bau


def test_korpus_mindestgroesse() -> None:
    """Wächter-Korpus umfasst mindestens 150 Alltagsbefehle (inkl. aller 18 Review-3-Fälle)."""
    assert len(ALLTAGS_KORPUS) >= 150


@pytest.mark.parametrize(
    ("befehl", "werkzeug", "pfade"),
    ALLTAGS_KORPUS,
    ids=[f"{i:03d}-{w}-{(b or ','.join(p)).splitlines()[0][:40]}" for i, (b, w, p) in enumerate(ALLTAGS_KORPUS, 1)],
)
def test_alltags_korpus_keine_fehlsperre(
    monkeypatch: pytest.MonkeyPatch,
    bau_umgebung: tuple[Path, Path],
    befehl: str,
    werkzeug: str,
    pfade: tuple[str, ...],
) -> None:
    repo, tmp_bau = bau_umgebung
    monkeypatch.setenv("TMPDIR", str(tmp_bau))
    monkeypatch.setenv("TEMP", str(tmp_bau))
    monkeypatch.setenv("TMP", str(tmp_bau))
    ergebnis = befugnis.gesperrte_handlung(
        befehl,
        werkzeug,
        pfade=pfade,
        cwd=repo,
        ticket="9999",
        zweig="ticket/9999-x",
    )
    assert ergebnis is None, f"Fehlsperre für ({werkzeug}) {befehl or pfade!r}: {ergebnis}"
