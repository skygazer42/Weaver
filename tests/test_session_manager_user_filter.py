from __future__ import annotations

from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import MemorySaver

from common.session_manager import SessionManager


class _FakeCheckpointer:
    def __init__(self, storage):
        self.storage = storage


class _Cfg:
    def __init__(self, thread_id: str):
        self.configurable = {"thread_id": thread_id}

    def __hash__(self) -> int:  # pragma: no cover
        return hash(self.configurable["thread_id"])

    def __eq__(self, other: object) -> bool:  # pragma: no cover
        return isinstance(other, _Cfg) and other.configurable == self.configurable


def test_list_sessions_can_filter_by_user_id():
    checkpointer = _FakeCheckpointer(
        storage={
            _Cfg("thread_alice"): {
                "channel_values": {
                    "user_id": "alice",
                    "input": "hello",
                    "route": "direct",
                }
            },
            _Cfg("thread_bob"): {
                "channel_values": {
                    "user_id": "bob",
                    "input": "hi",
                    "route": "direct",
                }
            },
        }
    )

    manager = SessionManager(checkpointer)
    sessions = manager.list_sessions(limit=50, user_id_filter="alice")

    assert [s.thread_id for s in sessions] == ["thread_alice"]


def test_memory_saver_uses_latest_root_checkpoint_per_thread():
    saver = MemorySaver()

    def save(thread_id, user, topic, *, namespace="", completed=True):
        checkpoint = empty_checkpoint()
        values = {"input": topic, "user_id": user, "is_complete": completed}
        versions = dict.fromkeys(values, checkpoint["id"])
        checkpoint.update(channel_values=values, channel_versions=versions)
        saver.put(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": namespace}},
            checkpoint,
            {"created_at": "2026-11-25"},
            versions,
        )

    save("first", "alice", "Old")
    save("first", "alice", "Latest")
    save("second", "bob", "Private")
    save("third", "alice", "Subgraph", namespace="child")
    save("third", "alice", "Draft", completed=False)
    save("other", "bob", "Not a match")
    save("fourth", "alice", "Other")
    sessions = SessionManager(saver).list_sessions(
        limit=2, user_id_filter="alice", status_filter="completed"
    )
    assert [(s.thread_id, s.topic) for s in sessions] == [("first", "Latest"), ("fourth", "Other")]
    assert sessions[0].created_at == "2026-11-25"


def test_list_sessions_pushes_limit_down_and_stops_consuming_early():
    class Saver:
        def list(self, config, *, limit):
            assert config is None and limit == 4
            for thread in ["a", "a", "b"]:
                yield ({"configurable": {"thread_id": thread}}, {"channel_values": {}})
            raise AssertionError("read past the requested page")

    manager = SessionManager(Saver())
    assert [s.thread_id for s in manager.list_sessions(limit=2)] == ["a", "b"]
    assert manager.list_sessions(limit=0) == []


def test_storage_fallback_does_not_scan_the_rest_of_history():
    class History:
        def items(self):
            yield _Cfg("first"), {"channel_values": {}}
            raise AssertionError("unnecessary storage read")

    manager = SessionManager(_FakeCheckpointer(History()))
    assert [s.thread_id for s in manager.list_sessions(limit=1)] == ["first"]


def test_paging_keeps_user_and_status_filters_and_skips_older_revisions():
    from langgraph.checkpoint.base import CheckpointTuple

    cursors = []

    class Saver:
        def list(self, config, *, limit, before=None):
            assert config is None and limit == 2
            cursor = before["configurable"]["checkpoint_id"] if before else None
            cursors.append(cursor)
            rows = [
                ("private", "bob", "completed"),
                ("editing", "alice", "running"),
                ("editing", "alice", "completed"),
                ("report", "alice", "completed"),
            ]
            start = int(cursor) + 1 if cursor else 0
            for i in range(start, min(start + limit, len(rows))):
                thread, user, status = rows[i]
                yield CheckpointTuple(
                    config={"configurable": {"thread_id": thread, "checkpoint_id": str(i)}},
                    checkpoint={"channel_values": {"user_id": user, "status": status}},
                    metadata={},
                )

    sessions = SessionManager(Saver()).list_sessions(
        limit=1, user_id_filter="alice", status_filter="completed"
    )
    assert [s.thread_id for s in sessions] == ["report"]
    assert cursors == [None, "1"]
