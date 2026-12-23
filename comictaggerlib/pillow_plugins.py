from __future__ import annotations


def register() -> None:
    # Importing the optional decoder registers JPEG XL with Pillow, which reads AVIF by itself.
    try:
        import pillow_jxl  # noqa: F401
    except ImportError:
        pass
