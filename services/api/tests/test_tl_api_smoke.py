import tl_api


def test_package_exposes_version() -> None:
    assert tl_api.__version__ == "0.0.0"
