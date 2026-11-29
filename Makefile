# MWRC core build
#
#   make            rebuild client/MWRCClient.lua from client/lua/*.lua + client/Main.lua
#   make check      exit 1 if the bundle is stale (what CI runs)
#   make test       Lua suites + Python suite (under .venv; override with PYTHON=...)
#   make syntax     luac5.1 -p over every Lua source in the tree
#   make clean      remove only the generated bundle (it is tracked, so this
#                   leaves the tree dirty on purpose - use git checkout to restore)

# `uv sync` installs the dependencies -- and `mwrc` itself -- into .venv, and two
# integration tests shell out to `[sys.executable, "-m", "mwrc.cli"]`. Under a
# `python3` that cannot see that environment the child fails and both go red, so
# default PYTHON to the project interpreter, the one `uv run pytest` uses. The
# override stays available: `make test PYTHON=python3` runs the old way.
PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; \
                  else echo "warning: no .venv/bin/python, falling back to python3 -- run 'uv sync' first" >&2; \
                       echo python3; fi)
LUA_SOURCES := $(wildcard client/lua/*.lua) client/Main.lua
LUA_FILES := $(wildcard client/lua/*.lua) client/Main.lua tests/lua/*.lua

.PHONY: all build check test python-test syntax clean

all: build

build: client/MWRCClient.lua

client/MWRCClient.lua: $(LUA_SOURCES) tools/build_client.py
	$(PYTHON) tools/build_client.py

check:
	$(PYTHON) tools/build_client.py --check

syntax:
	@for f in $(LUA_FILES); do luac5.1 -p "$$f" || exit 1; done
	@echo "luac5.1 -p: all Lua sources parse"

test: syntax
	luajit tests/lua/run.lua
	$(PYTHON) -m pytest -q

python-test:
	$(PYTHON) -m pytest -q

clean:
	rm -f client/MWRCClient.lua
