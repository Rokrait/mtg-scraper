"""The short name a wants/links list gets in plans, cart fills and history."""

from __future__ import annotations

from pathlib import Path


def list_name(path: str | Path) -> str:
    """``export/new3.csv`` -> ``new3``; ``export/051126/new.json`` -> ``051126-new``.

    A list in a dated folder (a name starting with a digit, like the ``DDMMYY``
    folder ``just wants`` fills) is prefixed with it, so ``051126/new.json`` and
    ``061126/new.json`` never share a plan or cart-fill name.  Every other list
    is named after its file, as before.  ``Makefile`` (``NAME``) uses the same rule.
    """
    path = Path(path)
    folder = path.parent.name
    return f"{folder}-{path.stem}" if folder[:1].isdigit() else path.stem
