"""Build the scorer Lambda zip: tl_scoring_lambda handler + tl_decision, nothing else.
python scripts/build_lambda.py [out.zip]   (default dist/scoring_lambda.zip)
Deterministic (fixed timestamps, sorted names) so Terraform's source_code_hash is stable."""

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ROOT / "services/scoring_lambda/src/tl_scoring_lambda",
    ROOT / "packages/decision/src/tl_decision",
)


def build(out: Path) -> Path:
    files = sorted(
        (f"{d.name}/{p.relative_to(d).as_posix()}", p)
        for d in SOURCES
        for p in d.rglob("*.py")
        if "__pycache__" not in p.parts
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, p in files:
            z.writestr(
                zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), p.read_bytes(), zipfile.ZIP_DEFLATED
            )
    return out


if __name__ == "__main__":
    print(build(Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist/scoring_lambda.zip")))
