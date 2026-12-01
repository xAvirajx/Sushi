"""Smoke tests verifying the Project Sushi package skeleton."""

from sushi import core, local_body, main, verification


def test_package_imports() -> None:
    """Verify top-level package and subpackages import cleanly."""
    assert callable(main)
    assert core is not None
    assert local_body is not None
    assert verification is not None
