"""#997 (Linux + Windows): Bau-Sessions (bau.py + agy/claude) beenden sich nach Ticket-Ende sauber.

Belegt beide Teile von Issue #997 (Probe-Lauf 9, Windows-PC, ohne tmux):
1. ``bau.py`` + Fertig-Wache (``umzug.starte_mit_umzug_wache`` / ``hooks.fertig_pruefen_und_melden``):
   auch unter Windows aktiv; erkennt geschlossene/erledigte Tickets bei ``agy`` und ``claude``,
   beendet den gesamten Kind-Prozessbaum über ``prozessbaum`` (auch wenn der Kindprozess von
   selbst endet und Enkel hinterlässt) und kehrt mit Exit-Code zurück, sodass die ``wt``-Tab-Shell
   schließt.
2. Aufpasser-Aufräumfunktion ohne tmux (``aufpasser.pc_fertige_aufraeumen`` +
   ``prozessbaum.ticket_bau_prozesse`` / ``prozessbaum.baum_beenden`` + Anbindung im
   PC-Briefkasten-Wecker): erkennt noch laufende ``bau.py``-/``agy``-/``claude``-/Tab-Prozesse
   geschlossener Tickets gezielt und beendet sie sauber, ohne offene/fremde Tickets oder
   fremde Sessions anzufassen.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import (
    aufpasser,
    briefkasten_wecker,
    hooks,
    pc_fenster,
    prozessbaum,
    ticket_zustand,
    umzug,
    werkzeug,
)

_FT_EPOCH = 11644473600.0
_T0 = 1_795_000_000.0


def _ft(unix: float) -> int:
    return int((unix + _FT_EPOCH) * 1e7)


def _bau_modul() -> Any:
    pfad = SKILL / "skripte" / "bau.py"
    spec = importlib.util.spec_from_file_location("_test_bau_997", pfad)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _warte_auf_datei(pfad: Path, frist_s: float = 8.0) -> str:
    ende = time.monotonic() + frist_s
    while time.monotonic() < ende:
        if pfad.is_file():
            inhalt = pfad.read_text(encoding="utf-8").strip()
            if inhalt:
                return inhalt
        time.sleep(0.05)
    raise AssertionError(f"Datei {pfad} erschien nicht binnen {frist_s} s")


def _not_kill(pid: int) -> None:
    if hasattr(prozessbaum, "baum_beenden"):
        prozessbaum.baum_beenden(pid, frist_s=0.5, hart_s=1.0)
        return
    try:
        os.kill(pid, 9)
    except OSError:
        pass


def _warte_tot(pid: int, frist_s: float = 8.0) -> bool:
    ende = time.monotonic() + frist_s
    while time.monotonic() < ende:
        if not prozessbaum.aktiv(pid):
            return True
        time.sleep(0.05)
    return not prozessbaum.aktiv(pid)


# --- 1. bau.py + Fertig-Wache auf Windows (agy + claude) ---------------------


def test_997_bau_und_hook_aktivieren_fertig_wache_auch_unter_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unter ``win32`` sind ``BAU_FERTIG_DATEI``, ``hooks.fertig_pruefen_und_melden`` und
    ``fertig_poll_s`` in ``bau.starte_session`` für ``agy`` und ``claude`` aktiv."""
    bau = _bau_modul()
    repo = tmp_path / "repo"
    (repo / ".to-spawn").mkdir(parents=True)
    wt = tmp_path / "wt-997"
    wt.mkdir()
    fertig = tmp_path / "fertig.json"

    monkeypatch.setattr(bau.sys, "platform", "win32")
    monkeypatch.setattr(hooks.sys, "platform", "win32")
    monkeypatch.setenv("BAU_TICKET", "997")
    monkeypatch.setenv("BAU_FERTIG_DATEI", str(fertig))
    monkeypatch.setenv("TO_SPAWN_LOG_REPO", str(wt))
    monkeypatch.setenv("TO_SPAWN_LOG_RUECKFALL", str(repo))
    monkeypatch.setenv("TO_SPAWN_START", str(time.time() - 10))
    monkeypatch.delenv("BAU_STAFFEL_DATEI", raising=False)
    monkeypatch.setattr(ticket_zustand, "lesen", lambda _t, _r=None: {"state": "CLOSED", "labels": []})

    assert hooks.fertig_pruefen_und_melden("") is True
    assert fertig.is_file()
    daten = json.loads(fertig.read_text(encoding="utf-8"))
    assert daten["ticket"] == "997"
    assert daten["grund"] == "Ticket zu"

    aufrufe: list[tuple[Path | None, float]] = []

    def fake_wache(
        _cmd: list[str],
        _umzug_datei: Path,
        *,
        fertig_datei: Path | None = None,
        fertig_poll_s: float = 0.0,
    ) -> tuple[int, dict[str, Any] | None]:
        aufrufe.append((fertig_datei, fertig_poll_s))
        return 0, None

    monkeypatch.setattr(bau.umzug, "starte_mit_umzug_wache", fake_wache)

    bau.starte_session(["agy.cmd", "-i", "auftrag"], tmp_path / "umzug.json")
    bau.starte_session(["claude.exe", "auftrag"], tmp_path / "umzug.json")

    assert len(aufrufe) == 2
    assert aufrufe[0] == (fertig, umzug.FERTIG_POLL_S)
    assert aufrufe[1] == (fertig, umzug.FERTIG_POLL_S)


