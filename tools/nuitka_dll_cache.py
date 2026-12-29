"""Nuitka plugin: read the imports of each Windows DLL once.

Nuitka parses every library again for every library that uses it. With Qt that is
hundreds of times the same few files, and most of an hour.
"""

from functools import lru_cache

import nuitka.freezer.DllDependenciesWin32PEFile as scanner
from nuitka.plugins.PluginBase import NuitkaPluginBase


scanner.getPEFileUsedDllNames = lru_cache(maxsize=None)(scanner.getPEFileUsedDllNames)


class SceneDllCachePlugin(NuitkaPluginBase):
    plugin_name = "scene-dll-cache"
    plugin_desc = "Remember the imports of each DLL."

    @staticmethod
    def isAlwaysEnabled():
        return True
