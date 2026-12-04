import tl_crm_mock


def test_package_exposes_version() -> None:
    assert tl_crm_mock.__version__ == "0.0.0"
