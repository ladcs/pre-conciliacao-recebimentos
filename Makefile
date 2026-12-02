PYTHON ?= python3
VENV = .venv

.PHONY: setup run test

setup:  ## cria o ambiente virtual e instala o pytest (única dependência, só para testes)
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install -q -r requirements-dev.txt

run:    ## roda a conciliação (só biblioteca padrão, não precisa do setup)
	$(PYTHON) -m conciliacao

test:   ## roda os testes
	$(VENV)/bin/python -m pytest
