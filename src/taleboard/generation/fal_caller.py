"""
Manages FLUX.2 [dev] calls to fal.ai, through its queue: a request is submitted, its status polled until it's done, and its result fetched.

Used by the generation engine (through image_provider).

Results come back inline (sync_mode), as data URIs -- so no image is ever left at a fal.ai URL, or kept in its request history.

Attributes:
    QUEUE_URL: str - fal.ai's queue API.
    TEXT_TO_IMAGE_ENDPOINT: str - fal.ai endpoint for FLUX.2 [dev] drawn from a prompt alone.
    EDIT_ENDPOINT: str - fal.ai endpoint for FLUX.2 [dev] drawn from a prompt and reference images.
    ACCELERATION: str | None - fal.ai's acceleration level ("none", "regular" or "high"). None leaves it at fal.ai's default ("regular").
    HTTP_TIMEOUT: httpx.Timeout - Timeout of each single HTTP call (a submit, a poll or a fetch).
    REQUEST_TIMEOUT_S: float - How long one image may take, from submit to result, before it's treated as a stall.
    POLL_INTERVAL_S: float - How long to wait between status polls.
    RETRIES: int - Number of times a rate-limited or failed request is submitted again before giving up.
    RETRY_BACKOFF_S: float - How long to wait before the first retry (longer each time after).
    _client: httpx.Client - An HTTP client for fal.ai's queue.
"""
import base64
import logging
import os
import time

import httpx

from taleboard.generation.image_api import BACKGROUND_HEIGHT, BACKGROUND_WIDTH, CHARACTER_HEIGHT, CHARACTER_WIDTH, ContentRefusedError, RequestRejectedError

QUEUE_URL = "https://queue.fal.run"
TEXT_TO_IMAGE_ENDPOINT = "fal-ai/flux-2"
EDIT_ENDPOINT = "fal-ai/flux-2/edit"
ACCELERATION: str | None = None

# Text-to-image took 10s and an edit from one reference 22s (probe, 2026-12-27). Kept at Together's 2 minutes until there are more numbers
HTTP_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
REQUEST_TIMEOUT_S = 120.0
POLL_INTERVAL_S = 1.0

RETRIES = 4
RETRY_BACKOFF_S = 5.0

_client: httpx.Client | None = None

def _get_client() -> httpx.Client:
    """
    Lazily constructs the HTTP client on first real use, rather than at import time (so importing needs no key).

    Returns:
        httpx.Client - An HTTP client for fal.ai's queue, sending the key from FAL_KEY.
    """
    global _client
    if _client is None:
        _client = httpx.Client(
            base_url=QUEUE_URL,
            timeout=HTTP_TIMEOUT,
            headers={"Authorization": f"Key {os.environ['FAL_KEY']}"},
        )
    return _client

def _data_uri(image: bytes) -> str:
    """
    A reference image in the form fal.ai's image_urls accepts inline (confirmed by the probe), so it never needs a URL of its own.
    """
    return "data:image/png;base64," + base64.b64encode(image).decode("ascii")

class _Retryable(RuntimeError):
    """
    A failure worth submitting the request again for: a rate limit or a server error.
    """

def _is_content_refusal(response: httpx.Response) -> bool:
    """
    Tells a content-policy refusal apart from fal.ai's other 422s (a request that failed validation), by the error type it names.

    fal.ai can name it in any of three places: an x-fal-error-type header, a top-level error_type, or the type of an item in detail.

    Arguments:
        response: httpx.Response - The 422 fal.ai answered with.

    Returns:
        bool - True if the prompt was refused for its content.
    """
    if response.headers.get("x-fal-error-type") == "content_policy_violation":
        return True
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    if body.get("error_type") == "content_policy_violation":
        return True
    detail = body.get("detail")
    return isinstance(detail, list) and any(
        isinstance(item, dict) and item.get("type") == "content_policy_violation" for item in detail
    )

