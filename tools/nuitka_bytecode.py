"""Nuitka plugin: keep yt-dlp's site modules as bytecode.

There are about two thousand of them. Compiling each one to C takes far longer
than everything else together and does not make a download any faster.
"""

from nuitka.plugins.PluginBase import NuitkaPluginBase


class SceneBytecodePlugin(NuitkaPluginBase):
    plugin_name = "scene-bytecode"
    plugin_desc = "Keep yt-dlp's extractors as bytecode."

    @staticmethod
    def isAlwaysEnabled():
        return True

    def decideCompilation(self, module_name):
        return "bytecode" if module_name.hasNamespace("yt_dlp.extractor") else None
