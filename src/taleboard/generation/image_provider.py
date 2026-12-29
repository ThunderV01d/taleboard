"""
Picks which provider draws the images -- fal.ai or Together AI -- by the IMAGE_PROVIDER environment variable.

Both draw the same model (FLUX.2 [dev]) behind the same functions, so nothing above this module knows which is active. Neither an image's key nor a layer's last_generated_params records the provider either, so switching leaves every layer up to date.

The variable is read on every call, so a switch takes effect from the next image, without a restart.

Attributes:
    PROVIDER_ENV: str - Environment variable naming the provider ("fal" or "together").
    DEFAULT_PROVIDER: str - Provider used when PROVIDER_ENV isn't set.
    _CALLERS: dict - Each provider's caller module, by name.
"""
import os

from taleboard.generation import fal_caller, together_caller

PROVIDER_ENV = "IMAGE_PROVIDER"
DEFAULT_PROVIDER = "fal"

_CALLERS = {"fal": fal_caller, "together": together_caller}

def _caller():
    """
    The active provider's caller module.

    Returns:
        module - fal_caller or together_caller.

    Raises:
        ValueError - If PROVIDER_ENV names no known provider (fails the delivery, rather than drawing with the wrong one).
    """
    name = os.environ.get(PROVIDER_ENV, DEFAULT_PROVIDER).strip().lower()
    try:
        return _CALLERS[name]
    except KeyError:
        raise ValueError(f"{PROVIDER_ENV} is {name!r}, expected one of: {', '.join(sorted(_CALLERS))}") from None

def generate_character_image(text: str, negative_text: str | None = None, **options) -> bytes:
    """
    Generates one character cutout image from a text prompt, with the active provider.

    Arguments:
        text: str - Prompt to be used to generate character images.
        negative_text: str - Negative prompt to be used to generate character images.
        options: dict - steps, guidance_scale, seed and reference_images, passed on as they are.

    Returns:
        bytes - Generated character image file (in bytes).
    """
    return _caller().generate_character_image(text, negative_text, **options)

def generate_background_image(text: str, negative_text: str | None = None, **options) -> bytes:
    """
    Generates one background (or prop) image from a text prompt, with the active provider.

    Arguments:
        text: str - Prompt to be used to generate background images.
        negative_text: str - Negative prompt to be used to generate background images.
        options: dict - steps, guidance_scale, seed and reference_images, passed on as they are.

    Returns:
        bytes - Generated background image file (in bytes).
    """
    return _caller().generate_background_image(text, negative_text, **options)