# --- 2. bau.py / Fertig-Wache beendet agy + Kindprozessbaum ------------------


def test_997_fertig_wache_beendet_agy_und_kindbaum_nach_ticket_schluss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simuliertes Ticket schließt sich während laufender ``agy``-Session: die Fertig-Wache
    in ``umzug.starte_mit_umzug_wache`` (auch im simulierten Windows-Pfad) beendet ``agy``
    samt Kindprozess sauber und markiert ``beendet: True`` für Exit 0."""
    repo = tmp_path / "repo"
    (repo / ".to-spawn").mkdir(parents=True)
    wt = tmp_path / "wt-997"
    wt.mkdir()
    umzug_datei = tmp_path / "umzug.json"
    fertig_datei = tmp_path / "fertig.json"
    zu_flag = tmp_path / "ticket_997_zu.flag"
    kind_pid_datei = tmp_path / "kind.pid"

    monkeypatch.setenv("BAU_TICKET", "997")
    monkeypatch.setenv("BAU_FERTIG_DATEI", str(fertig_datei))
    monkeypatch.setenv("TO_SPAWN_LOG_REPO", str(wt))
    monkeypatch.setenv("TO_SPAWN_LOG_RUECKFALL", str(repo))
    monkeypatch.setenv("TO_SPAWN_START", str(time.time() - 10))
    monkeypatch.setenv("TO_SPAWN_FERTIG_RUHE_S", "0.2")
    monkeypatch.setenv("TO_SPAWN_FERTIG_POLL_S", "0.2")
    monkeypatch.delenv("BAU_STAFFEL_DATEI", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)

    monkeypatch.setattr(
        ticket_zustand,
        "lesen",
        lambda _t, _r=None: {"state": "CLOSED", "labels": []} if zu_flag.is_file() else {"state": "OPEN", "labels": []},
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("TO_SPAWN_TEST_BIN", str(bin_dir))
    agy_skript = bin_dir / "fake_agy_997.py"
    agy_skript.write_text(
        f"""import subprocess, sys, time
from pathlib import Path

