"""OpenAI error handling utilities."""

from openai import (
    APIConnectionError as OpenAIAPIConnectionError,
    APIResponseValidationError as OpenAIAPIResponseValidationError,
    APIStatusError as OpenAIAPIStatusError,
    APITimeoutError as OpenAIAPITimeoutError,
    AuthenticationError as OpenAIAuthenticationError,
    BadRequestError as OpenAIBadRequestError,
    ConflictError as OpenAIConflictError,
    InternalServerError as OpenAIInternalServerError,
    NotFoundError as OpenAINotFoundError,
    OpenAIError,
    PermissionDeniedError as OpenAIPermissionDeniedError,
    RateLimitError as OpenAIRateLimitError,
    UnprocessableEntityError as OpenAIUnprocessableEntityError,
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

    The OpenAI SDK only has dedicated subclasses for some status codes.
    Others (e.g. 402 Payment Required, returned by OpenAI-compatible
    providers such as DeepSeek for insufficient balance) surface as plain
    APIStatusError, so map those by status code and preserve the code on
    APIError instead of dropping it in the ProviderError catch-all.
    """
    if getattr(e, "status_code", None) == 402:
        return PaymentRequiredError
    return APIError


# Shared error mapping used by OpenAI Responses and Completions providers
OPENAI_ERROR_MAP: ProviderErrorMap = {
    OpenAIAuthenticationError: AuthenticationError,
    OpenAIPermissionDeniedError: PermissionError,
    OpenAINotFoundError: NotFoundError,
    OpenAIBadRequestError: BadRequestError,
    OpenAIUnprocessableEntityError: BadRequestError,
    OpenAIConflictError: BadRequestError,
    OpenAIRateLimitError: RateLimitError,
    OpenAIInternalServerError: ServerError,
    OpenAIAPITimeoutError: TimeoutError,
    OpenAIAPIConnectionError: ConnectionError,
    OpenAIAPIResponseValidationError: ResponseValidationError,
    OpenAIAPIStatusError: _map_api_status_error,
    OpenAIError: ProviderError,  # Catch-all for unknown OpenAI errors
}
