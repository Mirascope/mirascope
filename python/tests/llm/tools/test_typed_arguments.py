"""Typed arguments are reconstructed when executing JSON tool calls."""

import inspect
import json
from datetime import date

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from mirascope import llm


class City(BaseModel):
    name: str


class Trip(BaseModel):
    model_config = ConfigDict(strict=True)

    destination: City
    departure: date | None = None
    route: tuple[City, ...] = ()


DEFAULT_TRIP = Trip(destination=City(name="London"))


@llm.tool
def describe_trip(
    trip: Trip = DEFAULT_TRIP, stops: list[City] | None = None, suffix: str = "!"
) -> str:
    names = [
        trip.destination.name,
        *(city.name for city in trip.route),
        *(city.name for city in stops or []),
    ]
    departure = f" ({trip.departure.isoformat()})" if trip.departure else ""
    return ", ".join(names) + departure + suffix


@llm.tool
async def describe_trip_async(
    trip: Trip = DEFAULT_TRIP, stops: list[City] | None = None, suffix: str = "!"
) -> str:
    return describe_trip(trip, stops, suffix)


@llm.tool
def describe_trip_context(
    ctx: llm.Context[str],
    trip: Trip = DEFAULT_TRIP,
    stops: list[City] | None = None,
    suffix: str = "!",
) -> str:
    return ctx.deps + describe_trip(trip, stops, suffix)


@llm.tool
async def describe_trip_async_context(
    ctx: llm.Context[str],
    trip: Trip = DEFAULT_TRIP,
    stops: list[City] | None = None,
    suffix: str = "!",
) -> str:
    return ctx.deps + describe_trip(trip, stops, suffix)


TOOLS = [
    describe_trip,
    describe_trip_async,
    describe_trip_context,
    describe_trip_async_context,
]


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ('{"trip": {"destination": {"name": "Paris"}}}', "Paris!"),
        (
            '{"trip": {"destination": {"name": "Paris"}, "departure": "2026-10-18", "route": [{"name": "Berlin"}]}}',
            "Paris, Berlin (2026-10-18)!",
        ),
        (
            '{"stops": [{"name": "Paris"}, {"name": "Berlin"}]}',
            "London, Paris, Berlin!",
        ),
        ('{"stops": null, "suffix": "?"}', "London?"),
        ("{}", "London!"),
        ("", "London!"),
        (" \t\n", "London!"),
    ],
)
@pytest.mark.asyncio
async def test_typed_arguments(
    tool: llm.Tool | llm.AsyncTool | llm.ContextTool[str] | llm.AsyncContextTool[str],
    args: str,
    expected: str,
) -> None:
    call = llm.ToolCall(id="typed", name=tool.name, args=args)
    ctx = llm.Context(deps="Trip: ")
    if isinstance(tool, llm.AsyncContextTool):
        output = await tool.execute(ctx, call)
        expected = ctx.deps + expected
    elif isinstance(tool, llm.ContextTool):
        output = tool.execute(ctx, call)
        expected = ctx.deps + expected
    elif isinstance(tool, llm.AsyncTool):
        output = await tool.execute(call)
    else:
        output = tool.execute(call)
    assert output.error is None
    assert output.result == expected
    assert output.id == call.id
    assert output.name == tool.name


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    ("args", "error_type"),
    [
        ('{"trip": {"destination": {}}}', ValidationError),
        ('{"stops": [{"name": []}]}', ValidationError),
        ('{"unexpected": true}', TypeError),
        ("{", json.JSONDecodeError),
        ("null", TypeError),
        ("[]", TypeError),
    ],
)
@pytest.mark.asyncio
async def test_invalid_typed_arguments(
    tool: llm.Tool | llm.AsyncTool | llm.ContextTool[str] | llm.AsyncContextTool[str],
    args: str,
    error_type: type[Exception],
) -> None:
    call = llm.ToolCall(id="invalid", name=tool.name, args=args)
    ctx = llm.Context(deps="Trip: ")
    if isinstance(tool, llm.AsyncContextTool):
        output = await tool.execute(ctx, call)
    elif isinstance(tool, llm.ContextTool):
        output = tool.execute(ctx, call)
    elif isinstance(tool, llm.AsyncTool):
        output = await tool.execute(call)
    else:
        output = tool.execute(call)
    assert isinstance(output.error, llm.ToolExecutionError)
    assert isinstance(output.error.tool_exception, error_type)


@pytest.mark.asyncio
async def test_direct_calls_preserve_model_instances() -> None:
    trip = Trip(destination=City(name="Paris"))
    stops = [City(name="Berlin")]
    ctx = llm.Context(deps="Trip: ")
    assert describe_trip(trip, stops) == "Paris, Berlin!"
    assert await describe_trip_async(trip, stops) == "Paris, Berlin!"
    assert describe_trip_context(ctx, trip, stops) == "Trip: Paris, Berlin!"
    assert await describe_trip_async_context(ctx, trip, stops) == "Trip: Paris, Berlin!"
    assert describe_trip() == "London!"
    assert (
        inspect.signature(describe_trip.fn).parameters["trip"].default is DEFAULT_TRIP
    )


