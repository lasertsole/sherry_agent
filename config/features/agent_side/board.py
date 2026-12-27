"""Persistent board task queue configuration."""

from typing import TypedDict


class BoardConfig(TypedDict):
    """Board queue dispatch/claim settings."""

    #: How long an un-spawned claim stays valid before sweeper reclaim.
    claim_ttl_seconds: int


BOARD: BoardConfig = {
    "claim_ttl_seconds": 1800,
}
