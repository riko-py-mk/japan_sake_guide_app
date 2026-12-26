"""
Helpers for the MAP_DATA block that search_sake_places embeds in its output.

The block is meant for the UI only: it is stripped before text is shown to the
user or sent to the LLM.
"""
import json
import re

_MAP_DATA_BLOCK = re.compile(
    r"={50,}\s*MAP_DATA_START.*?MAP_DATA_END\s*={50,}", re.DOTALL
)


def strip_map_data(text: str) -> str:
    """Remove the MAP_DATA block (and its delimiters) from tool output."""
    return _MAP_DATA_BLOCK.sub("", text)


def to_script_json(value) -> str:
    """
    Serialise ``value`` as JSON that is safe to inline in a ``<script>`` element.

    Shop names and reviews are third-party text. ``json.dumps`` leaves ``</script>``
    intact, which would end the script element early, so ``<`` is escaped.
    """
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")
