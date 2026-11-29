from __future__ import annotations

import pytest

from mwrc.depresolver import (
    CircularDependencyError,
    MissingDependencyError,
    resolve_load_order,
)


def test_independent_plugins_keep_insertion_order() -> None:
    assert resolve_load_order({"a": [], "b": [], "c": []}) == ["a", "b", "c"]


def test_a_dependency_loads_first() -> None:
    order = resolve_load_order({"leaf": ["mid"], "mid": ["root"], "root": []})
    assert order.index("root") < order.index("mid") < order.index("leaf")


def test_diamond_dependency() -> None:
    order = resolve_load_order(
        {"top": ["left", "right"], "left": ["base"], "right": ["base"], "base": []}
    )
    assert order[0] == "base"
    assert order[-1] == "top"


def test_missing_dependency_is_refused() -> None:
    with pytest.raises(MissingDependencyError) as raised:
        resolve_load_order({"a": ["ghost"]})
    assert "ghost" in str(raised.value)


def test_self_dependency_is_refused() -> None:
    with pytest.raises(MissingDependencyError):
        resolve_load_order({"a": ["a"]})


def test_cycle_is_reported_with_the_names() -> None:
    with pytest.raises(CircularDependencyError) as raised:
        resolve_load_order({"a": ["b"], "b": ["c"], "c": ["a"]})
    text = str(raised.value)
    assert "a" in text and "b" in text and "c" in text


def test_kahn_algorithm_shape_is_preserved() -> None:
    plugins = {"z": [], "y": ["z"], "x": ["y"]}
    assert resolve_load_order(plugins) == ["z", "y", "x"]
