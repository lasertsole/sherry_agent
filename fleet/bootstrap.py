"""First-boot Ingress administrator seeding.

Runs from ``python -m fleet serve`` ONLY (never in ``FleetStore.init()``): a
fresh deployment gets one administrator and one cell so the login page is
usable out of the box, while existing installations and every unit test keep
their own account set untouched.
"""

from __future__ import annotations

from loguru import logger

from .manager import FleetError, FleetManager
from .store import FleetStore

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "Sherry@2026"
DEFAULT_ADMIN_TENANT = "admin"


async def bootstrap_default_admin(store: FleetStore, manager: FleetManager) -> bool:
    """Seed the default admin + cell when the registry has no accounts.

    Returns True when seeding happened, False when accounts already existed.
    The seeded account is flagged ``must_change_password`` so the UI prompts
    for a personal password on first login.
    """
    if await store.count_users() > 0:
        return False
    if await store.get_cell(DEFAULT_ADMIN_TENANT) is None:
        try:
            await manager.create(DEFAULT_ADMIN_TENANT, seed_config=True)
        except FleetError as exc:
            logger.warning("bootstrap: could not create default cell: {}", exc)
    await store.create_user(
        DEFAULT_ADMIN_USERNAME,
        DEFAULT_ADMIN_PASSWORD,
        tenant_id=DEFAULT_ADMIN_TENANT,
        role="admin",
        must_change_password=True,
    )
    logger.warning(
        "bootstrap: created default administrator '{}' with initial password '{}' "
        "(change it at first login)",
        DEFAULT_ADMIN_USERNAME,
        DEFAULT_ADMIN_PASSWORD,
    )
    return True
