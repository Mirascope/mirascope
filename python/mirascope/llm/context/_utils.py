import inspect
import typing
from collections.abc import Callable
from typing import Any, get_origin

from .context import Context


def _resolve_annotation_base(annotation: object, fn: Callable[..., Any]) -> object:
    """Resolves the base of a string annotation (e.g. `llm.Context` in `llm.Context[Deps]`).

    `get_type_hints` fails for the whole function when any hint can't be resolved,
    such as a type imported only under `TYPE_CHECKING` or a locally defined deps
    class, so the base is looked up on its own in the function's globals.
    """
    if not isinstance(annotation, str):
        return annotation
    name, *attrs = annotation.split("[", 1)[0].strip().split(".")
    namespace: dict[str, Any] = getattr(fn, "__globals__", {})
    if name not in namespace:
        return annotation
    resolved: object = namespace[name]
    for attr in attrs:
        if not hasattr(resolved, attr):
            return annotation
        resolved = getattr(resolved, attr)
    return resolved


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
        annotation = _resolve_annotation_base(first_param.annotation, fn)

    if annotation is None or annotation is inspect.Parameter.empty:
        return False

    type_is_context = get_origin(annotation) is Context
    subclass_of_context = isinstance(annotation, type) and issubclass(
        annotation, Context
    )
    return type_is_context or subclass_of_context
