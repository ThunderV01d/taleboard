"""
Unit tests for image_provider: that IMAGE_PROVIDER picks which caller draws, on every call.

Replaces both callers' public functions with fakes that record what they were asked, so no API calls are made.
"""
import pytest

from taleboard.generation import fal_caller, image_provider, together_caller


@pytest.fixture
def calls(monkeypatch):
    """
    Swaps in fake generation functions on both callers, and clears IMAGE_PROVIDER.

    Returns:
        list[tuple] - (provider, kind, text, negative_text, options) for every call made.
    """
    made = []
    for name, module in (("fal", fal_caller), ("together", together_caller)):
        for kind in ("character", "background"):
            def fake(text, negative_text=None, _name=name, _kind=kind, **options):
                made.append((_name, _kind, text, negative_text, options))
                return f"{_name}-{_kind}".encode()
            monkeypatch.setattr(module, f"generate_{kind}_image", fake)
    monkeypatch.delenv(image_provider.PROVIDER_ENV, raising=False)
    return made


def test_fal_draws_by_default(calls):
    """
    Verifies that with IMAGE_PROVIDER unset, fal.ai draws both kinds of image.
    """
    assert image_provider.generate_character_image("a keeper") == b"fal-character"
    assert image_provider.generate_background_image("a lamp room") == b"fal-background"


@pytest.mark.parametrize("value", ["together", " Together "])
def test_together_can_be_chosen(calls, monkeypatch, value):
    """
    Verifies that IMAGE_PROVIDER=together (in any case, with stray spaces) has Together AI draw.
    """
    monkeypatch.setenv(image_provider.PROVIDER_ENV, value)

    assert image_provider.generate_character_image("a keeper") == b"together-character"
    assert image_provider.generate_background_image("a lamp room") == b"together-background"


def test_the_switch_is_read_on_every_call(calls, monkeypatch):
    """
    Verifies that changing IMAGE_PROVIDER takes effect from the next image.
    """
    image_provider.generate_background_image("one")
    monkeypatch.setenv(image_provider.PROVIDER_ENV, "together")
    image_provider.generate_background_image("two")

    assert [call[0] for call in calls] == ["fal", "together"]


def test_arguments_are_passed_on_as_they_are(calls):
    """
    Verifies that the prompt, negative prompt and every option reach the caller unchanged.
    """
    image_provider.generate_character_image("a keeper", "", reference_images=[b"ref"], seed=7)

    assert calls == [("fal", "character", "a keeper", "", {"reference_images": [b"ref"], "seed": 7})]


def test_an_unknown_provider_is_refused(calls, monkeypatch):
    """
    Verifies that an unknown IMAGE_PROVIDER raises rather than drawing with either provider.
    """
    monkeypatch.setenv(image_provider.PROVIDER_ENV, "replicate")

    with pytest.raises(ValueError, match="replicate"):
        image_provider.generate_background_image("a lamp room")
    assert calls == []


def test_the_engine_draws_through_the_switch():
    """
    Verifies that the generation engine's default generators are the switch's, not one provider's.
    """
    import inspect
    from taleboard.generation.engine import Generator

    defaults = {name: p.default for name, p in inspect.signature(Generator.__init__).parameters.items()}
    assert defaults["generate_character"] is image_provider.generate_character_image
    assert defaults["generate_background"] is image_provider.generate_background_image
    assert defaults["generate_prop"] is image_provider.generate_background_image
