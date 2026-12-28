"""#1060: Aufseher läuft nur, solange die Spec Arbeit hat.

Ganzer Aufpasser-Lauf gegen eine Welt im Speicher: keine echten Prozesse, kein tmux, keine Crontab.
"""

from __future__ import annotations

import json
import re
import shlex
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest

from to_spawn import aufpasser, prozessbaum, sessions_datei, speicher, spec_lage, taktgeber, tmux_aufruf, wiederaufnahme

SPEC = "700"
SITZUNG = f"spec-probe-{SPEC}"
JETZT = 2_000_000_000.0


class Welt:
    """Attrappe für alles außerhalb des Aufpassers; ``fenster``: Name → arbeitet gerade?"""

    def __init__(self, tmp: Path, mp: pytest.MonkeyPatch) -> None:
        self.repo = self.klon(tmp, "probe")
        self.tmp = tmp
        self.zustand = tmp / "zustand"
        self.heim = tmp / "heim"
        (self.heim / ".claude" / "sessions").mkdir(parents=True)
        self.fenster: dict[str, bool] = {}
        self.lage = "arbeit"
        self.lage_fragen: list[tuple[Path, int]] = []
        self.starts: list[str] = []
        self.kommentare: list[str] = []
        self.signale: list[tuple[list[int], Any]] = []
        self.prozesse: dict[int, tuple[list[str], Path]] = {}
        self.crontab = ""
        self.boot = "boot-1"
        self.jetzt = JETZT
        self.tmux_fehler = ""
        self.labels: list[dict[str, str]] = []
        a = aufpasser.Aufpasser
        mp.setattr(aufpasser.sys, "platform", "linux")
        mp.setattr(aufpasser.pc_fenster, "am_pc", lambda: False)
        mp.setattr(aufpasser, "_boot_kennung", lambda: self.boot, raising=False)
        mp.setattr(aufpasser.time, "sleep", lambda _s: None)
        mp.setattr(aufpasser.time, "time", lambda: self.jetzt)
        mp.setattr(a, "tmux", self._tmux)
        mp.setattr(a, "sitzungen", lambda _s: [(SITZUNG, SPEC)] if self.fenster else [])
        mp.setattr(a, "fenster", lambda _s, _n, _p: self._fenster())
        mp.setattr(a, "_pane_lesen", lambda _s, ziel: (f"ruhig {ziel}", f"ruhig {ziel}"))
        mp.setattr(a, "pane_text", lambda _s, ziel: f"ruhig {ziel}")
        mp.setattr(a, "session", lambda _s, f: self._info(f))
        mp.setattr(a, "_deploy_wache", lambda _s, _r: [])
        mp.setattr(a, "vor_eingriff", lambda _s, *_a, **_k: True)
        mp.setattr(a, "fenster_pruefen", lambda _s, *_a: None)
        mp.setattr(a, "offene_tickets", lambda _s, _n, _r: {701: {"number": 701, "labels": self.labels}})
        mp.setattr(a, "zu_bauen", lambda _s, _o, **_k: {})
        mp.setattr(a, "_fenster_schliessen", lambda s, *t, **_k: self._schliessen(s, t[2]))
        mp.setattr(a, "_start_nachweisen", lambda _s, *_a: True)
        mp.setattr(a, "_prozess_alter_s", staticmethod(lambda _p: 99_999.0))
        mp.setattr(a, "melden", lambda _s, *t: self.kommentare.append(str(t[-1])))
        mp.setattr(a, "vorfall_notieren", lambda _s, *_t: None)
        mp.setattr(a, "_protokoll_schreiben", lambda _s, *_a, **_k: None)
        for name in ("_hausmeister_lauf", "_wecker_lauf", "klone_nachziehen"):
            mp.setattr(a, name, lambda _s: None)
        mp.setattr(a, "_auslastung_protokollieren", lambda _s, _r: None)
        mp.setattr(speicher, "platz_frei", lambda *_a, **_k: (True, ""))
        mp.setattr(spec_lage, "lage", self._lage)
        mp.setattr(aufpasser, "_argv", lambda pid: self.prozesse[pid][0] if pid in self.prozesse else [])
        mp.setattr(aufpasser, "_prozess_cwd", lambda pid: self.prozesse[pid][1] if pid in self.prozesse else None)
        mp.setattr(aufpasser, "prozess_baum", lambda pid: [pid])
        mp.setattr(aufpasser.werkzeug, "ist_session_pid", lambda _p: False)
        mp.setattr(prozessbaum, "passende", self._passende)
        mp.delenv("TMUX", raising=False)
        mp.setattr(prozessbaum, "beenden", self._beenden)
        mp.setattr(aufpasser, "_crontab", self._crontab)
        mp.setattr(taktgeber, "log_datei", lambda spec: tmp / "takt" / f"{spec}.log")
        (tmp / "takt").mkdir()
        mp.setattr(tmux_aufruf, "sitzung_aufloesen", lambda _r, spec: (f"spec-probe-{spec}", None))
        mp.setattr(wiederaufnahme, "aufseher_starten", self._aufseher_starten)

    @staticmethod
    def klon(tmp: Path, name: str, spec: str = SPEC) -> Path:
        repo = tmp / name
        (repo / ".to-spawn").mkdir(parents=True)
        (repo / ".to-spawn" / "config.json").write_text("{}", encoding="utf-8")
        assert sessions_datei.schreiben(repo, f"wache-{spec}", "11111111-aaaa-4bbb-8ccc-222222222222", repo, 1)
        return repo

    def _tmux(self, *_args: str, **_k: Any) -> str:
        if self.tmux_fehler:
            raise RuntimeError(self.tmux_fehler)
        return ""

    def _fenster(self) -> list[aufpasser.Fenster]:
        pfad = str(self.repo)
        return [aufpasser.Fenster(SITZUNG, SPEC, str(i), n, pfad, 100 + len(n)) for i, n in enumerate(self.fenster)]

    def _info(self, f: aufpasser.Fenster) -> aufpasser.SessionInfo:
        status = "busy" if self.fenster[f.name] else "idle"
        return aufpasser.SessionInfo("sid", self.repo, status, f.pane_pid, mtime=self.jetzt - 3600)

    def _lage(self, repo: Path, spec: int) -> spec_lage.SpecLage:
        self.lage_fragen.append((repo, spec))
        return spec_lage.SpecLage(self.lage, "Probe")  # type: ignore[arg-type]

    def _schliessen(self, selbst: aufpasser.Aufpasser, pid: int) -> str:
        if not selbst.e.trocken:
            del self.fenster[next(f.name for f in self._fenster() if f.pane_pid == pid)]
        return "fenster"

    def _aufseher_starten(self, spec: str, repo: Path, *, sitzung: str, trocken: bool) -> bool:
        gemerkt = sessions_datei.lesen(repo, f"wache-{spec}")
        if not trocken:
            self.starts.append(f"--resume {gemerkt['session_id']}" if gemerkt else "frisch")
            self.fenster[f"wache {spec}"] = True
        return True

    def _beenden(self, pids: list[int], stufen: Any, **_k: Any) -> bool:
        self.signale.append((list(pids), stufen))
        for pid in pids:
            self.prozesse.pop(pid, None)
        return True

    def _passende(self, muster: str, **_k: Any) -> list[tuple[int, str]]:
        zeilen = [(p, " ".join(z[0])) for p, z in self.prozesse.items()]
        return [(p, z) for p, z in zeilen if re.search(muster, z)]

    def _crontab(self, *args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
        if args == ("-",):
            self.crontab = eingabe or ""
        return subprocess.CompletedProcess(args, 0, self.crontab, "")

    def platz(self) -> None:
        """Platznot-Lauf (``platz_schaffen``) statt des normalen Takts."""
        self.jetzt += 300
        e = aufpasser.Einstellungen(zustand=self.zustand, heim=self.heim, jetzt=lambda: self.jetzt)
        aufpasser.Aufpasser(e).platz_schaffen()

    @property
    def aufseher_stand(self) -> dict[str, dict[str, str]]:
        return json.loads((self.zustand / "stand.json").read_text(encoding="utf-8")).get("aufseher", {})

    def lauf(self, *, trocken: bool = False, tmux_socket: str | None = None) -> None:
        self.jetzt += 300
        e = aufpasser.Einstellungen(
            zustand=self.zustand, trocken=trocken, tmux_socket=tmux_socket, heim=self.heim, jetzt=lambda: self.jetzt
        )
        assert aufpasser.Aufpasser(e).lauf() == 0

    def cron_zeile(self, spec: str, repo: Path) -> str:
        return f"{taktgeber.cron_befehl(int(spec), repo, self.tmp / 'x.log')}  {taktgeber.cron_marke(int(spec))}"

    def waise(self, pid: int, repo: Path | None = None, spec: str = SPEC) -> None:
        self.prozesse[pid] = (["python3", "/skill/skripte/wache.py", spec, "--resume", "x"], repo or self.repo)


@pytest.fixture
def welt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Welt:
    return Welt(tmp_path, monkeypatch)


def test_mensch_schliesst_und_startet_erst_bei_arbeit_genau_einmal(welt: Welt) -> None:
    welt.fenster = {f"leitstand {SPEC}": False, f"wache {SPEC}": False}
    welt.lage = "mensch"
    welt.lauf()
    assert welt.fenster == {}
    assert sessions_datei.lesen(welt.repo, f"wache-{SPEC}")
    welt.lauf()
    assert welt.fenster == {} and welt.starts == []

    welt.lage = "arbeit"
    welt.lauf()
    welt.lauf()
    assert welt.starts == ["--resume 11111111-aaaa-4bbb-8ccc-222222222222"]
    assert welt.kommentare == []


def test_mensch_startet_auch_neben_stillem_baufenster_nicht_neu(welt: Welt) -> None:
    welt.fenster = {"bau 701": False, f"wache {SPEC}": False}
    welt.lage = "mensch"
    welt.lauf()
    assert list(welt.fenster) == ["bau 701"]
    gestartet: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(aufpasser.Aufpasser, "fehlendes_fenster", lambda _s, *a: gestartet.append(a[1]))
        welt.lauf()
        welt.lage = "unklar"  # GitHub-Aussetzer ist keine Antwort des Menschen
        welt.lauf()
        assert gestartet == []
        welt.lage = "arbeit"
        welt.lauf()
        assert gestartet == [SPEC]


def test_zu_beendet_aufseher_und_nur_eigene_cron_zeile(welt: Welt) -> None:
    fremd = welt.klon(welt.tmp, "fremd", "800")
    zeilen = ["# Kopf", welt.cron_zeile(SPEC, welt.repo), "0 1 * * * sichern", ""]
    welt.crontab = "\n".join(zeilen)
    welt.fenster = {f"wache {SPEC}": False}
    welt.lage = "zu"
    welt.lauf()
    assert welt.fenster == {}
    assert welt.crontab == "\n".join([zeilen[0], *zeilen[2:]])

    offen = welt.cron_zeile("800", fremd)
    welt.crontab, welt.lage = offen, "arbeit"
    welt.lauf()
    assert welt.crontab == offen and welt.starts == []


def test_cron_zeile_ohne_bekanntes_repo_bleibt(welt: Welt) -> None:
    welt.crontab = welt.cron_zeile(SPEC, welt.tmp / "gibt es nicht")
    vorher = welt.crontab
    welt.lage = "zu"
    welt.lauf()
    assert welt.crontab == vorher and welt.lage_fragen == []


def test_unklar_beendet_nichts(welt: Welt) -> None:
    welt.fenster = {f"wache {SPEC}": False}
    welt.waise(55)
    welt.crontab = vorher = welt.cron_zeile(SPEC, welt.repo)
    welt.lage = "unklar"
    welt.lauf()
    assert list(welt.fenster) == [f"wache {SPEC}"] and welt.signale == [] and welt.crontab == vorher


@pytest.mark.parametrize("arbeitend", ["bau 701", f"wache {SPEC}"])
def test_arbeitendes_fenster_haelt_den_aufseher(welt: Welt, arbeitend: str) -> None:
    welt.fenster = {n: n == arbeitend for n in ("bau 701", f"leitstand {SPEC}", f"wache {SPEC}")}
    welt.lage = "mensch"
    welt.lauf()
    assert len(welt.fenster) == 3
    assert welt.lage_fragen == []  # GitHub erst fragen, wenn alles still ist


def test_prozess_ohne_tmux_wird_nur_bei_sicherem_treffer_beendet(welt: Welt) -> None:
    welt.waise(55)
    welt.waise(56, repo=welt.tmp)  # Ordner ohne to-spawn
    welt.prozesse[57] = (["claude", "-p", f"lies wache.py {SPEC}"], welt.repo)
    welt.prozesse[58] = (["python3", "wache.py", SPEC, "--dry-run"], welt.repo)
    welt.lage = "mensch"
    welt.lauf()
    assert welt.signale == [([55], ((signal.SIGTERM, 5.0),))]
    welt.lage = "arbeit"
    welt.lauf()
    assert len(welt.starts) == 1


def test_arbeitender_prozess_ohne_tmux_bleibt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    welt.waise(55)
    monkeypatch.setattr(aufpasser.werkzeug, "ist_session_pid", lambda _p: True)
    (welt.heim / ".claude" / "sessions" / "55.json").write_text(json.dumps({"status": "busy"}), encoding="utf-8")
    welt.lage = "zu"
    welt.lauf()
    assert welt.signale == []


def test_prozess_bleibt_wenn_tmux_nicht_lesbar(welt: Welt) -> None:
    welt.waise(55)
    welt.lage, welt.tmux_fehler = "zu", "Zeitgrenze überschritten"
    welt.lauf()
    assert welt.signale == []


def test_alte_abgestellte_spec_wird_nicht_geweckt(welt: Welt) -> None:
    welt.lauf()  # nur die Sessions-Datei liegt da
    assert welt.starts == [] and welt.lage_fragen == []

    welt.fenster = {f"wache {SPEC}": False}
    welt.lauf()
    welt.fenster = {}  # von Hand beendet, gleicher Systemstart
    welt.lauf()
    welt.boot = "boot-2"
    welt.lauf()
    assert welt.starts == []


def test_nach_neustart_laeuft_der_aufseher_weiter(welt: Welt) -> None:
    welt.fenster = {f"wache {SPEC}": False}
    welt.lauf()
    welt.fenster, welt.boot = {}, "boot-2"
    welt.lauf()
    assert len(welt.starts) == 1


def test_trocken_aendert_nichts(welt: Welt, capsys: pytest.CaptureFixture[str]) -> None:
    welt.fenster = {f"wache {SPEC}": False}
    welt.crontab = vorher = welt.cron_zeile(SPEC, welt.repo)
    welt.waise(55)
    welt.lage = "zu"
    welt.lauf(trocken=True)
    assert list(welt.fenster) == [f"wache {SPEC}"] and welt.signale == [] and welt.crontab == vorher
    assert not (welt.zustand / "stand.json").exists()
    aus = capsys.readouterr().out
    assert "PID 55" in aus and "Cron-Zeile" in aus


def test_eigener_tmux_socket_greift_nicht_rechnerweit_ein(welt: Welt) -> None:
    welt.crontab = vorher = welt.cron_zeile(SPEC, welt.repo)
    welt.waise(55)
    welt.lage = "zu"
    welt.lauf(tmux_socket="probe")
    assert welt.signale == [] and welt.crontab == vorher


def test_lage_abfragen_je_lauf_begrenzt_und_reihum(welt: Welt) -> None:
    specs = [str(n) for n in range(801, 813)]
    welt.crontab = "\n".join(welt.cron_zeile(s, welt.klon(welt.tmp, f"k{s}", s)) for s in specs)
    for lauf in range(1, 4):
        welt.lauf()
        assert len(welt.lage_fragen) <= lauf * aufpasser.LAGE_JE_LAUF
    assert {str(s) for _, s in welt.lage_fragen} == set(specs)


def test_cron_repo_liest_pfad_mit_leerzeichen(welt: Welt) -> None:
    repo = welt.tmp / "mit leer"
    welt.crontab = welt.cron_zeile(SPEC, repo)
    assert shlex.quote(str(repo)) in welt.crontab
    assert taktgeber.cron_repo(int(SPEC)) == repo
    assert taktgeber.cron_repo(1) is None


def test_jede_antwort_des_menschen_weckt_auch_die_dritte(welt: Welt) -> None:
    """Gewolltes Schließen ist kein Absturz: es zählt nicht gegen die Start-Obergrenze."""
    welt.fenster = {f"wache {SPEC}": False}
    for runde in range(1, aufpasser.START_MAX + 3):
        welt.lage = "mensch"
        welt.lauf()
        assert welt.fenster == {}
        welt.lage = "arbeit"
        welt.lauf()
        assert len(welt.starts) == runde
        welt.fenster[f"wache {SPEC}"] = False  # Antwort bearbeitet, wieder still
    assert welt.kommentare == []


def test_absturz_schleife_bleibt_begrenzt(welt: Welt) -> None:
    welt.fenster = {f"wache {SPEC}": False}
    welt.lage = "mensch"
    welt.lauf()
    welt.lage = "arbeit"
    for _ in range(aufpasser.START_MAX + 2):
        welt.lauf()
        welt.fenster = {}  # Fenster stirbt sofort wieder
    assert len(welt.starts) == aufpasser.START_MAX
    assert any("startet nicht" in k for k in welt.kommentare)


def test_wartende_spec_wird_nach_neustart_erst_durch_antwort_geweckt(welt: Welt) -> None:
    """Rechner-Neustart, Spec wartet: der Eintrag „lief“ vom alten Systemstart muss bis zur Antwort halten."""
    welt.fenster = {f"wache {SPEC}": True}
    welt.lauf()
    welt.fenster, welt.boot, welt.lage = {}, "boot-2", "mensch"
    welt.lauf()
    welt.lauf()
    assert welt.starts == []
    assert [(v["grund"], v["boot"]) for v in welt.aufseher_stand.values()] == [("lief", "boot-1")]
    welt.lage = "arbeit"
    welt.lauf()
    welt.lauf()
    assert welt.starts == ["--resume 11111111-aaaa-4bbb-8ccc-222222222222"]


@pytest.mark.parametrize("meldung", ["error connecting to /tmp/tmux-1/default (x)", "no server running on /tmp/x"])
@pytest.mark.parametrize("tmux_lebt", [True, False])
def test_unerreichbarer_tmux_server_macht_keine_waisen(welt: Welt, meldung: str, tmux_lebt: bool) -> None:
    welt.waise(55)
    if tmux_lebt:
        welt.prozesse[60] = (["/usr/bin/tmux", "new-session", "-d"], welt.tmp)
    welt.lage, welt.tmux_fehler = "zu", meldung
    welt.lauf()
    assert [pids for pids, _ in welt.signale] == ([] if tmux_lebt else [[55]])


def test_lauf_innerhalb_von_tmux_macht_keine_waisen(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Prozess-Suche lässt eigene Vorfahren aus — der tmux-Server über uns wäre sonst unsichtbar."""
    monkeypatch.setenv("TMUX", "/tmp/tmux-1/default,60,0")
    welt.waise(55)
    welt.lage, welt.tmux_fehler = "zu", "error connecting to /tmp/tmux-1/default (x)"
    welt.lauf()
    assert welt.signale == []


@pytest.mark.parametrize(("lage", "zu"), [("arbeit", False), ("unklar", False), ("mensch", True), ("zu", True)])
def test_platznot_folgt_der_spec_lage(welt: Welt, lage: str, zu: bool) -> None:
    """Nur Abnahme-Tickets offen genügt nicht: z. B. eine unbearbeitete Antwort ist Arbeit."""
    welt.labels = [{"name": "checkpoint:human"}]
    welt.fenster = {f"leitstand {SPEC}": False, f"wache {SPEC}": False}
    welt.lage = lage
    welt.platz()
    assert welt.fenster == ({} if zu else {f"leitstand {SPEC}": False, f"wache {SPEC}": False})
    assert [v["grund"] for v in welt.aufseher_stand.values()] == (["mensch"] if lage == "mensch" else [])


def test_platznot_fragt_github_erst_wenn_alles_still_ist(welt: Welt) -> None:
    welt.fenster = {"bau 701": True, f"wache {SPEC}": False}
    welt.lage = "mensch"
    welt.platz()
    assert len(welt.fenster) == 2 and welt.lage_fragen == []
