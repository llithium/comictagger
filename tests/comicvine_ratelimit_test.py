"""How the Comic Vine talker copes with being told to slow down."""

from __future__ import annotations

import pytest
import requests

import comictalker.talkers.comicvine as cv
from comictalker.comictalker import RLCallBack, TalkerNetworkError
from comictalker.talker_utils import format_wait


class FakeClock:
    """Stands in for the time module, so waits take no real time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeResponse:
    def __init__(self, status: int, payload: object = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.content = b""

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


OK = {"status_code": 1, "results": {"id": 1}}
SLOW_DOWN = {"status_code": cv.CV_RATE_LIMIT_STATUS, "error": "Rate limit exceeded.  Slow down cowboy."}


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(cv, "time", fake)
    return fake


def answer(comicvine_api, monkeypatch, *responses: object) -> list[str]:
    queue = list(responses)
    calls: list[str] = []

    def request(url, params, *, api_key, timeout):
        calls.append(url)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(comicvine_api, "_request", request)
    return calls


def test_slow_down_reply_in_a_200_is_retried_after_a_wait(comicvine_api, monkeypatch, clock):
    calls = answer(comicvine_api, monkeypatch, FakeResponse(200, SLOW_DOWN), FakeResponse(200, OK))
    waits: list[tuple[float, float]] = []

    result = comicvine_api._get_url_content(
        "https://comicvine.gamespot.com/api/issue/4000-1/", {}, RLCallBack(lambda f, s: waits.append((f, s)), 1)
    )

    assert result == OK
    assert len(calls) == 2
    assert sum(clock.sleeps) == pytest.approx(cv.RATE_LIMIT_BACKOFF[0])
    # The countdown is reported about once a second, starting from the full wait.
    assert waits[0] == (cv.RATE_LIMIT_BACKOFF[0], 1)
    assert len(waits) == cv.RATE_LIMIT_BACKOFF[0]


def test_retry_after_header_is_honoured(comicvine_api, monkeypatch, clock):
    answer(comicvine_api, monkeypatch, FakeResponse(420, headers={"Retry-After": "42"}), FakeResponse(200, OK))

    assert comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {}) == OK
    assert sum(clock.sleeps) == pytest.approx(42)


def test_backoff_grows_then_gives_up_with_a_rate_limit_error(comicvine_api, monkeypatch, clock):
    responses = [FakeResponse(429) for _ in range(len(cv.RATE_LIMIT_BACKOFF) + 1)]
    calls = answer(comicvine_api, monkeypatch, *responses)

    with pytest.raises(TalkerNetworkError) as error:
        comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {})

    assert error.value.sub_code == 3
    assert len(calls) == len(cv.RATE_LIMIT_BACKOFF) + 1
    assert sum(clock.sleeps) == pytest.approx(sum(cv.RATE_LIMIT_BACKOFF))


def test_a_limit_hit_holds_back_the_next_request_too(comicvine_api, monkeypatch, clock):
    answer(comicvine_api, monkeypatch, FakeResponse(420), FakeResponse(200, OK), FakeResponse(200, OK))
    comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {})
    # Another lookup started during the wait (say, from the search panel) waits for what's left of it.
    clock.sleeps.clear()
    comicvine_api._block_until(clock.now + 20)

    comicvine_api._get_url_content("https://comicvine.gamespot.com/api/volume/4050-1/", {})

    assert sum(clock.sleeps) == pytest.approx(20)


def test_callback_can_cancel_a_wait(comicvine_api, monkeypatch, clock):
    calls = answer(comicvine_api, monkeypatch, FakeResponse(420), FakeResponse(200, OK))

    class Stopped(Exception):
        pass

    def stop(full: float, sleep: float) -> None:
        if full < cv.RATE_LIMIT_BACKOFF[0] - 2:
            raise Stopped

    with pytest.raises(Stopped):
        comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {}, RLCallBack(stop, 1))
    assert len(calls) == 1
    assert sum(clock.sleeps) < 5


def test_server_errors_and_timeouts_retry_with_short_pauses(comicvine_api, monkeypatch, clock):
    calls = answer(
        comicvine_api, monkeypatch, FakeResponse(503), requests.Timeout(), FakeResponse(502), FakeResponse(200, OK)
    )

    assert comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {}) == OK
    assert len(calls) == 4
    assert clock.sleeps == [2, 4, 8]


def test_timeouts_give_up_after_a_few_tries(comicvine_api, monkeypatch, clock):
    answer(comicvine_api, monkeypatch, *[requests.Timeout() for _ in range(cv.MAX_ATTEMPTS)])

    with pytest.raises(TalkerNetworkError) as error:
        comicvine_api._get_url_content("https://comicvine.gamespot.com/api/search/", {})
    assert error.value.sub_code == 4


@pytest.mark.parametrize(
    ("seconds", "text"), [(0, "0s"), (9.6, "10s"), (65, "1m 05s"), (3599, "59m 59s"), (3720, "1h 02m")]
)
def test_format_wait(seconds, text):
    assert format_wait(seconds) == text
