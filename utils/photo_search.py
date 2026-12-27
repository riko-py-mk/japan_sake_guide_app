"""Keyword search over the photos of the Sake Photo Map."""
from datetime import date
from typing import List

from .photo_image import SEASONS, season_of
from .sake_brands import comparison_key
from .sake_rankings import normalize_prefecture


def _search_text(entry: dict) -> str:
    """Everything a photo can be found by, in comparison form, one field per line."""
    fields = [
        entry["sake_name"], entry["brewery"], entry["summary_ja"], entry["summary_en"],
        # Photos published before these were stored do not have them
        entry.get("romaji", ""), entry.get("grade", ""),
        # 東京都 contains 京都, which would make Kyoto searches find Tokyo
        entry["address"].replace("東京都", "東京"),
    ]
    if entry["taken_on"]:
        day = date.fromisoformat(entry["taken_on"])
        fields += [entry["taken_on"], f"{day.year}年{day.month}月{day.day}日", day.strftime("%B")]
        fields += SEASONS[season_of(day)].values()
    return "\n".join(comparison_key(field) for field in fields)


def search_photos(entries: List[dict], query: str) -> List[dict]:
    """Entries that contain every keyword, in their given order. No keyword finds all."""
    keywords = []
    for word in query.split():  # also splits at full-width spaces
        options = {comparison_key(word)}
        prefecture = normalize_prefecture(word)  # also understands "Fukushima"
        if prefecture:
            options = {prefecture, comparison_key(word)} - {"京都府", "東京都"}
        if options - {""}:
            keywords.append(options - {""})

    found = []
    for entry in entries:
        text = _search_text(entry)
        if all(any(option in text for option in options) for options in keywords):
            found.append(entry)
    return found