def _check(response: httpx.Response) -> dict:
    """
    The JSON body of one of fal.ai's answers, or the error it stands for.

    Arguments:
        response: httpx.Response - A submit, poll or fetch answer.

    Returns:
        dict - The answer's JSON body.

    Raises:
        _Retryable - For a rate limit (429) or a server error (5xx).
        ContentRefusedError - For a 422 refusing the prompt for its content.
        RequestRejectedError - For any other 422: this one request can't be drawn.
        httpx.HTTPStatusError - For anything else (a bad key, a wrong endpoint) -- fails the delivery, which is retried.
    """
    if response.status_code == 429 or response.status_code >= 500:
        raise _Retryable(f"fal.ai answered {response.status_code}")
    if response.status_code == 422:
        if _is_content_refusal(response):
            raise ContentRefusedError("fal.ai refused to draw this prompt under its safety policy")
        raise RequestRejectedError(f"fal.ai rejected the request: {response.text[:500]}")
    response.raise_for_status()
    return response.json()

def _run(endpoint: str, arguments: dict, sleep=time.sleep, clock=time.monotonic) -> dict:
    """
    One trip through fal.ai's queue: submit the request, poll its status until it's done, then fetch its result.

    Arguments:
        endpoint: str - fal.ai endpoint to submit to.
        arguments: dict - The request's input.
        sleep: time.sleep - Sleep function (for waiting between polls).
        clock: time.monotonic - Clock (for the stall deadline).

    Returns:
        dict - The request's result.

    Raises:
        TimeoutError - If the image isn't done by REQUEST_TIMEOUT_S (it's cancelled, in case it's still queued).
    """
    client = _get_client()
    request = _check(client.post(f"/{endpoint}", json=arguments))
    deadline = clock() + REQUEST_TIMEOUT_S
    # The status and result live at URLs fal.ai hands back, which aren't always under the endpoint's own path
    while _check(client.get(request["status_url"]))["status"] != "COMPLETED":
        if clock() > deadline:
            try:
                client.put(request["cancel_url"])
            except httpx.HTTPError:
                pass  # Best effort: a request already being drawn can't be cancelled anyway
            raise TimeoutError(f"fal.ai hadn't drawn the image after {REQUEST_TIMEOUT_S:.0f}s")
        sleep(POLL_INTERVAL_S)
    return _check(client.get(request["response_url"]))

def _generate_with_retry(endpoint: str, arguments: dict, sleep=time.sleep) -> dict:
    """
    Low-level generation call, submitting the request again on a rate limit, a server error or a dropped connection.

    A refusal or rejection is raised at once, without retrying. Still failing after every retry, the last error is raised as it is -- fal.ai being down fails the delivery, which is retried later, rather than every layer of the job.

    Arguments:
        endpoint: str - fal.ai endpoint to submit to.
        arguments: dict - The request's input.
        sleep: time.sleep - Sleep function (for waiting between retries and polls).

    Returns:
        dict - The request's result.
    """
    for attempt in range(RETRIES + 1):
        try:
            start = time.monotonic()
            result = _run(endpoint, arguments, sleep)
            logging.getLogger(__name__).info("fal.ai generation took %.1fs", time.monotonic() - start)
            return result
        except (_Retryable, httpx.TransportError) as e:
            if attempt == RETRIES:
                raise
            logging.getLogger(__name__).warning("fal.ai failed (attempt %d), retrying: %s", attempt + 1, e)
            sleep(RETRY_BACKOFF_S * (attempt + 1))

def _decode_image(result: dict) -> bytes:
    """
    The image in a fal.ai result, decoded from its data URI.

    Arguments:
        result: dict - The request's result.

    Returns:
        bytes - The generated image.

    Raises:
        RequestRejectedError - If the result holds no image as a data URI (that one image failed; a hosted URL is never fetched).
    """
    try:
        header, data = result["images"][0]["url"].split(",", 1)
        if not header.startswith("data:"):
            raise ValueError(f"not a data URI: {header[:40]}")
        return base64.b64decode(data, validate=True)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
        raise RequestRejectedError("fal.ai's answer held no image") from e

