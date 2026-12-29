"""
Unit tests for fal_caller: the requests it sends, its trip through fal.ai's queue, and how it sorts fal.ai's errors.

Swaps in an HTTP client whose transport is a fake fal.ai queue, so no API calls are made and no API key is needed.
"""
import base64
import json

import httpx
import pytest

from taleboard.generation import fal_caller
from taleboard.generation.image_api import ContentRefusedError, RequestRejectedError

IMAGE = b"\x89PNG fake image bytes"
STATUS_URL = "https://queue.fal.run/fal-ai/flux-2/requests/abc/status"
RESPONSE_URL = "https://queue.fal.run/fal-ai/flux-2/requests/abc"
CANCEL_URL = "https://queue.fal.run/fal-ai/flux-2/requests/abc/cancel"


def _result(url: str | None = None) -> dict:
    """
    A fal.ai result holding one image as a data URI (or at the given URL).
    """
    return {
        "images": [{"url": url or "data:image/png;base64," + base64.b64encode(IMAGE).decode("ascii")}],
        "has_nsfw_concepts": [False],
    }


class _FakeFal:
    """
    Fake fal.ai queue: answers each submit with the next prepared answer, then polls and fetches.

    Attributes:
        submits: list[httpx.Response] - Answers to successive submits; a 200 queues the request.
        pending_polls: int - Polls answered IN_QUEUE before COMPLETED (per request).
        result: httpx.Response - Answer to the result fetch.
        requests: list[httpx.Request] - Every request made, in order.
    """
    def __init__(self, submits=None, pending_polls=0, result=None):
        self.submits = list(submits or [])
        self.pending_polls = pending_polls
        self.result = result or httpx.Response(200, json=_result())
        self.requests = []
        self._polls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if request.method == "POST":
            self._polls = 0
            answer = self.submits.pop(0) if self.submits else httpx.Response(200)
            if answer.status_code != 200:
                return answer
            return httpx.Response(200, json={
                "request_id": "abc", "status_url": STATUS_URL, "response_url": RESPONSE_URL, "cancel_url": CANCEL_URL,
            })
        if url == STATUS_URL:
            self._polls += 1
            return httpx.Response(200, json={"status": "IN_QUEUE" if self._polls <= self.pending_polls else "COMPLETED"})
        if url == RESPONSE_URL:
            return self.result
        if url == CANCEL_URL:
            return httpx.Response(202)
        return httpx.Response(404)

    def submitted(self) -> list[httpx.Request]:
        """
        The submit requests made, in order.
        """
        return [r for r in self.requests if r.method == "POST"]


@pytest.fixture
def fal(monkeypatch):
    """
    Installs a fake fal.ai queue, and makes every wait instant. Tests set its answers before calling.

    Returns:
        _FakeFal - The fake queue.
    """
    fake = _FakeFal()
    client = httpx.Client(base_url=fal_caller.QUEUE_URL, transport=httpx.MockTransport(fake))
    monkeypatch.setattr(fal_caller, "_get_client", lambda: client)
    monkeypatch.setattr(fal_caller, "RETRY_BACKOFF_S", 0.0)
    monkeypatch.setattr(fal_caller, "POLL_INTERVAL_S", 0.0)
    return fake


def test_a_background_is_drawn_from_its_prompt_alone(fal):
    """
    Verifies that a background without references goes to the text-to-image endpoint at the background size, asks for an inline PNG, and comes back decoded.
    """
    assert fal_caller.generate_background_image("a lamp room") == IMAGE

    (submit,) = fal.submitted()
    body = json.loads(submit.content)
    assert submit.url.path == "/" + fal_caller.TEXT_TO_IMAGE_ENDPOINT
    assert body["image_size"] == {"width": fal_caller.BACKGROUND_WIDTH, "height": fal_caller.BACKGROUND_HEIGHT}
    assert body["output_format"] == "png"
    assert body["sync_mode"] is True
    assert "image_urls" not in body


def test_references_go_to_the_edit_endpoint_as_data_uris(fal):
    """
    Verifies that a character drawn from a reference goes to the edit endpoint at the character size, with the reference inline.
    """
    fal_caller.generate_character_image("a keeper", reference_images=[b"ref"])

    body = json.loads(fal.submitted()[0].content)
    assert fal.submitted()[0].url.path == "/" + fal_caller.EDIT_ENDPOINT
    assert body["image_size"] == {"width": fal_caller.CHARACTER_WIDTH, "height": fal_caller.CHARACTER_HEIGHT}
    assert body["image_urls"] == ["data:image/png;base64," + base64.b64encode(b"ref").decode("ascii")]


def test_fal_defaults_are_left_alone(fal):
    """
    Verifies that steps, guidance, seed, acceleration and the safety checker are left out unless asked for, so fal.ai's defaults apply.
    """
    fal_caller.generate_background_image("a lamp room")

    body = json.loads(fal.submitted()[0].content)
    for field in ("num_inference_steps", "guidance_scale", "seed", "acceleration", "enable_safety_checker", "negative_prompt"):
        assert field not in body


