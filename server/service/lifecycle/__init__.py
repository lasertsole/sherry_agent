"""Background lifecycle services: the heartbeat loop and automatic turns.

Kept as explicit submodules rather than package-level re-exports: ``auto_turn``
imports back from :mod:`server.service`, so eagerly importing it here would
create an import cycle at package init. Import the submodule you need
(``server.service.lifecycle.heartbeat`` etc.).
"""
