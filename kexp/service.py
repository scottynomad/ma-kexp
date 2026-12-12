"""The web APIs we call (KEXP and Omny), each with its own throttler."""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import aiohttp
from music_assistant_models.errors import (
    MediaNotFoundError,
    ProviderUnavailableError,
    RateLimited,
    ResourceTemporarilyUnavailable,
    RetriesExhausted,
)

from music_assistant.helpers.throttle_retry import (
    ThrottlerManager,
    parse_retry_after,
    throttle_with_retries,
)

from .constants import API_RATE_LIMIT, API_RATE_PERIOD, API_RETRY_ATTEMPTS, API_TIMEOUT

if TYPE_CHECKING:
    from music_assistant import MusicAssistant

# What a request can still fail with after its retries.
SERVICE_ERRORS = (
    MediaNotFoundError,
    ProviderUnavailableError,
    ResourceTemporarilyUnavailable,
    RetriesExhausted,
)


class WebService:
    """A JSON web API we call, like KEXP's or Omny's."""

    def __init__(self, mass: MusicAssistant, logger: logging.Logger, name: str) -> None:
        """
        Set up the service.

        :param mass: The MusicAssistant instance, for its HTTP session.
        :param logger: The provider's logger.
        :param name: The service's name, for logs and errors.
        """
        self.mass = mass
        self.name = name
        self.logger = logger
        # while the service asks us to wait, calls fail right away instead of queueing up;
        # the provider falls back to what it's already showing or has cached
        self.throttler = ThrottlerManager(
            rate_limit=API_RATE_LIMIT,
            period=API_RATE_PERIOD,
            retry_attempts=API_RETRY_ATTEMPTS,
            foreground_waits_out_cooldown=False,
        )

    @throttle_with_retries
    async def get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """
        Fetch JSON from the service.

        :param url: The URL.
        :param params: The query parameters.
        :raises MediaNotFoundError: Nothing at that URL.
        :raises RateLimited: The service asked us to wait.
        :raises ResourceTemporarilyUnavailable: The service failed or didn't answer.
        :raises ProviderUnavailableError: The answer wasn't usable.
        """
        try:
            async with self.mass.http_session.get(
                url, params=params, timeout=API_TIMEOUT
            ) as response:
                if response.status == HTTPStatus.NOT_FOUND:
                    raise MediaNotFoundError(f"{self.name} has nothing at {url}")
                if response.status == HTTPStatus.TOO_MANY_REQUESTS:
                    raise RateLimited(
                        f"{self.name} asked to wait",
                        backoff_time=parse_retry_after(response.headers.get("Retry-After")),
                    )
                if response.status >= HTTPStatus.INTERNAL_SERVER_ERROR:
                    raise ResourceTemporarilyUnavailable(
                        f"{self.name} returned status {response.status}",
                        backoff_time=parse_retry_after(response.headers.get("Retry-After")),
                    )
                if response.status != HTTPStatus.OK:
                    raise ProviderUnavailableError(
                        f"{self.name} returned status {response.status} for {url}"
                    )
                data = await response.json()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise ResourceTemporarilyUnavailable(
                f"{self.name} did not answer: {str(err) or type(err).__name__}"
            ) from err
        except ValueError as err:
            raise ProviderUnavailableError(f"{self.name} sent no valid JSON: {err}") from err
        if not isinstance(data, dict):
            raise ProviderUnavailableError(f"{self.name} sent an unexpected answer for {url}")
        return data
