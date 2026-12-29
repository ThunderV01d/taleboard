"""
Integration test for fal_caller against real fal.ai: one image drawn from a prompt alone, and one drawn from it as a reference.

Two real (paid) generations, about $0.05: a 1024x1024 text-to-image ($0.012) and a 640x2048 edit with one reference ($0.036 -- fal.ai rounds the 1.25 MP output up to 2, and bills the reference as 1 more). Skipped when FAL_KEY isn't set. Run with: pytest tests/integration/generation/test_fal_caller_live.py -m integration -s

Checks that each comes back as a PNG at the size asked for, and prints how long each took. The images are written to the output folder for looking at.

Attributes:
    OUTPUT_DIR: Path - Folder the images are written to (git-ignored).
"""
import io
import os
import time
from pathlib import Path

import pytest
from PIL import Image

from taleboard.generation import fal_caller

OUTPUT_DIR = Path(__file__).parent / "output" / "fal"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("FAL_KEY"), reason="needs a fal.ai API key (FAL_KEY)"),
]


def _check(image: bytes, size: tuple[int, int], name: str) -> None:
    """
    Asserts the image is a PNG of the given size, and writes it to the output folder.
    """
    opened = Image.open(io.BytesIO(image))
    assert opened.format == "PNG"
    assert opened.size == size
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / name).write_bytes(image)


def test_a_background_and_a_character_drawn_from_it():
    """
    Verifies that fal.ai draws a background from a prompt alone, then a character from it as a reference, each a PNG at the caller's size.
    """
    start = time.monotonic()
    background = fal_caller.generate_background_image(
        "rough pencil sketch of the round lamp room at the top of a lighthouse, monochrome, filling full frame"
    )
    print(f"\nText-to-image: {time.monotonic() - start:.1f}s")
    _check(background, (fal_caller.BACKGROUND_WIDTH, fal_caller.BACKGROUND_HEIGHT), "background.png")

    start = time.monotonic()
    character = fal_caller.generate_character_image(
        "rough pencil sketch of an old lighthouse keeper in an oilskin coat, standing, neutral relaxed pose, full body "
        "head to toe, on a plain white background, in the drawing style of image 1",
        reference_images=[background],
    )
    print(f"Edit with one reference: {time.monotonic() - start:.1f}s")
    _check(character, (fal_caller.CHARACTER_WIDTH, fal_caller.CHARACTER_HEIGHT), "character.png")
