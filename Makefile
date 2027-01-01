# tg-viewer — Telegram data extraction toolkit
#
# Thin wrapper around ./tg-viewer plus dev shortcuts (tests, typecheck, codegen).
# Override variables on the command line, e.g.:
#   make decrypt DATA=./tg_2026-05-22_00-28-56
#   make webui
#   make webui  DATA=./tg_2026-05-22_00-28-56/parsed_data ACCOUNT=tehacepol
#   make full   PORT=5050

SHELL := /bin/bash

DATA     ?=
ACCOUNT  ?=
PORT     ?=
HOST     ?=
DEVICE_KEY ?=
PASSWORD_FILE ?=
REDACT   ?=
OLD      ?=
NEW      ?=
DEST     ?=
INTERVAL ?=
VAULT    ?=
SRC      ?=

# Import target: Telegram macOS group container holding the live decryption key,
# and the staging dir the copied account-* gets symlinked into. The guard in the
# recipe compares directories by their identity, not by the spelling of the path:
# on a case-insensitive volume another letter case names the same directory.
TG_CONTAINER ?= $(HOME)/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore
IMPORT_DEST  ?= tg_imported
# Positional path: `make import /path/to/account-<id>` (falls back to SRC=/path).
IMPORT_SRC   := $(or $(strip $(filter-out import,$(MAKECMDGOALS))),$(SRC))

TG      := ./tg-viewer
TG_REDACT_OPT := $(if $(REDACT),--redact)
TG_OPTS := $(if $(ACCOUNT),--account '$(ACCOUNT)') $(if $(PORT),--port '$(PORT)') $(if $(HOST),--host '$(HOST)') \
           $(TG_REDACT_OPT)

# Do not let Make re-export command-line secrets through MAKEFLAGS.
override MAKEOVERRIDES :=
unexport DEVICE_KEY PASSWORD_FILE TG_DEVICE_KEY _TG_MAKE_DEVICE_KEY _TG_MAKE_PASSWORD_FILE

# Read literal values into the recipe shell, not recipe text (including with make -n).
# Remove them from the environment before running any child process.
TG_KEY_TARGETS := decrypt parse full import daemon install-launchd
$(TG_KEY_TARGETS): export _TG_MAKE_DEVICE_KEY := $(value DEVICE_KEY)
$(TG_KEY_TARGETS): export _TG_MAKE_PASSWORD_FILE := $(value PASSWORD_FILE)
TG_LOAD_KEY_OPTS = key_opts=(); \
    if [ -n "$$_TG_MAKE_DEVICE_KEY" ]; then key_opts+=(--device-key "$$_TG_MAKE_DEVICE_KEY"); fi; \
    if [ -n "$$_TG_MAKE_PASSWORD_FILE" ]; then key_opts+=(--password-file "$$_TG_MAKE_PASSWORD_FILE"); fi; \
    unset _TG_MAKE_DEVICE_KEY _TG_MAKE_PASSWORD_FILE;

.DEFAULT_GOAL := help

.PHONY: help setup backup decrypt parse webui dev full import clean \
        ghosts daemon watcher install-launchd uninstall-launchd launchd-status \
        test typecheck codegen web-install web-build web-dev

help:  ## Show this help
	@awk 'BEGIN {FS = ":.*?## "; printf "Targets:\n"} /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo ""
	@echo "Variables:"
	@echo "  DATA, ACCOUNT, PORT, HOST    pipeline wrappers (e.g. make webui DATA=./tg_*/parsed_data)"
	@echo "  DEVICE_KEY                   key for v2 envelopes (prefer file:PATH, also works with import)"
	@echo "  PASSWORD_FILE                file with the exact local passcode (same targets as DEVICE_KEY)"
	@echo "  REDACT=1                     mask ids, keys and paths in the output of the key targets"
	@echo "  OLD, NEW                     ghosts diff snapshots (optional — auto-picks 2 newest)"
	@echo "  DEST, INTERVAL               daemon dest dir + poll seconds (default ./tg_continuous, 300)"
	@echo "  VAULT                        watcher content-addressed vault dir (default ./tg_vault)"
	@echo "  SRC, IMPORT_DEST             import a copied account-* dir (make import /path; staging ./tg_imported)"
	@echo "                               for paths with spaces or a leading '-', use the SRC= form:"
	@echo "                                 make import SRC='/path/with spaces/account-123'"

# ── tg-viewer wrappers ────────────────────────────────────────────────

setup:  ## Install Python + frontend dependencies
	$(TG) setup

