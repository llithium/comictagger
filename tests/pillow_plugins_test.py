from __future__ import annotations

import io

from PIL import Image

from comicapi import utils
from comictaggerlib import pillow_plugins


def test_avif_pages_open_without_a_plugin() -> None:
    pillow_plugins.register()
    page = io.BytesIO()
    Image.new("RGB", (8, 12), "red").save(page, "AVIF")
    with Image.open(page) as image:
        image.load()
        assert (image.format, image.size) == ("AVIF", (8, 12))
    assert utils.get_page_name_list(["002.avif", "001.avif"]) == ["001.avif", "002.avif"]
