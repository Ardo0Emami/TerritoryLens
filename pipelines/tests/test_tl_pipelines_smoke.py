import tl_pipelines


def test_package_exposes_version() -> None:
    assert tl_pipelines.__version__ == "0.0.0"
