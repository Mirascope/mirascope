"""Utility functions for retry logic."""

import random
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from ..exceptions import RetriesExhausted
from .retry_config import RetryConfig

if TYPE_CHECKING:
    from ..models import Model
    from .retry_models import RetryModel


def get_retry_model_from_context(stored_retry_model: "RetryModel") -> "RetryModel":
    """Get the RetryModel to use, checking context for overrides.

    If a model is set in context (via `llm.model()` or `llm.retry_model()`),
    that model is used instead, wrapped with this response's retry config.

    Args:
        stored_retry_model: The RetryModel stored on the response.

    Returns:
        Either the context model (wrapped in RetryModel if needed) or the stored model.
    """
    from ..models import model_from_context
    from .retry_models import RetryModel

    context_model = model_from_context()
    if context_model is not None:
        if isinstance(context_model, RetryModel):
            return context_model
        return RetryModel(context_model, stored_retry_model.retry_config)
    return stored_retry_model


_ResultT = TypeVar("_ResultT")


@dataclass
class RetryFailure:
    """A failed attempt to call a model.

    Attributes:
        model: The model that was tried.
        exception: The exception that was raised.
    """

    model: "Model"
    exception: BaseException


def calculate_delay(config: RetryConfig, attempt_for_model: int) -> float:
    """Calculate the delay before the next retry attempt.

    Args:
        config: The retry configuration with backoff settings.
        attempt_for_model: The retry attempt number for this model (1-indexed).

    Returns:
        The delay in seconds, with exponential backoff, capped at max_delay,
        and optionally with jitter applied.
    """
    # Calculate base delay with exponential backoff
    delay = config.initial_delay * (
        config.backoff_multiplier ** (attempt_for_model - 1)
    )

    # Cap at max_delay
    delay = min(delay, config.max_delay)

    # Bound the sample itself so delays can still vary near the cap.
    if config.jitter > 0:
        jitter_range = delay * config.jitter
        upper_jitter = min(jitter_range, config.max_delay - delay)
        delay += random.uniform(-jitter_range, upper_jitter)
        # Ensure delay doesn't go negative
        delay = max(0, delay)

    return delay


def with_retry(
    fn: Callable[["Model"], _ResultT],
    retry_model: "RetryModel",
    *,
    variants_iter: Iterator["RetryModel"] | None = None,
) -> tuple[_ResultT, list[RetryFailure], "RetryModel"]:
    """Execute a function with retry logic across the RetryModel's models.

    Tries the active model first, then fallbacks. Each model gets its own
    full retry budget. Returns an updated RetryModel with the successful
    model set as active.

    Args:
        fn: Function that takes a Model and returns a result.
        retry_model: The RetryModel containing models and retry config.
        variants_iter: An existing iterator to share a retry budget with streaming.

    Returns:
        A tuple of (result, failures, updated_retry_model).
        failures contains all failed attempts before success.
        The updated_retry_model has the successful model as active.

    Raises:
        Exception: The last exception encountered if all models exhaust retries.
    """
    config = retry_model.retry_config
    failures: list[RetryFailure] = []

    for variant in (
        variants_iter if variants_iter is not None else retry_model.variants()
    ):
        model = variant.get_active_model()
        try:
            result = fn(model)
            return result, failures, variant
        except config.retry_on as e:
            failures.append(RetryFailure(model=model, exception=e))

    # All models exhausted
    if failures:
        raise RetriesExhausted(failures)
    raise AssertionError("Unreachable: no models provided")  # pragma: no cover


async def with_retry_async(
    fn: Callable[["Model"], Awaitable[_ResultT]],
    retry_model: "RetryModel",
    *,
    variants_iter: AsyncIterator["RetryModel"] | None = None,
) -> tuple[_ResultT, list[RetryFailure], "RetryModel"]:
    """Execute an async function with retry logic across the RetryModel's models.

    Tries the active model first, then fallbacks. Each model gets its own
    full retry budget. Returns an updated RetryModel with the successful
    model set as active.

    Args:
        fn: Async function that takes a Model and returns a result.
        retry_model: The RetryModel containing models and retry config.
        variants_iter: An existing iterator to share a retry budget with streaming.

    Returns:
        A tuple of (result, failures, updated_retry_model).
        failures contains all failed attempts before success.
        The updated_retry_model has the successful model as active.

    Raises:
        Exception: The last exception encountered if all models exhaust retries.
    """
    config = retry_model.retry_config
    failures: list[RetryFailure] = []

    async for variant in (
        variants_iter if variants_iter is not None else retry_model.variants_async()
    ):
        model = variant.get_active_model()
        try:
            result = await fn(model)
            return result, failures, variant
        except config.retry_on as e:
            failures.append(RetryFailure(model=model, exception=e))

    # All models exhausted
    if failures:
        raise RetriesExhausted(failures)
    raise AssertionError("Unreachable: no models provided")  # pragma: no cover
