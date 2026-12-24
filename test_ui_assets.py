from io import BytesIO
from pathlib import Path

from PIL import Image

from main import avatar_url, make_avatar_image


def test_avatar_is_square_high_resolution_and_round():
    source = Image.new("RGB", (400, 300), "#4c73ff")
    data = BytesIO()
    source.save(data, format="PNG")
    avatar = make_avatar_image(data.getvalue(), size=112)
    assert avatar.size == (112, 112)
    assert avatar.mode == "RGBA"
    assert avatar.getpixel((0, 0))[3] == 0
    assert avatar.getpixel((56, 56))[3] == 255


def test_avatar_url_requests_high_resolution_discord_cdn():
    url = avatar_url({"id": "12345", "avatar": "a_testhash"})
    assert url.endswith(".gif?size=512")


def test_default_avatar_url_has_high_resolution_size():
    url = avatar_url({"id": "12345", "discriminator": "0"})
    assert "?size=512" in url


def test_minecraft_wallpaper_asset_is_included():
    from main import resource_path
    asset = resource_path("assets/winter_minecraft_background.png")
    assert asset.is_file()
    with Image.open(asset) as image:
        assert image.width >= 1600
        assert image.height >= 900


def test_window_is_configured_as_opaque_and_uses_background_layers():
    source = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    assert 'self.attributes("-alpha", 1.0)' in source
    assert 'self.attributes("-transparentcolor"' not in source
    assert 'def _create_wallpaper_layer' in source
    assert 'def _animate_backdrop' in source


def test_windows_build_includes_wallpaper_asset():
    project = Path(__file__).parent
    batch = (project / "build_windows.bat").read_text(encoding="utf-8")
    workflow = (project / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "winter_minecraft_background.png;assets" in batch
    assert "winter_minecraft_background.png;assets" in workflow
