#!/usr/bin/env python3
"""
Measure how well sake names are read from bottle photos.

Put photos in a folder with a labels.csv (columns: file, sake_name), then run:

    OPENAI_API_KEY=sk-... python scripts/evaluate_photo_labels.py path/to/folder

For every photo it prints the first reading and the result after the check against known
brands, then the accuracy of both. Each photo costs one or two OpenAI calls. The model is
OPENAI_MODEL or the app's default. Keep the photos out of this public repository.
"""
import csv
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from agents.photo_analysis import identify_sake  # noqa: E402
from agents.sake_agent import DEFAULT_OPENAI_MODEL, create_llm  # noqa: E402
from utils.photo_image import prepare_photo  # noqa: E402
from utils.sake_brands import same_name  # noqa: E402


def evaluate(llm, folder: Path) -> dict:
    with open(folder / "labels.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    counts = {"photos": len(rows), "first": 0, "checked": 0, "wrong_but_confirmed": 0}
    for row in rows:
        photo = prepare_photo((folder / row["file"]).read_bytes()).analysis
        label, brand, _ = identify_sake(llm, photo)
        first = label.brand_candidates[0] if label.brand_candidates else ""
        final = brand.name if brand else first
        correct = same_name(final, row["sake_name"])
        counts["first"] += same_name(first, row["sake_name"])
        counts["checked"] += correct
        counts["wrong_but_confirmed"] += bool(brand) and not correct
        print(f"{'OK ' if correct else 'BAD'} {row['file']}: expected {row['sake_name']}, "
              f"first {first or '-'}, checked {final or '-'}"
              f"{'' if brand else ' (unconfirmed)'}")
    return counts


def main() -> None:
    if len(sys.argv) != 2 or not os.environ.get("OPENAI_API_KEY"):
        sys.exit(__doc__)
    llm = create_llm(
        os.environ["OPENAI_API_KEY"], os.environ.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL,
        "medium",
    )
    counts = evaluate(llm, Path(sys.argv[1]))
    total = counts["photos"] or 1
    print(f"\nFirst reading correct: {counts['first']}/{counts['photos']} ({counts['first'] / total:.0%})")
    print(f"After brand check:     {counts['checked']}/{counts['photos']} ({counts['checked'] / total:.0%})")
    print(f"Confirmed but wrong:   {counts['wrong_but_confirmed']}")


if __name__ == "__main__":
    main()
