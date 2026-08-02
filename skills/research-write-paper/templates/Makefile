LATEXMK = latexmk -pdf -interaction=nonstopmode -halt-on-error

.PHONY: all figures tables clean distclean

all: figures tables main.pdf

main.pdf: main.tex $(wildcard sections/*.tex) refs.bib $(wildcard figures/*) $(wildcard tables/*)
	$(LATEXMK) main.tex

# Regenerate every figure/table from data/ — never hand-edit files under
# figures/ or tables/ directly.
figures:
	python scripts/make_figures.py

tables:
	python scripts/make_tables.py

clean:
	$(LATEXMK) -C

distclean: clean
	rm -f figures/*.pdf figures/*.png tables/*.tex
