# MWRC core build
#
#   make            rebuild client/MWRCClient.lua from client/lua/*.lua + client/Main.lua
#   make check      exit 1 if the bundle is stale (what CI runs)
#   make test       Lua suites + Python suite
#   make syntax     luac5.1 -p over every Lua source in the tree
#   make clean      remove only the generated bundle (it is tracked, so this
#                   leaves the tree dirty on purpose - use git checkout to restore)

PYTHON ?= python3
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