kind = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(kind_pid_datei)!r}).write_text(str(kind.pid), encoding="utf-8")
time.sleep(0.15)
Path({str(zu_flag)!r}).write_text("closed\\n", encoding="utf-8")
time.sleep(60)
""",
        encoding="utf-8",
    )

    start = time.monotonic()
    _code, umzug_daten = umzug.starte_mit_umzug_wache(
        [sys.executable, str(agy_skript)],
        umzug_datei,
        takt=0.05,
        frist=3.0,
        fertig_datei=fertig_datei,
        fertig_poll_s=0.2,
    )
    dauer = time.monotonic() - start

    assert umzug_daten is None
    assert dauer < 8.0, f"Fertig-Wache hat geschlossene Session nicht zeitnah beendet ({dauer:.1f} s)"
    erg = umzug.lies_fertig(fertig_datei)
    assert erg is not None and erg.get("beendet") is True
    kind_pid = int(_warte_auf_datei(kind_pid_datei))
    assert _warte_tot(kind_pid, frist_s=5.0), f"Kindprozess {kind_pid} überlebte Ticket-Ende"


def test_997_selbstende_des_kindes_raeumt_ueberlebende_enkel_ab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Endet der Kindprozess (``agy``/``claude``) selbst, räumt ``starte_mit_umzug_wache``
    über ``prozessbaum`` zurückgelassene Enkelprozesse (z. B. MCP-Server) mit ab."""
    umzug_datei = tmp_path / "umzug.json"
    enkel_pid_datei = tmp_path / "enkel.pid"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("TO_SPAWN_TEST_BIN", str(bin_dir))
    skript = bin_dir / "fake_agy_exit_997.py"
    skript.write_text(
        f"""import subprocess, sys, time
from pathlib import Path

enkel = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(enkel_pid_datei)!r}).write_text(str(enkel.pid), encoding="utf-8")
time.sleep(0.4)
sys.exit(0)
""",
        encoding="utf-8",
    )

    code, umzug_daten = umzug.starte_mit_umzug_wache(
        [sys.executable, str(skript)],
        umzug_datei,
        takt=0.05,
        frist=3.0,
    )
    assert code == 0
    assert umzug_daten is None
    enkel_pid = int(_warte_auf_datei(enkel_pid_datei))
    try:
        assert _warte_tot(enkel_pid, frist_s=5.0), f"Enkelprozess {enkel_pid} überlebte Kind-Ende"
    finally:
        if prozessbaum.aktiv(enkel_pid):
            _not_kill(enkel_pid)


def test_997_fertig_wache_wirkt_auch_bei_simuliertem_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Auch wenn ``umzug._ist_windows()`` True meldet, bleibt die Fertig-Wache aktiv und
    beendet die stille fertige Session über ``taskkill /T /F`` statt sie ewig laufen zu lassen."""
    umzug_datei = tmp_path / "umzug.json"
    fertig_datei = tmp_path / "fertig.json"
    monkeypatch.setenv("TO_SPAWN_FERTIG_RUHE_S", "0.15")
    monkeypatch.setattr(umzug, "_ist_windows", lambda: True)

    aufrufe: list[list[str]] = []
    echt = subprocess.run

    def fake_run(cmd: object, *args: object, **kw: object) -> object:
        if isinstance(cmd, list) and cmd and cmd[0] == "taskkill":
            aufrufe.append([str(c) for c in cmd])
            if sys.platform == "win32":
                echt(cmd, capture_output=True, check=False)
            else:
                os.kill(int(cmd[2]), 9)
            return subprocess.CompletedProcess(cmd, 0, "ERFOLGREICH", "")
        return echt(cmd, *args, **kw)  # type: ignore[call-overload]

    monkeypatch.setattr(umzug.subprocess, "run", fake_run)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("TO_SPAWN_TEST_BIN", str(bin_dir))
    skript = bin_dir / "fake_win_agy.py"
    skript.write_text(
        f"""import json, time
from pathlib import Path

