"""Side-process super-agent orchestrator for Sherry.

This package is the Python port of the research prototype's ``src/`` tree. It
owns its own SQLite state and talks to Sherry only through narrow seams.

Status: dormant by default. ``superagent.enabled`` is off; no server supervisor
starts the side process and the Sherry-to-superagent event hook is not wired.
The ``/internal/superagent/*`` routes are live for manual or loopback callers.
"""