def test_the_status_is_polled_until_done(fal):
    """
    Verifies that the result is only fetched once the status says it's done.
    """
    fal.pending_polls = 3

    assert fal_caller.generate_background_image("a lamp room") == IMAGE
    assert [str(r.url) for r in fal.requests].count(STATUS_URL) == 4


def test_a_rate_limit_is_retried(fal):
    """
    Verifies that a 429 is submitted again, and that the call succeeds once the errors stop.
    """
    fal.submits = [httpx.Response(429), httpx.Response(429)]

    assert fal_caller.generate_background_image("a lamp room") == IMAGE
    assert len(fal.submitted()) == 3


def test_a_dropped_connection_is_retried(monkeypatch, fal):
    """
    Verifies that a transport error (a stall or a dropped connection) is submitted again.
    """
    failures = iter([httpx.ConnectTimeout("stalled")])
    real = fal_caller._run

    def flaky(*args, **kwargs):
        error = next(failures, None)
        if error:
            raise error
        return real(*args, **kwargs)
    monkeypatch.setattr(fal_caller, "_run", flaky)

    assert fal_caller.generate_background_image("a lamp room") == IMAGE


def test_a_persistent_server_error_fails_the_delivery(fal):
    """
    Verifies that a 5xx still coming back after every retry is raised as it is (failing the delivery, not the layer), after waiting longer each time.
    """
    fal.submits = [httpx.Response(503)] * (fal_caller.RETRIES + 1)
    waits = []

    with pytest.raises(fal_caller._Retryable):
        fal_caller._generate_with_retry(fal_caller.TEXT_TO_IMAGE_ENDPOINT, {}, sleep=waits.append)
    assert len(fal.submitted()) == fal_caller.RETRIES + 1
    assert waits == [fal_caller.RETRY_BACKOFF_S * n for n in range(1, fal_caller.RETRIES + 1)]


def test_a_stall_times_out_and_is_cancelled(fal):
    """
    Verifies that a request still not done at the deadline is cancelled and raises TimeoutError.
    """
    fal.pending_polls = 10**6
    now = iter(range(0, 10**6, 30))

    with pytest.raises(TimeoutError):
        fal_caller._run(fal_caller.TEXT_TO_IMAGE_ENDPOINT, {}, sleep=lambda s: None, clock=lambda: next(now))
    assert str(fal.requests[-1].url) == CANCEL_URL


@pytest.mark.parametrize("refusal", [
    httpx.Response(422, json={"detail": [{"type": "content_policy_violation", "msg": "flagged"}]}),
    httpx.Response(422, json={"detail": "flagged", "error_type": "content_policy_violation"}),
    httpx.Response(422, headers={"x-fal-error-type": "content_policy_violation"}, text="flagged"),
])
def test_a_content_refusal_is_never_retried(fal, refusal):
    """
    Verifies that a 422 content-policy refusal raises ContentRefusedError at once, wherever fal.ai names its type.
    """
    fal.submits = [refusal]

    with pytest.raises(ContentRefusedError):
        fal_caller.generate_background_image("a lamp room")
    assert len(fal.submitted()) == 1


def test_a_refusal_found_on_fetching_the_result_is_a_refusal_too(fal):
    """
    Verifies that a refusal fal.ai only reports once the request has run (on the result fetch) is still a ContentRefusedError.
    """
    fal.result = httpx.Response(422, json={"detail": [{"type": "content_policy_violation"}]})

    with pytest.raises(ContentRefusedError):
        fal_caller.generate_background_image("a lamp room")


def test_another_422_rejects_that_image_only(fal):
    """
    Verifies that a 422 that isn't a content refusal raises RequestRejectedError at once.
    """
    fal.submits = [httpx.Response(422, json={"detail": [{"type": "value_error", "msg": "bad size"}]})]

    with pytest.raises(RequestRejectedError):
        fal_caller.generate_background_image("a lamp room")
    assert len(fal.submitted()) == 1


def test_a_bad_key_fails_the_delivery(fal):
    """
    Verifies that a 401 isn't retried or turned into a per-layer failure -- it's raised as an HTTP error.
    """
    fal.submits = [httpx.Response(401)]

    with pytest.raises(httpx.HTTPStatusError):
        fal_caller.generate_background_image("a lamp room")


@pytest.mark.parametrize("result", [
    {},
    {"images": []},
    {"images": [{"url": "data:image/png;base64,not base64!"}]},
    _result("https://v3.fal.media/files/abc.png"),
])
def test_a_malformed_result_rejects_that_image(fal, result):
    """
    Verifies that a result without an inline image raises RequestRejectedError -- and that a hosted URL is never fetched.
    """
    fal.result = httpx.Response(200, json=result)

    with pytest.raises(RequestRejectedError):
        fal_caller.generate_background_image("a lamp room")
    assert not any("fal.media" in str(r.url) for r in fal.requests)