def _generate_image(
        text: str,
        negative_text: str | None,
        width: int,
        height: int,
        steps: int | None,
        guidance_scale: float | None,
        seed: int | None,
        reference_images: list[bytes] | None = None,
) -> bytes:
    """
    Shared call to generate images from prompts -- from the prompt alone, or (with reference images) through the edit endpoint.

    Arguments:
        text: str - Prompt to be used to generate images.
        negative_text: str - Unused: FLUX.2 takes no negative prompt, and fal.ai has no field for one ("" everywhere today).
        width: int - Width of the generated image.
        height: int - Height of the generated image.
        steps: int - Number of inference steps. None leaves it at fal.ai's default.
        guidance_scale: float - Guidance scale for prompt adherence. None leaves it at fal.ai's default.
        seed: int - Seed for reproducibility.
        reference_images: list[bytes] - Reference images to be included in the prompt (optionally). Defaults to None.

    Returns:
        bytes - Generated image (in bytes).
    """
    arguments: dict = {
        "prompt": text,
        "image_size": {"width": width, "height": height},  # Always explicit: the edit endpoint would otherwise follow image 1's size
        "num_images": 1,
        "output_format": "png",  # Background removal expects a PNG
        "sync_mode": True,
    }
    if steps is not None:
        arguments["num_inference_steps"] = steps
    if guidance_scale is not None:
        arguments["guidance_scale"] = guidance_scale
    if seed is not None:
        arguments["seed"] = seed
    if ACCELERATION is not None:
        arguments["acceleration"] = ACCELERATION
    endpoint = TEXT_TO_IMAGE_ENDPOINT
    if reference_images:
        endpoint = EDIT_ENDPOINT
        arguments["image_urls"] = [_data_uri(image) for image in reference_images]
    return _decode_image(_generate_with_retry(endpoint, arguments))

def generate_character_image(
    text: str,
    negative_text: str | None = None,
    steps: int | None = None,
    guidance_scale: float | None = None,
    seed: int | None = None,
    reference_images: list[bytes] | None = None,
) -> bytes:
    """
    Generates one character cutout image from a text prompt.

    Calls _generate_image function with character-specific arguments passed.

    Arguments:
        text: str - Prompt to be used to generate character images.
        negative_text: str - Negative prompt (unused by fal.ai -- see _generate_image).
        steps: int - Number of inference steps.
        guidance_scale: float - Guidance scale for prompt adherence.
        seed: int - Seed for reproducibility.
        reference_images: list[bytes] - Character reference images to be included in the prompt (optionally). Defaults to None.

    Returns:
        bytes - Generated character image file (in bytes).
    """
    return _generate_image(
        text, negative_text, CHARACTER_WIDTH, CHARACTER_HEIGHT, steps, guidance_scale, seed, reference_images
    )

def generate_background_image(
    text: str,
    negative_text: str | None = None,
    steps: int | None = None,
    guidance_scale: float | None = None,
    seed: int | None = None,
    reference_images: list[bytes] | None = None,
) -> bytes:
    """
    Generates one background image from a text prompt.
    
    Calls _generate_image function with background-specific arguments passed.

    Arguments:
        text: str - Prompt to be used to generate background images.
        negative_text: str - Negative prompt (unused by fal.ai -- see _generate_image).
        steps: int - Number of inference steps.
        guidance_scale: float - Guidance scale for prompt adherence.
        seed: int - Seed for reproducibility.
        reference_images: list[bytes] - Location master plate to be included in the prompt (optionally). Defaults to None (for the master plate itself).

    Returns:
        bytes - Generated background image file (in bytes).
    """
    return _generate_image(
        text, negative_text, BACKGROUND_WIDTH, BACKGROUND_HEIGHT, steps, guidance_scale, seed, reference_images
    )