import base64
from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin

from reporelay.resources import image_url, outline, skill
from reporelay.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    private = tmp_path / "state"
    private.mkdir()
    return Workspace(root, private)


def test_skill(ws):
    folder = ws.root / "skills" / "review-1"
    folder.mkdir(parents=True)
    file = folder / "SKILL.md"
    file.write_text("审查步骤\n")
    assert skill(ws, "review-1") == "审查步骤\n"
    for name in ("../review-1", "/tmp", ".hidden", "a/b", "x\\y", ".."):
        with pytest.raises(ValueError):
            skill(ws, name)
    for text in ["  ", "bad\0input", "x" * 32769]:
        file.write_text(text)
        with pytest.raises(ValueError):
            skill(ws, "review-1")
    (folder.parent / "linked").symlink_to(folder)
    with pytest.raises((ValueError, OSError)):
        skill(ws, "linked")


def test_outline(ws):
    path = ws.root / "mod.py"
    path.write_text("""raise RuntimeError("must not execute")
if True:
    class Test:
        async def check(self):
            def inner(): ...
def other(): ...
""")
    assert outline(ws, "mod.py").splitlines() == [
        "3 class Test",
        "4 async method Test.check",
        "5 function Test.check.inner",
        "6 function other",
    ]
    path.write_text("def invalid")
    with pytest.raises(ValueError):
        outline(ws, "mod.py")
    path.write_text("def func(): ...\n" * 1500)
    assert outline(ws, "mod.py").endswith("已截断")
    (ws.root / "linked.py").symlink_to(path)
    with pytest.raises(ValueError):
        outline(ws, "linked.py")


@pytest.mark.parametrize(
    ("ext", "options"), [("jpg", {}), ("png", {}), ("webp", {}), ("webp", {"lossless": True})]
)
def test_image(ws, ext, options):
    path = ws.root / ("test." + ext)
    img = Image.new("RGB", (5, 3), "blue")
    img.save(path, **options)
    result = image_url(ws, path.name)
    assert result.startswith("data:image/png;base64,")
    with Image.open(BytesIO(base64.b64decode(result.split(",")[1]))) as decoded:
        assert decoded.size == (5, 3)
        assert not decoded.info
    path.write_bytes(path.read_bytes()[:15])
    with pytest.raises(ValueError):
        image_url(ws, path.name)


def test_metadata(ws):
    img = Image.new("RGB", (5, 3), "green")
    info = PngImagePlugin.PngInfo()
    info.add_text("private", "private metadata")
    exif = Image.Exif()
    exif[274] = 6
    img.save(ws.root / "file.png", pnginfo=info, exif=exif)
    result = image_url(ws, "file.png")
    decoded = Image.open(BytesIO(base64.b64decode(result.split(",")[1])))
    assert decoded.size == (3, 5)
    assert not decoded.info and not decoded.getexif()


def test_invalid_image(ws):
    file = ws.root / "bad.png"
    img = Image.new("RGB", (3, 3))
    img.save(file, format="JPEG")
    with pytest.raises(ValueError):
        image_url(ws, file.name)
    img.save(file, save_all=True, append_images=[Image.new("RGB", img.size, "red")])
    with pytest.raises(ValueError, match="动画"):
        image_url(ws, file.name)
    Image.new("1", (2001, 2000)).save(file)
    with pytest.raises(ValueError, match="尺寸"):
        image_url(ws, file.name)
    (ws.root / "linked.png").symlink_to(file)
    with pytest.raises(ValueError):
        image_url(ws, "linked.png")