backup:  ## Create Telegram backup (DATA=./dest optional)
	$(TG) backup '$(DATA)'

decrypt:  ## Decrypt databases (DATA=./tg_.../ required)
	@[ -n "$(DATA)" ] || { echo "DATA=./tg_.../ required" >&2; exit 2; }
	@$(TG_LOAD_KEY_OPTS) $(TG) decrypt '$(DATA)' $(TG_OPTS) "$${key_opts[@]}"

parse:  ## Parse Postbox binary (DATA=./tg_.../ required)
	@[ -n "$(DATA)" ] || { echo "DATA=./tg_.../ required" >&2; exit 2; }
	@$(TG_LOAD_KEY_OPTS) $(TG) parse '$(DATA)' $(TG_OPTS) "$${key_opts[@]}"

# DATA is a path, never a launcher flag such as --run.
webui: export DATA := $(value DATA)
webui:  ## Start web UI without a pipeline run (optional DATA=./tg_.../parsed_data)
	@[[ "$$DATA" != -* ]] || DATA="./$$DATA"; \
	$(TG) webui $${DATA:+"$$DATA"} $(TG_OPTS)

dev:  ## FastAPI + Vite HMR dev stack (DATA=./tg_.../parsed_data required)
	@[ -n "$(DATA)" ] || { echo "DATA=./tg_.../parsed_data required" >&2; exit 2; }
	@$(TG) dev '$(DATA)' $(TG_OPTS)

full:  ## Full pipeline: backup → decrypt → parse → webui
	@$(TG_LOAD_KEY_OPTS) $(TG) full '$(DATA)' $(TG_OPTS) "$${key_opts[@]}"

