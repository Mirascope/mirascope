"""Anthropic error handling utilities."""

from anthropic import (
    AnthropicError,
    APIConnectionError as AnthropicAPIConnectionError,
    APIResponseValidationError as AnthropicAPIResponseValidationError,
    APIStatusError as AnthropicAPIStatusError,
    APITimeoutError as AnthropicAPITimeoutError,
    AuthenticationError as AnthropicAuthenticationError,
    BadRequestError as AnthropicBadRequestError,
    ConflictError as AnthropicConflictError,
    InternalServerError as AnthropicInternalServerError,
    NotFoundError as AnthropicNotFoundError,
    PermissionDeniedError as AnthropicPermissionDeniedError,
    RateLimitError as AnthropicRateLimitError,
    UnprocessableEntityError as AnthropicUnprocessableEntityError,
)

from ....exceptions import (
    APIError,
    AuthenticationError,
    BadRequestError,
    ConnectionError,
    NotFoundError,
    PaymentRequiredError,
    PermissionError,
    ProviderError,
    RateLimitError,
    ResponseValidationError,
    ServerError,
    TimeoutError,
)
from ...base import ProviderErrorMap


def _map_api_status_error(e: Exception) -> type[ProviderError]:
    """Map generic APIStatusError by status code.

    The Anthropic SDK only has dedicated subclasses for some status codes.
    Others (e.g. 402 Payment Required) surface as plain APIStatusError, so
    map those by status code and preserve the code on APIError instead of
    dropping it in the ProviderError catch-all.
    """
    if getattr(e, "status_code", None) == 402:
        return PaymentRequiredError
    return APIError


# Shared error mapping used by both AnthropicProvider and AnthropicBetaProvider
ANTHROPIC_ERROR_MAP: ProviderErrorMap = {
    AnthropicAuthenticationError: AuthenticationError,
    AnthropicPermissionDeniedError: PermissionError,
    AnthropicBadRequestError: BadRequestError,
    AnthropicUnprocessableEntityError: BadRequestError,
    AnthropicNotFoundError: NotFoundError,
    AnthropicConflictError: BadRequestError,
    AnthropicRateLimitError: RateLimitError,
    AnthropicInternalServerError: ServerError,
    AnthropicAPITimeoutError: TimeoutError,
    AnthropicAPIConnectionError: ConnectionError,
    AnthropicAPIResponseValidationError: ResponseValidationError,
    AnthropicAPIStatusError: _map_api_status_error,
    AnthropicError: ProviderError,  # Catch-all for unknown Anthropic errors
}
