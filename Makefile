.PHONY: help test test-all site serve clean reporters

help:
	@echo "make test        run the suite on a bare install"
	@echo "make test-all    run the suite with the optional integrations"
	@echo "make site        build the wheel the browser build loads"
	@echo "make serve       build, then serve the site on :8000"
	@echo "make reporters   refresh the vendored reporter table"

test:
	python -m pytest tests/ -q

test-all:
	python -m pytest tests/ -q
	@python -c "from lawcitebuster.integrations import status; print('integrations:', status())"

# The site runs the package as a wheel inside Pyodide, so the wheel has to be
# rebuilt from source or the page ships checks that no longer match the code.
site:
	rm -f site/vendor/*.whl
	python -m build --wheel --outdir site/vendor
	@python -c "\
import glob, os, re, pathlib;\
w = os.path.basename(glob.glob('site/vendor/*.whl')[0]);\
[ (lambda p, pre: p.write_text(re.sub(r'var WHEEL = \"[^\"]+\";', f'var WHEEL = \"{pre}{w}\";', p.read_text())))(pathlib.Path(f), pre) for f, pre in (('site/app.js','vendor/'), ('site/addin/taskpane.js','../vendor/')) ];\
print('site and add-in now load', w)"

serve: site
	@echo "http://localhost:8000  (the page must be served, not opened as a file)"
	cd site && python -m http.server 8000

reporters:
	rm -rf /tmp/reporters-db
	git clone --depth 1 https://github.com/freelawproject/reporters-db /tmp/reporters-db
	python tools/import_reporters.py /tmp/reporters-db lawcitebuster/data/reporters.json

clean:
	rm -rf build dist *.egg-info .pytest_cache site/vendor/*.whl
	find . -name __pycache__ -type d -exec rm -rf {} +
