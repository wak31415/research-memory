"""Backwards-compatible re-export point (mem spec §12): ``ZoteroWebClient``
lives in ``mem_zotero.web``, ``LocalZotero`` in ``mem_zotero.local``. Import
from here, or directly from the submodules -- both are supported.
"""
from mem_zotero.local import LocalZotero
from mem_zotero.web import ZoteroWebClient

__all__ = ["LocalZotero", "ZoteroWebClient"]