Path({str(fertig_datei)!r}).write_text(
    json.dumps({{"ticket": "997", "grund": "Ticket zu", "zeit": time.time()}}),
    encoding="utf-8",
)
time.sleep(5)
""",
        encoding="utf-8",
    )

    start = time.monotonic()
    _code, umzug_daten = umzug.starte_mit_umzug_wache(
        [sys.executable, str(skript)],
        umzug_datei,
        takt=0.05,
        frist=3.0,
        fertig_datei=fertig_datei,
    )
    dauer = time.monotonic() - start
    assert umzug_daten is None
    assert dauer < 3.5, f"Windows-Fertig-Wache hat nicht beendet ({dauer:.1f} s)"
    assert aufrufe and aufrufe[0][:2] == ["taskkill", "/PID"] and aufrufe[0][3:] == ["/T", "/F"]
    erg = umzug.lies_fertig(fertig_datei)
    assert erg is not None and erg.get("beendet") is True


# --- 3. Aufpasser-Aufräumfunktion ohne tmux (PC + plattformneutral) ----------


def test_997_aufpasser_pc_raeumt_nur_geschlossenes_ticket_und_tab_ohne_tmux(tmp_path: Path) -> None:
    """Reine Prozesslisten-Prüfung (Windows-Form, ohne tmux):
    - Ticket #997 (CLOSED): Tab-``pwsh`` (200) → ``bau.py 997`` (300) → ``agy.exe`` (400) → ``node.exe`` (401)
      wird vollständig beendet.
    - Ticket #996 (CLOSED, nur noch leerer Tab-``pwsh`` 250 ohne ``bau.py``): Tab-``pwsh`` (250) wird beendet.
    - Ticket #998 (OPEN), Ticket #999 (unbekannt/fail-closed), geteilter Tab (mit fremdem Kind),
      ``wache.py`` und fremde ``agy.exe`` bleiben unangetastet."""
    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 60)),
        # #997 (CLOSED): voller Baum mit Tab-pwsh, bau.py, agy, MCP-Kind
        200: (
            100,
            r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command "bau 997 && & { if ($LASTEXITCODE -eq 0) { exit 0 } }"',
            _ft(_T0 - 50),
        ),
        201: (200, r"C:\Windows\System32\conhost.exe 0x4", _ft(_T0 - 50)),
        300: (200, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 997 --sofort --runner agy', _ft(_T0 - 45)),
        400: (300, r'"C:\Tools\agy.exe" -i "Ticket 997"', _ft(_T0 - 40)),
        401: (400, r'"C:\Program Files\nodejs\node.exe" mcp-server.js', _ft(_T0 - 39)),
        # #996 (CLOSED): übrig gebliebener leerer Tab-pwsh ohne bau.py
        250: (
            100,
            r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command "bau 996"',
            _ft(_T0 - 48),
        ),
        251: (250, r"C:\Windows\System32\conhost.exe 0x4", _ft(_T0 - 48)),
        # #998 (OPEN): darf nicht angefasst werden
        500: (100, r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command "bau 998"', _ft(_T0 - 30)),
        600: (500, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 998 --sofort', _ft(_T0 - 25)),
        700: (600, r'"C:\Tools\agy.exe" -i "Ticket 998"', _ft(_T0 - 20)),
        # #999 (unbekannt = None): fail-closed, darf nicht angefasst werden
        800: (100, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 999 --sofort', _ft(_T0 - 15)),
        801: (800, r'"C:\Tools\claude.exe" --model claude-opus-5-5', _ft(_T0 - 10)),
        # Fremde Shell + fremdes agy + Aufseher (wache.py): dürfen nie angefasst werden
        900: (100, r'"C:\Program Files\PowerShell\7\pwsh.exe"', _ft(_T0 - 55)),
        901: (900, r'"C:\Tools\agy.exe" -i "fremde aufgabe"', _ft(_T0 - 10)),
        910: (100, r'"C:\Python313\python.exe" C:\skill\skripte\wache.py 57', _ft(_T0 - 55)),
        911: (910, r'"C:\Tools\claude.exe" --resume wache-57', _ft(_T0 - 54)),
    }

    staende: dict[int, dict[str, Any] | None] = {
        996: {"state": "CLOSED", "labels": []},
        997: {"state": "CLOSED", "labels": []},
        998: {"state": "OPEN", "labels": []},
        999: None,
    }
    beendet_aufrufe: list[tuple[int, tuple[int, ...]]] = []

    def fake_beenden(wurzel: int, alle: list[int] | tuple[int, ...]) -> bool:
        beendet_aufrufe.append((wurzel, tuple(alle)))
        return True

    ergebnisse = aufpasser.pc_fertige_aufraeumen(
        tmp_path,
        prozesse=prozesse,
        stand_lesen=staende.get,
        beenden=fake_beenden,
        aktiv_pruefen=lambda _g: False,
        ruhe_s=0.0,
    )

    assert [e.ticket for e in ergebnisse] == [996, 997]
    assert all(e.erfolg for e in ergebnisse)
    assert beendet_aufrufe[0][0] == 250
    assert 250 in beendet_aufrufe[0][1]
    assert beendet_aufrufe[1][0] == 200
    assert {200, 300, 400, 401}.issubset(set(beendet_aufrufe[1][1]))
    alle_getroffenen = {pid for _w, pids in beendet_aufrufe for pid in pids}
    for fremd in (500, 600, 700, 800, 801, 900, 901, 910, 911):
        assert fremd not in alle_getroffenen, f"Fremde PID {fremd} wurde fälschlich angefasst"


def test_997_aufpasser_pc_beendet_echten_bau_und_agy_prozessbaum_und_schont_fremdes_ticket(tmp_path: Path) -> None:
    """Echter Prozess-Test (Linux + Windows, ohne tmux):
    Zwei simulierte ``bau.py``-Prozessbäume laufen parallel (#99701 geschlossen, #99702 offen),
    jeweils mit laufendem Kindprozess (simuliertes ``agy``). ``aufpasser.pc_fertige_aufraeumen``
    beendet gezielt den gesamten Baum von #99701 und lässt #99702 unberührt."""
    bau_attrappe = tmp_path / "bau.py"
    bau_attrappe.write_text(
        """import subprocess, sys, time
from pathlib import Path

ticket = sys.argv[1]
pid_datei = Path(sys.argv[2])
kind = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pid_datei.write_text(str(kind.pid), encoding="utf-8")
try:
    kind.wait(timeout=60)
except subprocess.TimeoutExpired:
    kind.kill()
""",
        encoding="utf-8",
    )

    kind_zu_datei = tmp_path / "kind_99701.pid"
    kind_offen_datei = tmp_path / "kind_99702.pid"
    proc_zu = subprocess.Popen(
        [sys.executable, str(bau_attrappe), "99701", str(kind_zu_datei)],
        cwd=tmp_path,
        **prozessbaum.fensterlos(),
    )
    proc_offen = subprocess.Popen(
        [sys.executable, str(bau_attrappe), "99702", str(kind_offen_datei)],
        cwd=tmp_path,
        **prozessbaum.fensterlos(),
    )
    kind_zu_pid = 0
    kind_offen_pid = 0
    try:
        kind_zu_pid = int(_warte_auf_datei(kind_zu_datei))
        kind_offen_pid = int(_warte_auf_datei(kind_offen_datei))
        assert prozessbaum.aktiv(proc_zu.pid)
        assert prozessbaum.aktiv(kind_zu_pid)
        assert prozessbaum.aktiv(proc_offen.pid)
        assert prozessbaum.aktiv(kind_offen_pid)

        staende: dict[int, dict[str, Any]] = {
            99701: {"state": "CLOSED", "labels": []},
            99702: {"state": "OPEN", "labels": []},
        }
        ergebnisse = aufpasser.pc_fertige_aufraeumen(
            tmp_path,
            tickets=[99701, 99702],
            stand_lesen=staende.get,
            aktiv_pruefen=lambda _g: False,
            ruhe_s=0.0,
        )

        assert len(ergebnisse) == 1
        assert ergebnisse[0].ticket == 99701
        assert ergebnisse[0].erfolg is True
        assert _warte_tot(proc_zu.pid, frist_s=5.0), "bau.py #99701 lief nach Aufräumen weiter"
        assert _warte_tot(kind_zu_pid, frist_s=5.0), "Kindprozess von #99701 lief nach Aufräumen weiter"
        assert prozessbaum.aktiv(proc_offen.pid), "Offenes Ticket #99702 wurde fälschlich beendet"
        assert prozessbaum.aktiv(kind_offen_pid), "Kindprozess von offenem Ticket #99702 wurde fälschlich beendet"
    finally:
        for p in (proc_zu, proc_offen):
            if p.poll() is None:
                _not_kill(p.pid)
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=3)
        for kpid in (kind_zu_pid, kind_offen_pid):
            if kpid and prozessbaum.aktiv(kpid):
                _not_kill(kpid)


