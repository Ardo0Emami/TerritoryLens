"""`python -m tl_api.export_openapi [path]` writes the committed, stable OpenAPI document."""

import json
import sys
from pathlib import Path

from tl_platform.config import Settings

from tl_api.app import create_app

DEFAULT = Path(__file__).resolve().parents[2] / "openapi.json"


def build() -> str:
    # fixed settings and a lazy engine: the document must not depend on the caller's environment
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="test",
        demo_auth="enabled",
        database_url="postgresql+psycopg://x:x@localhost/x",
        cursor_hmac_keys="k:x",  # type: ignore[arg-type]
    )
    spec = create_app(settings).openapi()
    return json.dumps(spec, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT).write_text(build(), encoding="utf-8")
