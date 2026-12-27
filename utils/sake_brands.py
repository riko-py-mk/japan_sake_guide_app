"""
Lookup in Sakenowa's list of sake brands, used to check names read from bottle labels.

``sake_brands.json`` is written by scripts/update_sake_rankings.py. Standard library
only, because that script runs in CI with nothing but ``requests`` installed.
"""
import json
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import List, NamedTuple, Sequence

BRANDS_PATH = Path(__file__).parent / "sake_brands.json"

# Old and new forms of characters that are common in brand names
_VARIANTS = str.maketrans(
    "澤國龍櫻廣濱邊邉齋齊眞壽榮鷗壺靜圓萬寶瀧嶋﨑髙德惠會黑鐵",
    "沢国竜桜広浜辺辺斎斉真寿栄鴎壷静円万宝滝島崎高徳恵会黒鉄",
)
_MIN_SIMILARITY = 0.4
# Some listed "brands" are just grades, which are printed on almost every label
_GRADE = re.compile(r"(特別|純米|本醸造|大吟醸|吟醸|酒|生|原|無濾過|にごり|日本|清)+")


class Brand(NamedTuple):
    name: str
    brewery: str  # '' when Sakenowa does not know it
    prefecture: str  # with suffix, e.g. 福島県


def comparison_key(text: str) -> str:
    """Form used for comparison: ignores width, case, spaces and old characters."""
    text = unicodedata.normalize("NFKC", text).casefold().translate(_VARIANTS)
    return "".join(c for c in text if c.isalnum())


@lru_cache(maxsize=1)
def load_brands() -> List[Brand]:
    with open(BRANDS_PATH, encoding="utf-8") as f:
        return [Brand(*row) for row in json.load(f)["brands"]]


def same_brewery(a: str, b: str) -> bool:
    """True if two spellings name one company (株式会社 and the like are ignored)."""
    def core(name: str) -> str:
        for word in ("株式会社", "有限会社", "合資会社", "合名会社", "合同会社", "(株)", "(有)"):
            name = unicodedata.normalize("NFKC", name).replace(word, "")
        return comparison_key(name)

    a, b = core(a), core(b)
    return bool(a and b) and (a in b or b in a)


def same_name(a: str, b: str) -> bool:
    return bool(comparison_key(a)) and comparison_key(a) == comparison_key(b)


def exact_brands(name: str) -> List[Brand]:
    """All brands with this name; different breweries sometimes share one."""
    return [b for b in load_brands() if same_name(b.name, name)]


def similar_brands(names: Sequence[str], label_text: str = "", limit: int = 12) -> List[Brand]:
    """
    Known brands that might be meant by uncertain readings, best first.

    This only proposes options. Similar spelling is no proof: the misreading 長良山 of
    名倉山 is closest to 長良川, another brewery's sake, so check them against the photo.
    """
    keys = [key for key in map(comparison_key, names) if key]
    text = comparison_key(label_text)
    scored = []
    for brand in load_brands():
        key = comparison_key(brand.name)
        if not key or (_GRADE.fullmatch(key) and key not in keys):
            continue
        score = 0.0
        for order, reading in enumerate(keys):
            if key == reading:
                similarity = 2.0
            elif len(key) > 1 and key in reading:
                similarity = 1.0 + len(key) / 100  # reading includes a product name
            else:
                similarity = SequenceMatcher(None, key, reading).ratio()
            score = max(score, similarity - order * 0.02)
        if len(key) > 1 and key in text:
            score = max(score, 0.95 + len(key) / 100)
        if score >= _MIN_SIMILARITY:
            scored.append((score, brand))
    scored.sort(key=lambda item: -item[0])
    return [brand for _, brand in scored[:limit]]
