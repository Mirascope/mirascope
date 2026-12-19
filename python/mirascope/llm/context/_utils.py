import inspect
import typing
from collections.abc import Callable
from typing import Any, get_origin

from .context import Context


def first_param_is_context(fn: Callable[..., Any]) -> bool:
    """Returns whether the first argument to a function is `ctx: Context`.

    Also returns true if the first argument is a subclass of `Context`.
    Skips the first argument if it is `self` or `cls`.
    """
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    if not params:
        return False

    if params[0].name in ("self", "cls") and len(params) > 1:
        first_param = params[1]
    else:
        first_param = params[0]

    if first_param.name != "ctx":
        return False

    try:
        hints = typing.get_type_hints(fn)
        annotation = hints.get(first_param.name)
    except (NameError, AttributeError, TypeError):
        annotation = first_param.annotation

    if isinstance(annotation, str):
        annotation = _resolve_annotation(annotation, fn)

    if annotation is None or annotation is inspect.Parameter.empty:
        return False

    if isinstance(annotation, str):
        # Still unresolved, which is what `from __future__ import annotations` leaves
        # behind when a sibling parameter names something only a type checker can see.
        return _annotation_names_context(annotation)

    type_is_context = get_origin(annotation) is Context
    subclass_of_context = isinstance(annotation, type) and issubclass(
        annotation, Context
    )
    return type_is_context or subclass_of_context


def _resolve_annotation(annotation: str, fn: Callable[..., Any]) -> Any:  # noqa: ANN401
    """Evaluate a single string annotation in the function's own globals.

    `typing.get_type_hints` resolves every hint on the function at once and gives up
    on the first name it cannot import, which loses the `ctx` hint whenever some
    unrelated parameter is annotated with a name only available to a type checker.
    Resolving the one annotation that matters keeps that from hiding the context
    parameter. A locally defined deps class cannot be resolved here either, so an
    annotation that still fails is left as a string for the caller to read.
    """
    try:
        return eval(annotation, getattr(fn, "__globals__", {}))  # noqa: B307
    except Exception:
        return annotation


def _annotation_names_context(annotation: str) -> bool:
    """Whether an unresolved annotation string names `Context` or a subclass of it."""
    origin = annotation.split("[", 1)[0].strip()
    return origin.split(".")[-1] == "Context"
