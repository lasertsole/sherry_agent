"""Dataset schema and deterministic built-in fixture for MemoryAgentBench.

A record follows the plan's JSONL shape::

    {"task_id": "...", "sessions": [{"session_id": "s1", "messages": [...]}, ...],
     "question": "...", "gold_answer": "...", "gold_session_refs": ["s1"]}

``sessions`` may also be an object mapping ``session_id`` to a list of messages,
and a message may be a bare string or a ``{"role": ..., "content": ...}`` dict.
The built-in fixture is fully offline: every gold fact is written into a
session message with an ``Answer:`` cue so extraction stays deterministic.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

#: Environment variable holding a JSON/JSONL dataset file path.
DATASET_ENV_VAR = "MEMORY_AGENT_DATASET"

#: Fields every dataset record must carry.
SCHEMA_FIELDS = ("task_id", "sessions", "question", "gold_answer", "gold_session_refs")


@dataclass(frozen=True)
class Session:
    """One history session: an id plus its ordered message texts."""

    session_id: str
    messages: tuple[str, ...]

    @property
    def text(self) -> str:
        """All messages joined into one searchable history projection."""
        return " ".join(self.messages)


@dataclass(frozen=True)
class MemoryTask:
    """A cross-session recall question with its gold answer and sessions."""

    task_id: str
    sessions: tuple[Session, ...]
    question: str
    gold_answer: str
    gold_session_refs: tuple[str, ...]


def _messages_from(value: object) -> tuple[str, ...]:
    """Normalize a session's messages from strings or role/content dicts."""
    messages: list[str] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                content = str(item.get("content") or "").strip()
            else:
                content = str(item).strip()
            if content:
                messages.append(content)
    return tuple(messages)


def _sessions_from(value: object) -> tuple[Session, ...]:
    """Normalize the ``sessions`` field from a list of records or a mapping."""
    sessions: list[Session] = []
    if isinstance(value, dict):
        for session_id, messages in value.items():
            sessions.append(Session(str(session_id), _messages_from(messages)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, dict):
                session_id = str(item.get("session_id") or item.get("id") or f"session-{index}")
                messages = _messages_from(item.get("messages") or item.get("turns"))
            else:
                session_id, messages = f"session-{index}", _messages_from([item])
            sessions.append(Session(session_id, messages))
    return tuple(sessions)


def _task_from(record: dict, index: int) -> MemoryTask:
    """Build one validated ``MemoryTask`` from a dataset record."""
    task_id = str(record.get("task_id") or f"memory-agent-{index:04d}").strip()
    question = str(record.get("question") or "").strip()
    gold_answer = str(record.get("gold_answer") or "").strip()
    sessions = _sessions_from(record.get("sessions"))
    refs = record.get("gold_session_refs") or []
    gold_refs = tuple(str(ref).strip() for ref in refs) if isinstance(refs, list) else ()
    if not question or not gold_answer or not sessions or not gold_refs:
        raise ValueError(f"{task_id}: needs question/gold_answer/sessions/gold_session_refs")
    known = {session.session_id for session in sessions}
    unknown = [ref for ref in gold_refs if ref not in known]
    if unknown:
        raise ValueError(f"{task_id}: gold_session_refs not in sessions: {unknown}")
    return MemoryTask(task_id, sessions, question, gold_answer, gold_refs)


def load_dataset(path: Path) -> tuple[MemoryTask, ...]:
    """Parse a JSON array/wrapper or JSONL MemoryAgentBench dataset file."""
    text = path.read_text(encoding="utf-8-sig")
    try:
        payload: object = json.loads(text)
    except ValueError:
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        if isinstance(payload, dict):
            wrapped = payload.get("tasks") or payload.get("data")
            records = wrapped if isinstance(wrapped, list) else [payload]
        elif isinstance(payload, list):
            records = payload
        else:
            raise ValueError("dataset must be a JSON array/wrapper or JSONL")
    if not isinstance(records, list) or not records:
        raise ValueError("dataset has no task records")
    tasks = tuple(_task_from(dict(record), index) for index, record in enumerate(records))
    return tasks


BUILTIN_TASKS: tuple[MemoryTask, ...] = (
    MemoryTask(
        task_id="mab-schedule",
        sessions=(
            Session(
                "planning",
                (
                    "Project Atlas kickoff notes.",
                    "Release window was moved to Thursday after the schema freeze. "
                    "Answer: The Atlas release window is Thursday.",
                    "Follow-up: updated calendar invites were sent.",
                    "Closing note: no further schedule changes.",
                ),
            ),
            Session("draft", ("Atlas release window is Tuesday in the old draft.",)),
            Session("catering", ("The team lunch order was placed for Friday.",)),
        ),
        question="When is the Atlas release window?",
        gold_answer="The Atlas release window is Thursday",
        gold_session_refs=("planning",),
    ),
    MemoryTask(
        task_id="mab-orion",
        sessions=(
            Session(
                "migration",
                (
                    "The Orion migration touches the billing service and the ledger service. "
                    "Answer: Billing and ledger.",
                    "Migration dry-run completed without incidents.",
                ),
            ),
            Session(
                "rollback",
                (
                    "Rollback ownership for Orion belongs to Priya. "
                    "Answer: Priya owns the Orion rollback.",
                ),
            ),
            Session("cafeteria", ("The Orion cafeteria menu changed this week.",)),
        ),
        question="Which services does the Orion migration touch and who owns the rollback?",
        gold_answer="Priya owns the Orion rollback",
        gold_session_refs=("migration", "rollback"),
    ),
    MemoryTask(
        task_id="mab-schema",
        sessions=(
            Session("mail", ("Weekly mail digest from the ops alias.",)),
            Session(
                "schema",
                (
                    "Schema review notes were archived.",
                    "The schema v3 freeze date is March 12. Answer: The schema freeze is March 12.",
                    "Reviewers signed off afterwards.",
                ),
            ),
            Session("notes", ("Schema v1 notes were kept for reference.",)),
            Session("calendar", ("A recurring meeting was added to the calendar.",)),
        ),
        question="What is the schema v3 freeze date?",
        gold_answer="The schema freeze is March 12",
        gold_session_refs=("schema",),
    ),
)


__all__ = [
    "BUILTIN_TASKS",
    "DATASET_ENV_VAR",
    "SCHEMA_FIELDS",
    "MemoryTask",
    "Session",
    "load_dataset",
]