DEFAULT_BOOK_DAY = date(2026, 12, 3)


@llm.tool
def book_on_day(
    city: str = "London", day: date = DEFAULT_BOOK_DAY, /, *, suffix: str = "!"
) -> str:
    return f"{city} on {day.isoformat()}{suffix}"


@llm.tool
async def book_on_day_async(
    city: str = "London", day: date = DEFAULT_BOOK_DAY, /, *, suffix: str = "!"
) -> str:
    return book_on_day(city, day, suffix=suffix)


@llm.tool
def book_on_day_context(
    ctx: llm.Context[str],
    city: str = "London",
    day: date = DEFAULT_BOOK_DAY,
    /,
    *,
    suffix: str = "!",
) -> str:
    return ctx.deps + book_on_day(city, day, suffix=suffix)


@llm.tool
async def book_on_day_async_context(
    ctx: llm.Context[str],
    city: str = "London",
    day: date = DEFAULT_BOOK_DAY,
    /,
    *,
    suffix: str = "!",
) -> str:
    return ctx.deps + book_on_day(city, day, suffix=suffix)


@pytest.mark.parametrize(
    "tool",
    [book_on_day, book_on_day_async, book_on_day_context, book_on_day_async_context],
)
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ('{"suffix": "?", "day": "2026-12-04"}', "London on 2026-12-04?"),
        ('{"day": "2026-12-04", "city": "Paris"}', "Paris on 2026-12-04!"),
        ("{}", "London on 2026-12-03!"),
    ],
)
@pytest.mark.asyncio
async def test_tool_calls_bind_positional_only_arguments(
    tool: llm.Tool | llm.AsyncTool | llm.ContextTool[str] | llm.AsyncContextTool[str],
    args: str,
    expected: str,
) -> None:
    assert set(tool.parameters.properties) == {"city", "day", "suffix"}
    call = llm.ToolCall(id="positional", name=tool.name, args=args)
    ctx = llm.Context(deps="Trip: ")
    if isinstance(tool, llm.AsyncContextTool):
        output = await tool.execute(ctx, call)
        expected = ctx.deps + expected
    elif isinstance(tool, llm.ContextTool):
        output = tool.execute(ctx, call)
        expected = ctx.deps + expected
    elif isinstance(tool, llm.AsyncTool):
        output = await tool.execute(call)
    else:
        output = tool.execute(call)
    assert output.error is None
    assert output.result == expected


def test_tool_call_cannot_skip_a_required_positional_only_argument() -> None:
    @llm.tool
    def connect(first: str, second: str, /) -> str:
        return first + second

    call = llm.ToolCall(id="missing", name=connect.name, args='{"second": "Paris"}')
    output = connect.execute(call)
    assert isinstance(output.error, llm.ToolExecutionError)
    assert isinstance(output.error.tool_exception, TypeError)
    assert "first" in str(output.error.tool_exception)


def test_variadic_tool_arguments() -> None:
    @llm.tool
    def join_cities(*cities: City, **scores: int) -> str:
        return ", ".join(
            f"{city.name}={scores.get(city.name.lower(), 0)}" for city in cities
        )

    assert join_cities.parameters.properties["cities"]["type"] == "array"
    assert join_cities.parameters.required == []
    additional = join_cities.parameters.additionalProperties
    assert isinstance(additional, dict)
    assert additional["type"] == "integer"

    call = llm.ToolCall(
        id="variadic",
        name=join_cities.name,
        args='{"cities": [{"name": "Paris"}, {"name": "Berlin"}], "paris": 3}',
    )
    output = join_cities.execute(call)
    assert output.error is None
    assert output.result == "Paris=3, Berlin=0"

    empty = join_cities.execute(
        llm.ToolCall(id="empty", name=join_cities.name, args="{}")
    )
    assert empty.error is None
    assert empty.result == ""

    not_array = join_cities.execute(
        llm.ToolCall(
            id="not-array",
            name=join_cities.name,
            args='{"cities": {"name": "Paris"}}',
        )
    )
    assert isinstance(not_array.error, llm.ToolExecutionError)
    assert isinstance(not_array.error.tool_exception, TypeError)


def test_variadic_tool_arguments_after_regular_parameters() -> None:
    @llm.tool
    def label_cities(prefix: str, *cities: City, **visits: City) -> str:
        names = ",".join(city.name for city in cities)
        visited = ",".join(f"{key}={city.name}" for key, city in visits.items())
        return f"{prefix}{names}|{visited}"

    output = label_cities.execute(
        llm.ToolCall(
            id="mixed-variadic",
            name=label_cities.name,
            args=(
                '{"prefix": ">", "cities": [{"name": "Paris"}],'
                ' "home": {"name": "Rome"}}'
            ),
        )
    )
    assert output.error is None
    assert output.result == ">Paris|home=Rome"
