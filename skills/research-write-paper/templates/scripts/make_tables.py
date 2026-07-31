"""Generate every table in tables/ from exported experiment data.

Hard rule: no hand-typed numbers. One function per table, each naming the mem
experiment id(s) its data came from, writing a `.tex` fragment that
sections/*.tex pulls in with \\input{}. See scripts/make_figures.py for the
same convention applied to figures.
"""
from __future__ import annotations

from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
TABLES = Path(__file__).resolve().parent.parent / "tables"


def table_example() -> None:
    """Reads: data/<mem experiment id>.json. Writes: tables/example.tex."""
    # TODO: load the exported experiment data, format as a LaTeX table, save to TABLES.
    raise NotImplementedError


def main() -> None:
    TABLES.mkdir(exist_ok=True)
    table_example()


if __name__ == "__main__":
    main()
