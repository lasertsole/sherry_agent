"""P1-4: a cron job turn binds job_id/component/channel on every agent log.

Cron has no session semantics; the trace primary key is ``job_id``. The scope
is applied via loguru ``contextualize`` (skills may not import server).
"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from tests.skills.builtin.core.cron.test_cron_failure_breaker import _add_job, env  # noqa: F401

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_cron_agent_logs_carry_job_id_component_channel(env, monkeypatch):  # noqa: F811
    captured: list[dict[str, Any]] = []

    def _sink(message):
        captured.append(message.record)

    # Make the fake agent emit a log from inside its ainvoke (i.e. inside the
    # contextualize scope that _on_cron_job opens).
    original_ainvoke = env.agent.ainvoke

    async def logging_ainvoke(input):  # noqa: A002
        logger.info("cron agent inside turn")
        return await original_ainvoke(input)

    monkeypatch.setattr(env.agent, "ainvoke", logging_ainvoke)
    env.agent.behavior = None  # succeed so the path runs through cleanly

    job = _add_job(env, channel="qq", to="u1")

    sink_id = logger.add(_sink, level="DEBUG", format="{message}")
    try:
        await env.svc._on_cron_job(job)
    finally:
        logger.remove(sink_id)

    lines = [r for r in captured if r["message"] == "cron agent inside turn"]
    assert lines, "cron agent log not captured"
    extra = lines[-1]["extra"]
    assert extra["component"] == "cron"
    assert extra["job_id"] == job.id
    assert extra["channel"] == "qq"
