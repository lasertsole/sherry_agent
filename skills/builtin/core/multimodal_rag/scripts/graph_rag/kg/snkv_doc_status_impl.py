"""SNKV-backed DocStatusStorage for LightRAG.

Shares ``snkv.db`` with KV and graph storage via snkv_shared.
Single column family ``doc_status``.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict, dataclass, fields
from typing import Any, final

from ..lightrag_base import DocProcessingStatus, DocStatus, DocStatusStorage
from ..utils import logger
from snkv import NotFoundError

from . import snkv_shared


def _to_dict(obj: DocProcessingStatus) -> dict:
    d = asdict(obj)
    d["status"] = obj.status.value
    return d


def _from_dict(d: dict) -> DocProcessingStatus:
    d = dict(d)
    d["status"] = DocStatus(d["status"])
    # Tolerate additive keys (e.g. retention ``expires_at``) written by newer
    # code so older readers and the integrity digest never break on them.
    known = {f.name for f in fields(DocProcessingStatus)}
    d = {k: v for k, v in d.items() if k in known}
    return DocProcessingStatus(**d)


@final
@dataclass
class SNKVDocStatusStorage(DocStatusStorage):
    def __post_init__(self) -> None:
        working_dir = self.global_config["working_dir"]
        if self.workspace:
            db_dir = os.path.join(working_dir, self.workspace)
            self.final_namespace = f"{self.workspace}_{self.namespace}"
        else:
            db_dir = working_dir
            self.workspace = ""
            self.final_namespace = self.namespace

        os.makedirs(db_dir, exist_ok=True)
        self._db_path = os.path.join(db_dir, "snkv.db")
        self._shared: snkv_shared.SharedStore | None = None
        self._cf = None

    def _ex(self):
        return asyncio.get_running_loop()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        self._shared = snkv_shared.acquire(self._db_path)

        def _open():
            try:
                self._cf = self._shared.kv.open_column_family("doc_status")
            except NotFoundError:
                self._cf = self._shared.kv.create_column_family("doc_status")

        await self._ex().run_in_executor(self._shared.executor, _open)

    async def finalize(self) -> None:
        if self._shared is None:
            return

        def _close():
            if self._cf is not None:
                try:
                    self._cf.close()
                except Exception:
                    pass
                self._cf = None

        await self._ex().run_in_executor(self._shared.executor, _close)
        snkv_shared.release(self._db_path)
        self._shared = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _iter_all(self) -> list[tuple[str, DocProcessingStatus]]:
        out: list[tuple[str, DocProcessingStatus]] = []
        with self._cf.iterator() as it:
            for key_b, val_b in it:
                try:
                    out.append((key_b.decode(), _from_dict(json.loads(val_b.decode()))))
                except Exception:
                    pass
        return out

    # ------------------------------------------------------------------
    # BaseKVStorage abstract methods
    # ------------------------------------------------------------------

    async def get_by_id(self, id: str) -> dict[str, Any] | None:
        def _get():
            raw = self._cf.get(id.encode())
            return json.loads(raw.decode()) if raw is not None else None

        return await self._ex().run_in_executor(self._shared.executor, _get)

    async def get_by_ids(self, ids: list[str]) -> list[dict[str, Any] | None]:
        def _get_many():
            out: list[dict[str, Any] | None] = []
            for doc_id in ids:
                raw = self._cf.get(doc_id.encode())
                out.append(json.loads(raw.decode()) if raw is not None else None)
            return out

        return await self._ex().run_in_executor(self._shared.executor, _get_many)

    async def filter_keys(self, keys: set[str]) -> set[str]:
        def _filter():
            return {k for k in keys if not self._cf.exists(k.encode())}

        return await self._ex().run_in_executor(self._shared.executor, _filter)

    async def upsert(self, data: dict[str, dict[str, Any]]) -> None:
        if not data:
            return

        def _upsert():
            self._shared.kv.begin(write=True)
            try:
                for key, val in data.items():
                    self._cf.put(key.encode(), json.dumps(val, ensure_ascii=False).encode())
                self._shared.kv.commit()
            except Exception:
                self._shared.kv.rollback()
                raise

        await self._ex().run_in_executor(self._shared.executor, _upsert)

    async def delete(self, ids: list[str]) -> None:
        if not ids:
            return

        def _delete():
            self._shared.kv.begin(write=True)
            try:
                for doc_id in ids:
                    try:
                        self._cf.delete(doc_id.encode())
                    except NotFoundError:
                        pass
                self._shared.kv.commit()
            except Exception:
                self._shared.kv.rollback()
                raise

        await self._ex().run_in_executor(self._shared.executor, _delete)

    async def is_empty(self) -> bool:
        def _check():
            return self._cf.count() == 0

        return await self._ex().run_in_executor(self._shared.executor, _check)

    async def index_done_callback(self) -> None:
        def _sync():
            self._shared.kv.sync()

        await self._ex().run_in_executor(self._shared.executor, _sync)

    async def drop(self) -> dict[str, str]:
        def _drop():
            self._cf.clear()

        try:
            await self._ex().run_in_executor(self._shared.executor, _drop)
            return {"status": "success", "message": "data dropped"}
        except Exception as e:
            logger.error(f"[{self.workspace}] Error dropping doc_status: {e}")
            return {"status": "error", "message": str(e)}

    # ------------------------------------------------------------------
    # DocStatusStorage abstract methods
    # ------------------------------------------------------------------

    async def get_status_counts(self) -> dict[str, int]:
        def _count():
            counts: dict[str, int] = {}
            for _, doc in self._iter_all():
                key = doc.status.value
                counts[key] = counts.get(key, 0) + 1
            return counts

        return await self._ex().run_in_executor(self._shared.executor, _count)

    async def get_all_status_counts(self) -> dict[str, int]:
        return await self.get_status_counts()

    async def get_docs_by_status(self, status: DocStatus) -> dict[str, DocProcessingStatus]:
        def _filter():
            return {i: d for i, d in self._iter_all() if d.status == status}

        return await self._ex().run_in_executor(self._shared.executor, _filter)

    async def get_docs_by_statuses(
        self, statuses: list[DocStatus]
    ) -> dict[str, DocProcessingStatus]:
        status_set = set(statuses)

        def _filter():
            return {i: d for i, d in self._iter_all() if d.status in status_set}

        return await self._ex().run_in_executor(self._shared.executor, _filter)

    async def get_docs_by_track_id(self, track_id: str) -> dict[str, DocProcessingStatus]:
        def _filter():
            return {i: d for i, d in self._iter_all() if d.track_id == track_id}

        return await self._ex().run_in_executor(self._shared.executor, _filter)

    async def get_docs_paginated(
        self,
        status_filter: DocStatus | None = None,
        status_filters: list[DocStatus] | None = None,
        page: int = 1,
        page_size: int = 50,
        sort_field: str = "updated_at",
        sort_direction: str = "desc",
    ) -> tuple[list[tuple[str, DocProcessingStatus]], int]:
        # Clamp page_size to the contract's [10, 200] range as in 1.5.2
        page_size = max(10, min(page_size, 200))
        status_values = self.resolve_status_filter_values(
            status_filter=status_filter, status_filters=status_filters
        )

        def _paginate():
            all_docs = self._iter_all()
            if status_values is not None:
                all_docs = [(i, d) for i, d in all_docs if d.status.value in status_values]
            reverse = sort_direction.lower() == "desc"
            if sort_field == "id":
                all_docs.sort(key=lambda x: x[0], reverse=reverse)
            else:
                all_docs.sort(key=lambda x: getattr(x[1], sort_field, ""), reverse=reverse)
            total = len(all_docs)
            start = (page - 1) * page_size
            return all_docs[start : start + page_size], total

        return await self._ex().run_in_executor(self._shared.executor, _paginate)

    async def get_doc_by_file_path(self, file_path: str) -> dict[str, Any] | None:
        def _find():
            for doc_id, doc in self._iter_all():
                if doc.file_path == file_path:
                    d = _to_dict(doc)
                    d["id"] = doc_id
                    return d
            return None

        return await self._ex().run_in_executor(self._shared.executor, _find)

    async def get_doc_by_file_basename(self, basename: str) -> tuple[str, dict[str, Any]] | None:
        """Get (doc_id, doc_data) by canonical file basename.

        Storage only compares against the canonical ``file_path`` persisted by
        the business layer. We match on the basename component of ``file_path``
        and, as a fallback, an exact match when ``file_path`` has no path prefix.
        """

        def _find():
            for doc_id, doc in self._iter_all():
                if not doc.file_path:
                    continue
                candidate = os.path.basename(doc.file_path.replace("\\", "/"))
                if candidate == basename or doc.file_path == basename:
                    d = _to_dict(doc)
                    d["id"] = doc_id
                    return (doc_id, d)
            return None

        return await self._ex().run_in_executor(self._shared.executor, _find)

    async def get_doc_by_content_hash(self, content_hash: str) -> tuple[str, dict[str, Any]] | None:
        """Get (doc_id, doc_data) by the content_hash field of a full document."""

        def _find():
            for doc_id, doc in self._iter_all():
                if doc.content_hash and doc.content_hash == content_hash:
                    d = _to_dict(doc)
                    d["id"] = doc_id
                    return (doc_id, d)
            return None

        return await self._ex().run_in_executor(self._shared.executor, _find)

    # ------------------------------------------------------------------
    # F3 / F5: integrity digest and retention TTL (additive, opt-in)
    # ------------------------------------------------------------------

    async def integrity_digest(self) -> str:
        """Short content-hash digest over all doc_status rows (sorted by id).

        Callers can take a digest before/after an index rebuild and warn on a
        mismatch. This is read-only and never blocks a rebuild.
        """
        import hashlib

        def _digest():
            rows = self._iter_all()
            lines = []
            for doc_id, doc in sorted(rows, key=lambda item: item[0]):
                lines.append(
                    f"{doc_id}|{doc.content_hash or ''}|{doc.status.value}|{doc.updated_at or ''}"
                )
            return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]

        return await self._ex().run_in_executor(self._shared.executor, _digest)

    async def get_expired_docs(self, now: str) -> list[str]:
        """Doc ids whose ``expires_at`` is set and strictly before ``now``.

        ``expires_at`` is stored as an ISO-8601 string on the raw row when a
        caller opting into retention TTL writes it via ``set_expires_at``.
        Legacy rows have no such key and are never expired.
        """

        def _find():
            expired: list[str] = []
            with self._cf.iterator() as it:
                for key_b, val_b in it:
                    try:
                        raw = json.loads(val_b.decode())
                    except Exception:
                        continue
                    expires_at = raw.get("expires_at")
                    if expires_at and expires_at < now:
                        expired.append(key_b.decode())
            return expired

        return await self._ex().run_in_executor(self._shared.executor, _find)

    async def set_expires_at(self, doc_id: str, expires_at: str | None) -> None:
        """Set (or clear with ``None``) the retention deadline on a doc row."""

        def _set():
            raw = self._cf.get(doc_id.encode())
            if raw is None:
                return
            data = json.loads(raw.decode())
            if expires_at is None:
                data.pop("expires_at", None)
            else:
                data["expires_at"] = expires_at
            self._cf.put(doc_id.encode(), json.dumps(data, ensure_ascii=False).encode("utf-8"))

        await self._ex().run_in_executor(self._shared.executor, _set)
