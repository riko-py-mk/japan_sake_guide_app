"""
Helpers for the MAP_DATA block that search_sake_places embeds in its output.

The block is meant for the UI only: it is stripped before text is shown to the
user or sent to the LLM.
"""
import json
import re

import streamlit as st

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


def show_html(html: str, height: int) -> None:
    """Show a full HTML page, with scripts, in an iframe."""
    if hasattr(st, "iframe"):
        st.iframe(html, height=height)
    else:  # older Streamlit; components.html is being removed from newer versions
        import streamlit.components.v1 as components

        components.html(html, height=height)
