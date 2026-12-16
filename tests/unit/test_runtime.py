from __future__ import annotations

from backend.workers import runtime


def test_session_factory_is_lazy_singleton_and_resettable() -> None:
    runtime.shutdown()
    first = runtime.session_factory()
    assert runtime.session_factory() is first
    runtime.reset_after_fork()
    second = runtime.session_factory()
    assert second is not first
    runtime.shutdown()
    assert runtime.session_factory() is not second
    runtime.shutdown()
