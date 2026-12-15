"""Regression tests for trace JSON serialization."""

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from uuid import UUID

import pytest

from mirascope.ops._internal.utils import json_dumps


class State(Enum):
    READY = "ready"


@dataclass
class Event:
    name: str
    created: datetime
    _private: str


def test_compact_trace_json() -> None:
    event = Event("東京", datetime(2026, 1, 1), "never log this")
    assert json_dumps({1: (event, State.READY, None)}) == (
        '{"1":[{"name":"東京","created":"2026-01-01T00:00:00+00:00"},"ready",null]}'
    )


def test_trace_json_keys_and_temporal_values() -> None:
    identifier = UUID(int=1)
    aware = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2)))
    assert json.loads(json_dumps({identifier: [aware, date(2026, 1, 1), time(9)]})) == {
        str(identifier): ["2026-01-01T00:00:00+02:00", "2026-01-01", "09:00:00"]
    }


def test_nonfinite_trace_values_are_null() -> None:
    assert json_dumps([float("nan"), float("inf"), -float("inf")]) == "[null,null,null]"


def test_numpy_trace_data() -> None:
    np = pytest.importorskip("numpy")
    assert json_dumps([np.array([1, 2]), np.int64(3)]) == "[[1,2],3]"


def test_unsupported_and_recursive_values_allow_tracing_fallback() -> None:
    with pytest.raises(TypeError):
        json_dumps(object())
    cyclic: list[object] = []
    cyclic.append(cyclic)
    with pytest.raises(ValueError):
        json_dumps(cyclic)
