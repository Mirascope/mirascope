"""Internal utility functions for the Mirascope."""

import inspect
import json
import math
import sys
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Any, TypeAlias, cast
from uuid import UUID

from .protocols import P, fn_wants_span

PrimitiveType: TypeAlias = str | int | float | bool


def _trace_json_value(value: object) -> object:
    """Normalize trace data without exposing arbitrary object attributes."""
    if isinstance(value, Enum):
        return _trace_json_value(value.value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, PrimitiveType) or value is None:
        return value
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [
            _trace_json_value(item)
            for item in cast("list[object] | tuple[object, ...]", value)
        ]
    if isinstance(value, dict):
        return {
            _trace_json_value(key): _trace_json_value(item)
            for key, item in cast("dict[object, object]", value).items()
        }
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _trace_json_value(getattr(value, field.name))
            for field in fields(value)
            if not field.name.startswith("_")
        }
    # NumPy is optional. Only inspect it when the application already imported it.
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, (numpy.ndarray, numpy.generic)):
        return _trace_json_value(numpy.asarray(value).tolist())
    raise TypeError(f"Cannot serialize {type(value).__name__} as trace data")


def json_dumps(obj: object) -> str:
    """Serialize trace data as compact UTF-8 JSON."""
    try:
        return json.dumps(
            _trace_json_value(obj),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except RecursionError as exc:
        raise ValueError("Circular or deeply nested trace data") from exc


def _is_call_method(fn: Callable[..., Any]) -> bool:
    """Check if fn is a bound method of a Call object (e.g., Call.call or Call.stream)."""
    return (
        hasattr(fn, "__self__") and hasattr(fn.__self__, "prompt")  # pyright: ignore[reportFunctionMemberAccess]
    )


def get_original_fn(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Get the original unwrapped function.

    Follows the __wrapped__ chain set by copy_function_metadata() to find the
    original function. Falls back to checking for Call methods for bound methods.
    """
    # Follow __wrapped__ chain if available (set by copy_function_metadata)
    # In practice, get_original_fn is called with original functions or bound methods,
    # so this loop is defensive code for edge cases like @functools.wraps chains.
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__  # pyright: ignore[reportFunctionMemberAccess] # pragma: no cover

    # Handle bound methods of Call objects (e.g., Call.call or Call.stream)
    if _is_call_method(fn):
        prompt = fn.__self__.prompt  # pyright: ignore[reportFunctionMemberAccess]
        if hasattr(prompt, "fn"):
            return get_original_fn(prompt.fn)

    return fn


def get_qualified_name(fn: Callable[..., Any]) -> str:
    """Return the simplified qualified name of a function.

    If the function is a bound method of a Call object (e.g., Call.call or Call.stream),
    returns the qualified name of the original decorated function from prompt.fn,
    suffixed with the method name (e.g., "recommend.call" or "recommend.stream").

    If the function is defined locally, return the name after '<locals>.'; otherwise,
    return the last non-empty part after splitting by '.'.
    """
    # Check if this is a Call method and capture the method name
    method_suffix = f".{fn.__name__}" if _is_call_method(fn) else ""

    fn = get_original_fn(fn)
    qualified_name = fn.__qualname__
    if "<locals>." in qualified_name:
        base_name = qualified_name.split("<locals>.")[-1]
    else:
        parts = [part for part in qualified_name.split(".") if part]
        base_name = parts[-1] if parts else qualified_name

    return f"{base_name}{method_suffix}"


def _signature_for_binding(
    signature: inspect.Signature, wants_span: bool
) -> inspect.Signature:
    """Returns the signature without the injected `trace_ctx` parameter, if any."""
    params = list(signature.parameters.values())
    if wants_span and params and params[0].kind != inspect.Parameter.VAR_POSITIONAL:
        return signature.replace(parameters=params[1:])
    return signature


def extract_arguments(
    fn: Callable[P, Any],
    *args: P.args,
    **kwargs: P.kwargs,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Returns a tuple of (arg_types, arg_values) dictionaries from function call.

    If the function is a Call method (e.g., Call.call), uses the original
    decorated function's signature to get proper parameter names and types.

    If the function has `trace_ctx: Span` as first parameter (detected via
    fn_wants_span), that parameter is skipped since it's injected by the
    decorator and shouldn't be recorded in span attributes.
    """
    # Use original function signature for Call methods
    original_fn = get_original_fn(fn)
    wants_span = fn_wants_span(original_fn)
    signature = _signature_for_binding(inspect.signature(original_fn), wants_span)

    try:
        bound_arguments = signature.bind(*args, **kwargs)
    except TypeError:
        # A `functools.wraps` decorator may add or remove arguments, in which case
        # the caller's arguments only fit the outer function's own signature.
        if original_fn is fn:
            raise
        signature = _signature_for_binding(
            inspect.signature(fn, follow_wrapped=False), wants_span
        )
        bound_arguments = signature.bind(*args, **kwargs)
    bound_arguments.apply_defaults()

    arg_types: dict[str, str] = {}
    arg_values: dict[str, Any] = {}

    for param_name, param_value in bound_arguments.arguments.items():
        parameter = signature.parameters[param_name]
        if parameter.annotation != inspect.Parameter.empty:
            if hasattr(parameter.annotation, "__name__"):
                type_str = parameter.annotation.__name__
            else:
                type_str = str(parameter.annotation)
            arg_types[param_name] = type_str
        else:
            arg_types[param_name] = type(param_value).__name__

        if isinstance(param_value, PrimitiveType) or param_value is None:
            arg_values[param_name] = param_value
        else:
            try:
                json_dumps(param_value)
                arg_values[param_name] = param_value
            except (TypeError, ValueError):
                arg_values[param_name] = repr(param_value)

    return arg_types, arg_values