# --- 4. pc_fenster + werkzeug + Briefkasten-Wecker PC-Integration ------------


def test_997_pc_fenster_und_werkzeug_erkennen_agy_und_cmd_shim() -> None:
    """``werkzeug.ist_session_zeile`` und ``pc_fenster.lauf_aus`` erkennen ``agy.exe`` und
    ``cmd.exe /c agy.cmd`` unter ``bau.py <N>`` samt umschließendem Tab-``pwsh``."""
    assert werkzeug.ist_session_zeile(
        r'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\agy.cmd" -i prompt',
        windows=True,
    )
    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 30)),
        200: (100, r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command "bau 997"', _ft(_T0 - 20)),
        300: (200, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 997 --sofort --runner agy', _ft(_T0 - 10)),
        400: (300, r'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\agy.cmd" -i prompt', _ft(_T0)),
    }
    lauf = pc_fenster.lauf_aus(prozesse, 997)
    assert lauf.tab_pid == 200
    assert lauf.bau_pid == 300
    assert lauf.session_pid == 400


def test_997_briefkasten_wecker_pc_stoesst_aufpasser_fuer_geschlossene_tickets_an(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Im PC-Modus ohne tmux (``pane=""``, Takt ≤ 30 s) stößt ``briefkasten_wecker.Wecker``
    bei geschlossenen Spec-Tickets ``aufpasser.pc_fertige_aufraeumen`` gezielt für diese an."""
    repo = tmp_path / "repo"
    man_dir = repo / "docs" / "agents" / "manifests"
    man_dir.mkdir(parents=True)
    (man_dir / "spec-57.json").write_text(
        json.dumps({"spec": 57, "tickets": {"997": {"title": "A"}, "998": {"title": "B"}}}),
        encoding="utf-8",
    )

    geweckt: list[str] = []
    aufgeraeumt: list[tuple[Path | None, list[int]]] = []

    monkeypatch.setattr(briefkasten_wecker.capo, "live_gelaufen", lambda *_a, **_k: False)
    monkeypatch.setattr(
        aufpasser,
        "pc_fertige_aufraeumen",
        lambda ziel_repo=None, *, tickets=None, **_kw: (
            aufgeraeumt.append((ziel_repo, sorted(tickets or ()))),
            [],
        )[1],
    )

    wecker = briefkasten_wecker.Wecker(
        57,
        repo,
        "",
        gh_repo="owner/repo",
        aufseher_wecken=lambda text: (geweckt.append(text), True)[1],
    )
    monkeypatch.setattr(
        wecker,
        "_lage",
        lambda _tickets: {
            "997": {"state": "CLOSED", "comments": {"nodes": []}},
            "998": {"state": "OPEN", "comments": {"nodes": []}},
        },
    )
    wecker._tickets_blick()

    assert aufgeraeumt == [(repo, [997])]
