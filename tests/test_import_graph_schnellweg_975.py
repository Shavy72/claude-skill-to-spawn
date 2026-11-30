"""#975: Schnellweg des Import-Graphen liefert exakt dieselben Import-Anweisungen wie der volle AST-Parse.

Der Schnellweg parst nur Import-Zeilen (Windows-Runner rissen mit vollem Parse die 5-s-Grenze aus #580).
Diese Tests sichern, dass dabei kein Import verloren geht und keiner aus Strings dazukommt.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from to_spawn.pruef import import_graph

WURZEL = Path(__file__).resolve().parents[1]


def _voll(quelle: str) -> list[str]:
    return sorted(ast.dump(k) for k in import_graph._import_anweisungen(ast.parse(quelle)))


def _schnell(quelle: str) -> list[str]:
    return sorted(ast.dump(k) for k in import_graph._import_anweisungen(import_graph._import_baum(quelle, "x.py")))


@pytest.mark.parametrize(
    "quelle",
    [
        "import os\nfrom a.b import c as d\n",
        "from . import x\nfrom ..paket.mod import (\n    eins,\n    zwei,  # Kommentar\n)\n",
        "def f():\n    if True:\n        import tief\n    try:\n        from x import y\n    except ImportError:\n        pass\n",
        "import a, \\\n    b\n",
        "x = 1; import versteckt\n",
        "if True: import inline\n",
        "from \\\n  fortgesetzt import name\n",
        'TEXT = """\nimport nur_im_string\nfrom auch import nicht\n"""\nimport echt\n',
        "TEXT = '''\nimport nur_im_string\n'''\n",
        "# import kommentar\nimportlib_x = 1\nimport_ok = 2\n",
        "def f():\n    '''Doku.'''\n    import innen\n",
    ],
)
def test_schnellweg_gleich_vollem_parse(quelle: str) -> None:
    assert _schnell(quelle) == _voll(quelle)


def test_schnellweg_gleich_vollem_parse_auf_allen_repo_dateien() -> None:
    abweichend: list[str] = []
    for pfad in import_graph._py_dateien(WURZEL):
        quelle = (WURZEL / pfad).read_text(encoding="utf-8", errors="replace")
        try:
            erwartet = _voll(quelle)
        except SyntaxError:
            continue
        if _schnell(quelle) != erwartet:
            abweichend.append(pfad)
    assert abweichend == []
