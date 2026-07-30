"""Generate every figure in figures/ from exported experiment data.

Hard rule: no pasted images, no hand-tuned numbers. One function per figure,
each naming the mem experiment id(s) its data came from — that mapping is
what makes "new results landed, regenerate the paper" a single command:

    make figures

Figures read from data/ (see data/README.md), not from mem directly, so a
build never silently blocks on mem being reachable. Re-export data/ from mem
first when results have changed.
"""
from __future__ import annotations

from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
FIGURES = Path(__file__).resolve().parent.parent / "figures"


def figure_example() -> None:
    """Reads: data/<mem experiment id>.json. Writes: figures/example.pdf."""
    # TODO: import matplotlib.pyplot (or your plotting library), load the
    # exported experiment data, plot, save to FIGURES.
    raise NotImplementedError


def main() -> None:
    FIGURES.mkdir(exist_ok=True)
    figure_example()


if __name__ == "__main__":
    main()
