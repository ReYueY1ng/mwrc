from __future__ import annotations

from collections import deque

from loguru import logger


class CircularDependencyError(Exception):
    pass


class MissingDependencyError(Exception):
    pass


def resolve_load_order(plugins: dict[str, list[str]]) -> list[str]:
    # Build adjacency: for each plugin, track which plugins depend on it (reverse edges)
    # and compute in-degree (number of unresolved dependencies) per plugin.
    in_degree = {}
    dependents = {}

    for name, deps in plugins.items():
        in_degree.setdefault(name, 0)
        dependents.setdefault(name, [])
        for dep in deps:
            if dep not in plugins:
                raise MissingDependencyError(
                    f"Plugin '{name}' depends on '{dep}', but '{dep}' is not in the plugin list"
                )
            if dep == name:
                raise MissingDependencyError(f"Plugin '{name}' depends on itself")
            # dep must load before name — edge: dep -> name
            in_degree[name] += 1
            dependents.setdefault(dep, []).append(name)

    # Kahn's algorithm
    queue = deque(name for name, deg in in_degree.items() if deg == 0)
    order = []

    while queue:
        current = queue.popleft()
        order.append(current)
        for dependent in dependents.get(current, []):
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                queue.append(dependent)

    if len(order) != len(plugins):
        missing = [name for name, deg in in_degree.items() if deg > 0]
        raise CircularDependencyError(
            f"Circular dependency detected involving: {', '.join(sorted(missing))}"
        )

    logger.debug("Plugin load order: {}", order)
    return order
