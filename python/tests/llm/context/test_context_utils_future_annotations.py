"""Context detection when every annotation is a string.

`from __future__ import annotations` makes every annotation a string, so
`typing.get_type_hints` is the only way to see the real types, and it gives up on the
whole function as soon as one name on it cannot be resolved.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mirascope import llm
from mirascope.llm.context._utils import first_param_is_context

if TYPE_CHECKING:
    from decimal import Decimal


def test_context_after_unresolvable_sibling_annotation() -> None:
    """A sibling hint that cannot be imported must not hide the `ctx` parameter."""

    def context_prompt(ctx: llm.Context[str], amount: Decimal) -> str:
        return f"{ctx.deps} {amount}"

    assert first_param_is_context(context_prompt)


def test_context_with_locally_defined_deps() -> None:
    """Deps defined inside a function cannot be resolved from the module globals."""

    class LocalDeps:
        value: str = "x"

    def context_prompt(ctx: llm.Context[LocalDeps]) -> str:
        return ctx.deps.value

    assert first_param_is_context(context_prompt)


def test_unresolvable_first_parameter_is_not_context() -> None:
    """An annotation that cannot be resolved must not be assumed to be context."""

    def not_context(ctx: MissingType) -> str:  # noqa: F821  # pyright: ignore[reportUndefinedVariable]
        return str(ctx)

    assert not first_param_is_context(not_context)


def test_plain_parameter_is_not_context() -> None:
    """An ordinary annotated parameter stays a plain prompt."""

    def plain(q: str) -> str:
        return q

    assert not first_param_is_context(plain)
