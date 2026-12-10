"""Long-term memory services: entry CRUD plus the legacy full-file API.

``entries`` owns the per-entry store (add / edit / archive / restore) and the
``GET/PUT /memory`` compatibility rendering; ``files`` is the thin legacy
re-export the HTTP layer imports.
"""

from .files import read_memory_files as read_memory_files, write_memory_files as write_memory_files

__all__ = ["read_memory_files", "write_memory_files"]
