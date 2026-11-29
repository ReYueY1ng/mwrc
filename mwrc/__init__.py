__version__ = "2.0.0"

__all__ = [
    "AppConfig",
    "AppContext",
    "AppPaths",
    "BasePlugin",
    "__version__",
    "get_context",
    "init_context",
]

from mwrc.config import AppConfig
from mwrc.context import AppContext, get_context, init_context
from mwrc.paths import AppPaths
from mwrc.pluginmgr import BasePlugin