import:  ## Import an already-copied account-* dir + reuse live key, then serve (make import /path/to/account-<id>; use SRC='…' for paths with spaces or leading '-')
	@$(TG_LOAD_KEY_OPTS) \
	src="$(IMPORT_SRC)"; \
	if [ -z "$$src" ]; then echo "usage: make import /path/to/account-<id>   (or SRC=/path)" >&2; \
	  echo "       for paths with spaces or a leading '-', use the SRC= form:" >&2; \
	  echo "         make import SRC='/path/with spaces/account-123'" >&2; exit 2; fi; \
	if [ ! -d "$$src" ]; then echo "not a directory: $$src" >&2; exit 2; fi; \
	key=""; \
	for f in "$(TG_CONTAINER)/.tempkeyEncrypted.v2" "$(TG_CONTAINER)/.tempkeyEncrypted"; do \
	  if [ -z "$$key" ] && [ -f "$$f" ]; then key="$$f"; fi; done; \
	if [ -z "$$key" ]; then echo "live key not found: $(TG_CONTAINER)/.tempkeyEncrypted{,.v2}" >&2; echo "(is Telegram installed for this user?)" >&2; exit 2; fi; \
	live_id=$$(stat -L -f "%d:%i" "$(TG_CONTAINER)") || exit 2; \
	case ",$(IMPORT_DEST)," in *..*) echo "refusing: IMPORT_DEST must not contain '..'" >&2; exit 2 ;; esac; \
	dest="$(IMPORT_DEST)"; case "$$dest" in /*) ;; *) dest="$$(cd "$(CURDIR)" && pwd -P)/$$dest" ;; esac; \
	probe="$$dest"; \
	while [ ! -e "$$probe" ]; do parent=$$(dirname "$$probe"); [ "$$parent" != "$$probe" ] || break; probe="$$parent"; done; \
	if [ -e "$$probe" ]; then probe=$$(cd -P "$$probe" && pwd -P) || exit 2; fi; \
	inside=0; \
	while [ "$$probe" != "/" ]; do \
	  probe_id=$$(stat -L -f "%d:%i" "$$probe") || exit 2; \
	  [ "$$probe_id" = "$$live_id" ] && { inside=1; break; }; \
	  probe=$$(dirname "$$probe"); \
	done; \
	if [ "$$inside" = 1 ]; then \
	  echo "refusing: IMPORT_DEST ($(IMPORT_DEST)) is inside the live Telegram container" >&2; \
	  echo "staging replaces the staged key envelope, and there it would destroy the only copy" >&2; \
	  exit 2; \
	fi; \
	mkdir -p "$(IMPORT_DEST)"; \
	staged_key="$(IMPORT_DEST)/$$(basename "$$key")"; \
	staging=$$(mktemp "$(IMPORT_DEST)/.staged-key.XXXXXX") || { echo "cannot create a staging file in IMPORT_DEST" >&2; exit 2; }; \
	if ! cp "$$key" "$$staging"; then \
	  rm -f "$$staging"; echo "cannot copy the live key envelope into the stage" >&2; exit 2; \
	fi; \
	if ! cmp -s "$$key" "$$staging"; then \
	  rm -f "$$staging"; echo "staged key envelope does not match the live one" >&2; exit 2; \
	fi; \
	if ! mv -f "$$staging" "$$staged_key"; then \
	  rm -f "$$staging"; echo "cannot publish the staged key envelope" >&2; exit 2; \
	fi; \
	other=.tempkeyEncrypted.v2; [ "$$(basename "$$key")" = .tempkeyEncrypted.v2 ] && other=.tempkeyEncrypted; \
	if ! rm -f "$(IMPORT_DEST)/$$other"; then echo "cannot remove the stale $$other from the stage" >&2; exit 2; fi; \
	cp "$(TG_CONTAINER)/accounts-shared-data" "$(IMPORT_DEST)/accounts-shared-data" 2>/dev/null || true; \
	case "$$(basename "$$src")" in \
	  account-*) ln -sfn "$$src" "$(IMPORT_DEST)/$$(basename "$$src")" ;; \
	  *) found=0; for a in "$$src"/account-*; do [ -d "$$a" ] || continue; ln -sfn "$$a" "$(IMPORT_DEST)/$$(basename "$$a")"; found=1; done; \
	     if [ "$$found" = 0 ]; then echo "no account-* dir at or under: $$src" >&2; exit 2; fi ;; \
	esac; \
	echo "Staged into $(IMPORT_DEST)/ — running decrypt → parse → webui"; \
	$(TG) decrypt "$(IMPORT_DEST)" $(TG_OPTS) "$${key_opts[@]}" && \
	$(TG) parse   "$(IMPORT_DEST)" $(TG_OPTS) "$${key_opts[@]}" && \
	$(TG) webui   "$(IMPORT_DEST)/parsed_data" $(TG_OPTS)

clean:  ## Remove all backup, decrypted, and parsed data
	$(TG) clean

# ── 24/7 capture + launchd ────────────────────────────────────────────

ghosts:  ## Diff two parsed_data snapshots (OLD=… NEW=…; auto-pick newest two if unset)
	$(TG) ghosts $(OLD) $(NEW)

daemon:  ## Periodic backup→decrypt→parse loop (DEST=./tg_continuous INTERVAL=300)
	@$(TG_LOAD_KEY_OPTS) $(TG) daemon $(DEST) $(INTERVAL) "$${key_opts[@]}" $(TG_REDACT_OPT)

watcher:  ## FSEvents watcher → content-addressed vault (VAULT=./tg_vault)
	$(TG) watcher $(VAULT)

install-launchd:  ## Install daemon + watcher as launchd agents (auto-start at login)
	@$(TG_LOAD_KEY_OPTS) $(TG) install-launchd "$${key_opts[@]}" $(TG_REDACT_OPT)

uninstall-launchd:  ## Remove the launchd agents
	$(TG) uninstall-launchd

launchd-status:  ## Show state of both launchd agents
	$(TG) launchd-status

# ── Development ───────────────────────────────────────────────────────

test:  ## Run backend pytest suite
	pytest

typecheck:  ## Frontend type check (svelte-check)
	cd apps/web && bun run typecheck

codegen:  ## Regenerate TypeScript types from committed openapi.json
	cd apps/web && bun run codegen

web-install:  ## Install frontend dependencies (apps/web)
	cd apps/web && bun install

web-build:  ## Build frontend production bundle → apps/web/dist
	cd apps/web && bun run build

web-dev:  ## Frontend dev server only (no API; use `make dev` for full stack)
	cd apps/web && bun run dev

# `make import /path/to/account-<id>` parses the path as a phantom goal. Swallow
# it as a no-op — but ONLY while `import` runs, so typos in other targets still
# error normally.
#
# Limitations of the positional form (it reads $(MAKECMDGOALS)):
#   - a misspelled sibling target alongside `import` is silently swallowed here
#     instead of erroring;
#   - paths with spaces are split into multiple goals, and a path with a leading
#     '-' is mis-read as a flag.
# For any path with spaces or a leading '-', use the explicit SRC= form instead:
#     make import SRC='/path/with spaces/account-123'
ifneq (,$(filter import,$(MAKECMDGOALS)))
%:
	@:
endif
