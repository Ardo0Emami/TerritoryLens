import tl_worker


def test_package_exposes_version() -> None:
    assert tl_worker.__version__ == "0.0.0"
