"""Shared JSON-document store: Azure Table Storage (managed identity, no keys) or in-memory.

Every entity is {PartitionKey, RowKey, data: <json>}; `data` holds the document. `MemoryStore` has the
same contract (including ETag optimistic concurrency) and backs the offline tests and local dev loop
(STORE_BACKEND=memory). Swap in Cosmos DB or your real system of record by implementing the same methods.
"""

from __future__ import annotations

import json
import os

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.data.tables import TableServiceClient, UpdateMode

TABLE = os.getenv("TABLE_NAME", "triagesor")


class ConflictError(Exception):
    pass


class Store:
    def __init__(self, endpoint: str, credential):
        svc = TableServiceClient(endpoint=endpoint, credential=credential)
        self.t = svc.create_table_if_not_exists(TABLE)

    @staticmethod
    def _doc(entity) -> dict:
        doc = json.loads(entity["data"])
        doc["_etag"] = entity.metadata.get("etag")
        return doc

    @staticmethod
    def _entity(pk: str, rk: str, doc: dict) -> dict:
        body = {k: v for k, v in doc.items() if k != "_etag"}
        return {"PartitionKey": pk, "RowKey": rk, "data": json.dumps(body, default=str)}

    def get(self, pk: str, rk: str) -> dict | None:
        try:
            return self._doc(self.t.get_entity(pk, rk))
        except ResourceNotFoundError:
            return None

    def put(self, pk: str, rk: str, doc: dict) -> None:
        self.t.upsert_entity(self._entity(pk, rk, doc), mode=UpdateMode.REPLACE)

    def insert(self, pk: str, rk: str, doc: dict) -> bool:
        """Insert-if-absent. Returns False when the key already exists (idempotency/dedupe)."""
        try:
            self.t.create_entity(self._entity(pk, rk, doc))
            return True
        except ResourceExistsError:
            return False

    def replace_if_match(self, pk: str, rk: str, doc: dict) -> None:
        """Optimistic concurrency: raises ConflictError if someone else wrote first."""
        try:
            self.t.update_entity(self._entity(pk, rk, doc), mode=UpdateMode.REPLACE,
                                 etag=doc["_etag"], match_condition=MatchConditions.IfNotModified)
        except HttpResponseError as exc:
            if exc.status_code == 412:
                raise ConflictError(f"{pk}/{rk}") from exc
            raise

    def delete(self, pk: str, rk: str) -> None:
        self.t.delete_entity(pk, rk)

    def query(self, pk: str) -> list[dict]:
        return [self._doc(e) for e in self.t.query_entities("PartitionKey eq @pk", parameters={"pk": pk})]

    def query_keyed(self, pk: str) -> list[tuple[str, dict]]:
        return [(e["RowKey"], self._doc(e)) for e in self.t.query_entities("PartitionKey eq @pk", parameters={"pk": pk})]

    def delete_all(self, keep_partitions: set[str]) -> int:
        n = 0
        for e in self.t.list_entities(select=["PartitionKey", "RowKey"]):
            if e["PartitionKey"] not in keep_partitions:
                self.t.delete_entity(e["PartitionKey"], e["RowKey"])
                n += 1
        return n


class MemoryStore:
    """In-process twin of Store for tests and local development. Not durable, single process only."""

    def __init__(self):
        import threading
        self._rows: dict[tuple[str, str], tuple[int, str]] = {}
        self._lock = threading.Lock()
        self._seq = 0

    def _out(self, ver: int, raw: str) -> dict:
        doc = json.loads(raw)
        doc["_etag"] = str(ver)
        return doc

    def _write(self, pk: str, rk: str, doc: dict) -> None:
        self._seq += 1
        self._rows[(pk, rk)] = (self._seq, json.dumps({k: v for k, v in doc.items() if k != "_etag"}, default=str))

    def get(self, pk, rk):
        row = self._rows.get((pk, rk))
        return self._out(*row) if row else None

    def put(self, pk, rk, doc):
        with self._lock:
            self._write(pk, rk, doc)

    def insert(self, pk, rk, doc) -> bool:
        with self._lock:
            if (pk, rk) in self._rows:
                return False
            self._write(pk, rk, doc)
            return True

    def replace_if_match(self, pk, rk, doc):
        with self._lock:
            row = self._rows.get((pk, rk))
            if not row or str(row[0]) != str(doc.get("_etag")):
                raise ConflictError(f"{pk}/{rk}")
            self._write(pk, rk, doc)

    def delete(self, pk, rk):
        with self._lock:
            self._rows.pop((pk, rk), None)

    def query(self, pk):
        return [self._out(*v) for (p, _), v in sorted(self._rows.items()) if p == pk]

    def query_keyed(self, pk):
        return [(r, self._out(*v)) for (p, r), v in sorted(self._rows.items()) if p == pk]

    def delete_all(self, keep_partitions):
        with self._lock:
            doomed = [k for k in self._rows if k[0] not in keep_partitions]
            for k in doomed:
                del self._rows[k]
        return len(doomed)


def make_store(endpoint: str, credential):
    if os.getenv("STORE_BACKEND", "table" if endpoint else "memory") == "memory":
        return MemoryStore()
    return Store(endpoint, credential)
