import subprocess
from pathlib import Path

import pytest

from mtg.deck.list_name import list_name

ROOT = Path(__file__).resolve().parent.parent
CASES = [
    ("export/new3.csv", "new3"),
    ("new3.csv", "new3"),
    ("./new3.csv", "new3"),
    ("export/051126/new.json", "051126-new"),
    ("export/061126/new.json", "061126-new"),
    ("/abs/export/new.txt", "new"),
    ("lists/mine/new.csv", "new"),
    ("/tmp/pytest-of-node/test_x0/new3.csv", "new3"),
]


@pytest.mark.parametrize(("path", "name"), CASES)
def test_list_name(path, name):
    assert list_name(path) == name


@pytest.mark.parametrize(("path", "name"), CASES)
def test_makefile_names_lists_the_same_way(path, name):
    # BSD make (macOS) has no --eval, so feed a temporary makefile that includes
    # the real one and adds the print target.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    out = subprocess.run(
        ["make", "-s", "-f", "-", "print-name", f"LIST={path}"],
        cwd=ROOT, input=f"{makefile}\nprint-name:\n\t@echo $(NAME)\n",
        capture_output=True, text=True, check=True).stdout.strip().splitlines()
    assert out[-1] == name
