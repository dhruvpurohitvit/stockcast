"""Read the source API page by page, and survive its failures."""

import random
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import httpx

RETRYABLE = frozenset({429, 500, 502, 503, 504})


def no_events(kind: str, **details) -> None:
    """Used when nobody is watching the run."""


class SourceUnavailable(RuntimeError):
    """The source kept failing. Safe to try again later."""


class BadRequest(RuntimeError):
    """The request itself is wrong. Trying again cannot help."""


# slots: one small object per page, with no per-object dictionary.
@dataclass(frozen=True, slots=True)
class Page:
    records: list[dict]
    retries: int
    seconds: float


class SourceClient:
    def __init__(
        self,
        http: httpx.Client,
        page_size: int = 1000,
        max_retries: int = 5,
        base_delay: float = 0.1,
        max_delay: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
        notify: Callable[..., None] = no_events,
    ):
        self.http = http
        self.page_size = page_size
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.sleep = sleep  # injected so tests do not wait
        self.notify = notify

    def _delay(self, attempt: int, response: httpx.Response | None) -> float:
        """Wait as long as the server asks. Otherwise wait a random, growing time.

        The randomness matters with many clients: without it, all of them would retry
        at the same moment and knock the source over again.
        """
        asked = response.headers.get("Retry-After") if response is not None else None
        try:
            return min(max(float(asked), 0.0), self.max_delay) if asked else self._backoff(attempt)
        except ValueError:  # Retry-After may also be a date
            return self._backoff(attempt)

    def _backoff(self, attempt: int) -> float:
        return random.uniform(0, min(self.base_delay * 2**attempt, self.max_delay))

    def get(self, path: str, params: dict, label: str) -> Page:
        """One request, retried until it works, cannot work, or has been tried enough."""
        started = time.monotonic()
        problem = ""
        for attempt in range(self.max_retries + 1):
            response = None
            try:
                response = self.http.get(path, params=params)
                if response.status_code == 200:
                    # A body cut off halfway is not valid JSON and raises ValueError below.
                    body = response.json()
                    records = body["records"] if isinstance(body, dict) else body
                    return Page(records, attempt, time.monotonic() - started)
                if response.status_code not in RETRYABLE:
                    raise BadRequest(f"HTTP {response.status_code}: {response.text[:200]}")
                problem = f"HTTP {response.status_code}"
            except httpx.TransportError as error:
                problem = f"{type(error).__name__}: {error}"
            except ValueError:
                problem = "incomplete response"
            if attempt < self.max_retries:
                wait = self._delay(attempt, response)
                self.notify("retry", page=label, problem=problem, wait=round(wait, 2))
                self.sleep(wait)
        raise SourceUnavailable(f"gave up after {self.max_retries} retries: {problem}")

    def fetch(self, after: int, until: str) -> Page:
        params = {"after": after, "until": until, "limit": self.page_size}
        return self.get("/records", params, label=f"after {after:,}")

    def pages(self, after: int, until: str) -> Iterator[Page]:
        """Yield pages one at a time, so memory use is one page and not the whole history.

        Each request asks for rows after the last id seen. Paging by row number would
        skip or repeat rows if the source changed between two requests.
        """
        while True:
            page = self.fetch(after, until)
            if page.records:
                yield page
                after = page.records[-1]["record_id"]
            if len(page.records) < self.page_size:
                return
