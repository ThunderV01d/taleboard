"""
Unit test that switching image provider leaves every layer up to date -- so moving from Together AI to fal.ai (or back) never makes the editor ask for anything to be drawn again, or pays for it.

Draws a background, a character pose and a prop with IMAGE_PROVIDER=together, then switches to fal and checks each layer: still up to date, its image key unchanged, and asking for it again draws nothing. Both callers are faked, so no API calls are made.
"""
import io

import pytest
from PIL import Image

from taleboard.generation import fal_caller, image_provider, together_caller
from taleboard.generation.engine import Generator
from taleboard.schema.enums import Facing, Orientation, ShotSize, TimeOfDay
from taleboard.schema.layers import BackgroundLayer, CharacterLayer, PropLayer
from taleboard.schema.storyboard import Character, Location, Prop, Scene, Shot

PID = "p1"


def _png(colour: tuple, mode: str = "RGB") -> bytes:
    """
    A small solid image, as PNG bytes.
    """
    buffer = io.BytesIO()
    Image.new(mode, (8, 8), colour).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeStore:
    """
    Keeps images in a dict.
    """
    def __init__(self):
        self.images: dict[str, bytes] = {}

    def get_image(self, s3_key: str) -> bytes | None:
        return self.images.get(s3_key)

    def put_image(self, s3_key: str, image: bytes) -> None:
        self.images[s3_key] = image

    def save_entry_image(self, project_id: str, entry, slot: str) -> None:
        pass


@pytest.fixture
def draws(monkeypatch):
    """
    Fakes both providers' generation functions, each recording which provider drew.

    Returns:
        list[str] - The provider of every image drawn, in order.
    """
    made = []
    for name, module in (("fal", fal_caller), ("together", together_caller)):
        def fake(text, negative_text=None, _name=name, **options):
            made.append(_name)
            return _png((200, 40, 40))
        monkeypatch.setattr(module, "generate_character_image", fake)
        monkeypatch.setattr(module, "generate_background_image", fake)
    return made


@pytest.mark.parametrize("layer", [
    BackgroundLayer(facing=Facing.EAST),
    CharacterLayer(character_id="mara", orientation=Orientation.LEFT, action="waving"),
    PropLayer(prop_id="lamp", orientation=Orientation.RIGHT),
])
def test_switching_provider_leaves_layers_up_to_date(draws, monkeypatch, layer):
    """
    Verifies that a layer drawn by Together AI is still up to date once fal.ai is the provider, keeps its image key, records nothing of the provider, and isn't drawn again.

    Arguments:
        layer: GeneratedLayer - A background, character or prop layer.
    """
    store = FakeStore()
    generator = Generator(PID, store, remove_background=lambda image: _png((200, 40, 40, 255), "RGBA"))
    scene = Scene(location_id="lighthouse", time_of_day=TimeOfDay.NIGHT)
    shot = Shot(scene_id=scene.id, shot_size=ShotSize.MEDIUM, details="the lamp lit")
    location = Location(id="lighthouse", name="Lighthouse", description="the lamp room of a lighthouse")
    characters = {"mara": Character(id="mara", name="Mara", description="a lighthouse keeper in an oilskin coat")}
    props = {"lamp": Prop(id="lamp", name="Lamp", description="a brass storm lantern")}
    entry = {"background": location, "character": characters["mara"], "prop": props["lamp"]}[layer.type]

    monkeypatch.setenv(image_provider.PROVIDER_ENV, "together")
    drawn = generator.generate_layer(layer, shot, scene, location, characters, props)
    assert draws and set(draws) == {"together"}

    monkeypatch.setenv(image_provider.PROVIDER_ENV, "fal")
    context = shot.generation_context(scene)
    assert drawn.needs_regeneration(context, entry) is False
    assert drawn.changes(context, entry) is None
    recorded = drawn.last_generated_params.model_dump_json().lower()
    assert not any(word in recorded for word in ("fal", "together", "flux", "provider"))

    again = generator.generate_layer(layer, shot, scene, location, characters, props)
    assert again.image == drawn.image
    assert "fal" not in draws
