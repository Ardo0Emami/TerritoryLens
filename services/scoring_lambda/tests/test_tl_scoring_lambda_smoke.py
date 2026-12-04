import tl_scoring_lambda


def test_package_exposes_version() -> None:
    assert tl_scoring_lambda.__version__ == "0.0.0"
