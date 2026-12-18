CONFIG ?= baseline
CONCURRENCY ?= 1
export CONFIG
export GIT_SHA := $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
DC = docker compose
JOB = $(DC) run --rm --no-deps job python -m
.PHONY: env check up health seed smoke models stop-models down test dev eval load release-check rebuild-memory cli
env:
	@python3 tools/env.py
	@mkdir -p results
check: env
	python3 tools/validate_data.py
	$(DC) config --quiet
	$(DC) -f compose.yaml -f compose.experiment.yaml config --quiet
models:
	bash tools/local_models.sh up
stop-models:
	bash tools/local_models.sh down
up: env
	$(DC) build init
	$(DC) up -d --wait --wait-timeout 120
health:
	$(JOB) nimbus.health
seed:
	$(JOB) nimbus.seed
rebuild-memory:
	$(JOB) nimbus.seed memory
cli:
	$(DC) run --rm --no-deps client $(ARGS)
smoke:
	$(JOB) nimbus.health smoke
down:
	$(DC) down
release-check: test
test dev eval load: check
	python3 tools/run.py $@ $(CONFIG) $(CONCURRENCY)
