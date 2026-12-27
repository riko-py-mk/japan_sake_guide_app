"""
Sake Photo Map tab: visitors upload bottle photos, which appear on a Google Map at the
brewery's address.
"""
import base64
import hashlib
import hmac
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Dict, List, Optional

import googlemaps
import streamlit as st
from tavily import TavilyClient

from agents.photo_analysis import (
    PhotoAnalysis,
    analyze_photo,
    locate_brewery,
    look_up_sake,
    write_comment,
)
from agents.sake_agent import DEFAULT_OPENAI_MODEL, create_llm

from .map_data import show_html, to_script_json
from .maps_links import _google_maps_place_url
from .photo_image import (
    EARLIEST_DATE,
    JST,
    SEASONS,
    PhotoError,
    PreparedPhoto,
    prepare_photo,
    season_of,
    today,
)
from .photo_search import search_photos
from .photo_store import DEFAULT_BRANCH, GitHubPhotoStore, PhotoStoreError
from .sake_brands import Brand

# Each analysis costs OpenAI, Tavily and Google calls, and anyone can upload
MAX_ANALYSES_PER_SESSION = 20  # photo analyses and repeated searches
MAX_ANALYSES_PER_DAY = 100
MAX_ON_MAP = 200
RECENT_COUNT = 6
MAX_ALTERNATIVES = 6
MAX_SEARCH_RESULTS = 12
REQUIRED_SECRETS = (
    "PHOTO_GITHUB_TOKEN", "PHOTO_GITHUB_REPO", "GOOGLE_MAPS_API_KEY",
)


def _t(ja: str, en: str) -> str:
    return en if st.session_state.get("language") == "en" else ja


def _plain(text: str) -> str:
    """Escape user, web and AI text so Markdown shows it literally."""
    return "".join("\\" + c if c in "\\`*_{}[]()<>#+-!|~$:&" else c for c in text)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _store() -> GitHubPhotoStore:
    return GitHubPhotoStore(
        st.secrets["PHOTO_GITHUB_TOKEN"],
        st.secrets["PHOTO_GITHUB_REPO"],
        st.secrets.get("PHOTO_GITHUB_BRANCH", "") or DEFAULT_BRANCH,
    )


@st.cache_data(ttl=300, show_spinner=False)
def _load_index() -> dict:
    return _store().load()


@st.cache_data(max_entries=50, show_spinner=False)
def _load_photo(entry_id: str) -> bytes:
    return _store().photo(entry_id)


@st.cache_resource
def _thumb_cache() -> Dict[str, str]:
    """Thumbnails as data URIs. They never change, so they are fetched once."""
    return {}


def _load_thumbs(entries: List[dict]) -> Dict[str, str]:
    cache, store = _thumb_cache(), _store()

    def fetch(entry_id: str):
        try:
            encoded = base64.b64encode(store.thumb(entry_id)).decode()
            cache[entry_id] = f"data:image/jpeg;base64,{encoded}"
        except PhotoStoreError as e:
            print(f"Photo map: thumbnail {entry_id} not loaded: {e}")

    missing = [e["id"] for e in entries if e["id"] not in cache]
    if missing:
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(fetch, missing))
    return {e["id"]: cache.get(e["id"], "") for e in entries}


@st.cache_resource
def _daily_usage() -> dict:
    return {"lock": threading.Lock(), "day": None, "count": 0}


def _take_analysis_slot() -> bool:
    """Count one analysis; False when the visitor or the whole app is over its limit."""
    used = st.session_state.get("photo_analyses", 0)
    usage = _daily_usage()
    with usage["lock"]:
        if usage["day"] != today():
            usage["day"], usage["count"] = today(), 0
        if used >= MAX_ANALYSES_PER_SESSION or usage["count"] >= MAX_ANALYSES_PER_DAY:
            return False
        usage["count"] += 1
    st.session_state.photo_analyses = used + 1
    return True


def newest_first(entries: List[dict]) -> List[dict]:
    return sorted(entries, key=lambda e: e["uploaded_at"], reverse=True)


def entry_season(entry: dict) -> Optional[str]:
    return season_of(date.fromisoformat(entry["taken_on"])) if entry["taken_on"] else None


def past_same_season(latest: dict, entries: List[dict]) -> List[dict]:
    """Photos taken before ``latest`` in the same season of any year, newest first."""
    season = entry_season(latest)
    if not season:
        return []
    past = [
        e for e in entries
        if e["id"] != latest["id"] and entry_season(e) == season
        and e["taken_on"] < latest["taken_on"]
    ]
    return sorted(past, key=lambda e: e["taken_on"], reverse=True)


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

def _llm(reasoning_effort: str = "low"):
    return create_llm(
        st.secrets["OPENAI_API_KEY"],
        st.secrets.get("OPENAI_MODEL", "") or DEFAULT_OPENAI_MODEL,
        reasoning_effort,
    )


def _tavily() -> TavilyClient:
    return TavilyClient(api_key=st.secrets["TAVILY_API_KEY"])


def _limit_reached() -> bool:
    """Take one analysis slot; show a message and return True if there is none left."""
    if _take_analysis_slot():
        return False
    st.warning(_t("本日の解析上限に達しました。明日またお試しください。",
                  "The upload limit has been reached. Please try again tomorrow."))
    return True


def _gmaps() -> googlemaps.Client:
    return googlemaps.Client(key=st.secrets["GOOGLE_MAPS_API_KEY"], timeout=20)


def _analyze_upload(data: bytes, digest: str) -> None:
    """Analyse an uploaded file and keep the result as a draft for the user to check."""
    try:
        prepared = prepare_photo(data)
    except PhotoError as e:
        st.error(
            _t("写真が大きすぎます。20MB以下の写真を選んでください。",
               "This photo is too large. Please choose one under 20 MB.")
            if e.code == "too_large" else
            _t("この写真を読み込めませんでした。別の写真をお試しください。",
               "This photo could not be read. Please try another one.")
        )
        return

    if _limit_reached():
        return

    with st.spinner(_t("ラベルを読み取り、ウェブで調べています…",
                       "Reading the label and searching the web…")):
        try:
            # Reading brush calligraphy needs more thought than summarising
            analysis = analyze_photo(
                _llm("medium"), _llm(), _tavily(), _gmaps(), prepared.analysis
            )
        except Exception as e:
            print(f"Photo map: analysis failed: {type(e).__name__}: {e}")
            st.error(_t("解析に失敗しました。時間をおいて再度お試しください。",
                        "The analysis failed. Please try again later."))
            return

    if not analysis.is_sake_bottle:
        st.warning(_t("日本酒のボトルやラベルを確認できませんでした。別の写真をお試しください。",
                      "No sake bottle or label was recognised. Please try another photo."))
        return
    st.session_state.photo_draft = {
        "digest": digest, "prepared": prepared, "analysis": analysis,
        "taken_on": prepared.taken_on, "revision": 0,
    }
    st.rerun()  # replaces the button with the form


def _search_again(draft: dict, sake_name: str, brewery: str = "", address: str = "",
                  brand: Optional[Brand] = None) -> None:
    """Refill the draft for a corrected name. A typed address is kept."""
    if not sake_name.strip():
        st.error(_t("銘柄を入力してください。", "Please enter the sake name."))
        return
    if _limit_reached():
        return
    before = draft["analysis"]
    with st.spinner(_t("ウェブで調べています…", "Searching the web…")):
        try:
            analysis = look_up_sake(
                _llm(), _tavily(), _gmaps(), sake_name.strip(), brewery.strip(), before.grade, brand
            )
            if address.strip():
                analysis.address = address.strip()
                analysis.location = locate_brewery(_gmaps(), analysis.brewery, analysis.address)
        except Exception as e:
            print(f"Photo map: search failed: {type(e).__name__}: {e}")
            st.error(_t("検索に失敗しました。時間をおいて再度お試しください。",
                        "The search failed. Please try again later."))
            return
    # Breweries sharing the name first, then what the label looked like
    options = analysis.alternatives + before.alternatives
    analysis.alternatives = [
        b for b in dict.fromkeys(options) if b.name != analysis.sake_name or b in analysis.alternatives
    ]
    draft["analysis"] = analysis
    draft["revision"] += 1  # new widget keys, so the form shows the new values
    st.rerun()


def _render_alternatives(draft: dict) -> None:
    """Notice for unconfirmed names, and buttons for other brands it could be."""
    analysis = draft["analysis"]
    if not analysis.confirmed:
        st.warning(_t(
            "銘柄を確認できませんでした。正しい銘柄を選ぶか、入力して「再検索」を押してください。",
            "The sake could not be confirmed. Choose the right one, or type its name and "
            "press “Search again”.",
        ))
    options = analysis.alternatives[:MAX_ALTERNATIVES]
    if not options:
        return
    with st.expander(_t("別の銘柄ですか？", "Is it a different sake?"), expanded=not analysis.confirmed):
        columns = st.columns(2)
        for i, brand in enumerate(options):
            details = " / ".join(part for part in (brand.brewery, brand.prefecture) if part)
            label = _plain(brand.name) + (f" ({_plain(details)})" if details else "")
            key = f"photo_option_{draft['revision']}_{i}"
            if columns[i % 2].button(label, key=key):
                _search_again(draft, brand.name, brand=brand)


def _publish(prepared: PreparedPhoto, analysis: PhotoAnalysis, sake_name: str,
             brewery: str, address: str, taken_on: Optional[date]) -> bool:
    """Save the checked draft. Returns False after showing what needs correcting."""
    sake_name, brewery, address = sake_name.strip(), brewery.strip(), address.strip()
    if not (sake_name and brewery and address):
        st.error(_t("銘柄、蔵元、住所を入力してください。",
                    "Please fill in the sake, brewery and address."))
        return False

    location = analysis.location
    if not location or (brewery, address) != (analysis.brewery, analysis.address):
        try:
            location = locate_brewery(_gmaps(), brewery, address)
        except Exception as e:
            print(f"Photo map: geocoding failed: {type(e).__name__}: {e}")
            location = None
    if not location:
        st.error(_t("住所の位置が見つかりません。都道府県から入力してください。",
                    "This address was not found. Please enter it starting with the prefecture."))
        return False

    # The summary was written for the sake that was read from the label
    same_sake = (sake_name, brewery) == (analysis.sake_name, analysis.brewery)
    entry = {
        "id": uuid.uuid4().hex[:12],
        "sake_name": sake_name,
        "brewery": brewery,
        "address": address,
        "lat": location.lat,
        "lng": location.lng,
        "place_id": location.place_id,
        "romaji": analysis.romaji if same_sake else "",
        "grade": analysis.grade,
        "summary_ja": analysis.summary_ja if same_sake else "",
        "summary_en": analysis.summary_en if same_sake else "",
        "sources": analysis.sources if same_sake else [],
        "taken_on": taken_on.isoformat() if taken_on else None,
        "date_from_file": bool(taken_on) and taken_on == prepared.taken_on,
        "uploaded_at": datetime.now(JST).isoformat(timespec="seconds"),
    }

    with st.spinner(_t("保存しています…", "Saving…")):
        try:
            store = _store()
            entries = store.load()["entries"]
            try:
                comment = write_comment(
                    _llm(), entry, entry_season(entry),
                    newest_first(entries)[:RECENT_COUNT - 1],
                    past_same_season(entry, entries)[:RECENT_COUNT],
                )
            except Exception as e:  # the photo matters more than the comment
                print(f"Photo map: comment failed: {type(e).__name__}: {e}")
                comment = None
            store.add(entry, prepared.photo, prepared.thumb, comment)
        except PhotoStoreError as e:
            print(f"Photo map: saving failed: {e}")
            st.error(_t("写真を保存できませんでした。時間をおいて再度お試しください。",
                        "The photo could not be saved. Please try again later."))
            return False
    _load_index.clear()
    return True


def _render_upload() -> None:
    generation = st.session_state.setdefault("photo_upload_generation", 0)
    upload = st.file_uploader(
        _t("日本酒ボトルの写真を選択", "Choose a photo of a sake bottle"),
        type=["jpg", "jpeg", "png", "webp", "heic", "heif"],
        key=f"photo_upload_{generation}",
    )
    st.caption(_t(
        "公開した写真は、このページを見るすべての人に表示されます。"
        "位置情報などの付加情報は保存しません。人の顔が写っていない写真をお使いください。",
        "Published photos are visible to everyone who opens this page. Location and other "
        "hidden data is not saved. Please avoid photos showing people's faces.",
    ))
    if not upload:
        st.session_state.pop("photo_draft", None)
        return

    data = upload.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    draft = st.session_state.get("photo_draft")
    if not draft or draft["digest"] != digest:
        if not st.button(_t("写真を解析", "Analyse photo"), type="primary"):
            return
        _analyze_upload(data, digest)
        return

    prepared, analysis = draft["prepared"], draft["analysis"]
    _render_alternatives(draft)
    key = f"photo_{digest[:8]}_{draft['revision']}"
    picture, details = st.columns([1, 2])
    picture.image(prepared.photo)
    with details.form("photo_details"):
        st.markdown(_t("**内容を確認して公開してください**", "**Check the details, then publish**"))
        sake_name = st.text_input(_t("銘柄", "Sake"), analysis.sake_name, max_chars=100, key=f"{key}_name")
        brewery = st.text_input(_t("蔵元（会社名）", "Brewery (company)"), analysis.brewery, max_chars=100, key=f"{key}_brewery")
        address = st.text_input(_t("蔵元の住所", "Brewery address"), analysis.address, max_chars=200, key=f"{key}_address")
        taken_on = st.date_input(
            _t("撮影日", "Date taken"), draft["taken_on"],
            min_value=EARLIEST_DATE, max_value=today(), key=f"{key}_date",
        )
        if not prepared.taken_on:
            st.caption(_t("写真に撮影日の情報がありません。わかる場合は入力してください。",
                          "The file contains no date. Please enter it if you know it."))
        summary = _t(analysis.summary_ja, analysis.summary_en)
        if summary:
            st.markdown(_plain(summary))
        else:
            st.caption(_t("この日本酒の説明は見つかりませんでした。銘柄が正しいか確認してください。",
                          "No description of this sake was found. Please check the name."))
        st.caption(_t("銘柄や蔵元を直したら「再検索」で情報を更新できます。",
                      "After correcting the sake or brewery, use “Search again” to update the details."))
        search_column, publish_column = st.columns(2)
        search = search_column.form_submit_button(_t("再検索", "Search again"))
        publish = publish_column.form_submit_button(
            _t("地図に公開", "Publish on the map"), type="primary"
        )

    if search:
        draft["taken_on"] = taken_on
        renamed = sake_name.strip() != analysis.sake_name
        # Details left over from the previous name must not steer the new search
        _search_again(
            draft, sake_name,
            "" if renamed and brewery.strip() == analysis.brewery else brewery,
            "" if address.strip() == analysis.address else address,
        )
        return

    if publish and _publish(prepared, analysis, sake_name, brewery, address, taken_on):
        st.session_state.pop("photo_draft", None)
        st.session_state.photo_upload_generation = generation + 1  # empties the uploader
        st.session_state.photo_search_reset = True  # else a search could hide the new photo
        st.toast(_t("写真を公開しました 🍶", "Your photo is on the map 🍶"))
        st.rerun()


# ---------------------------------------------------------------------------
# Map
# ---------------------------------------------------------------------------

def build_markers(entries: List[dict], thumbs: Dict[str, str], lang: str) -> List[dict]:
    """One marker per brewery position; photos sharing it are listed together."""
    markers: Dict[tuple, dict] = {}
    for entry in newest_first(entries):
        key = (round(entry["lat"], 4), round(entry["lng"], 4))
        marker = markers.setdefault(key, {"lat": entry["lat"], "lng": entry["lng"], "photos": []})
        marker["photos"].append({
            "sake": entry["sake_name"],
            "brewery": entry["brewery"],
            "address": entry["address"],
            "taken": entry["taken_on"] or "",
            "summary": entry[f"summary_{lang}"],
            "sources": [s for s in entry["sources"] if s["url"].startswith(("https://", "http://"))],
            "thumb": thumbs.get(entry["id"], ""),
            "url": _google_maps_place_url(
                entry["place_id"], entry["brewery"], entry["address"], entry["lat"], entry["lng"]
            ),
        })
    return list(markers.values())


_MAP_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body { margin: 0; font-family: sans-serif; }
#map { height: 560px; }
.photo { max-width: 260px; padding: 6px 0 10px; border-bottom: 1px solid #ddd; font-size: 13px; line-height: 1.5; color: #333; }
.photo:last-child { border-bottom: 0; }
.photo img { display: block; max-width: 100%; max-height: 200px; border-radius: 6px; margin-bottom: 6px; }
.photo strong { font-size: 15px; }
.photo small { color: #666; }
</style></head><body><div id="map"></div><script>
const MARKERS = __MARKERS__, TEXT = __TEXT__;

function add(parent, tag, text) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;  // never innerHTML: the text is user supplied
    parent.appendChild(node);
    return node;
}
function link(parent, text, url) {
    const a = add(parent, 'a', text);
    a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer';
}
function card(marker) {
    const root = document.createElement('div');
    marker.photos.forEach(p => {
        const box = add(root, 'div');
        box.className = 'photo';
        if (p.thumb) { const img = add(box, 'img'); img.src = p.thumb; img.alt = p.sake; }
        add(add(box, 'div'), 'strong', p.sake);
        add(box, 'div', TEXT.brewery + ': ' + p.brewery);
        add(box, 'div', TEXT.taken + ': ' + (p.taken || TEXT.unknown));
        if (p.summary) add(box, 'div', p.summary);
        add(add(box, 'div'), 'small', p.address);
        if (p.url) link(add(box, 'div'), TEXT.maps, p.url);
        if (p.sources.length) {
            const row = add(add(box, 'div'), 'small', TEXT.sources + ': ');
            p.sources.forEach((s, i) => { if (i) row.append(', '); link(row, s.title.slice(0, 30), s.url); });
        }
    });
    return root;
}
function initMap() {
    const element = document.getElementById('map');
    const map = new google.maps.Map(element, { center: { lat: 37.5, lng: 137.5 }, zoom: 5 });
    const info = new google.maps.InfoWindow();
    const bounds = new google.maps.LatLngBounds();
    MARKERS.forEach(m => {
        const position = { lat: m.lat, lng: m.lng }, first = m.photos[0];
        const options = { position, map, title: first.sake };
        if (first.thumb) options.icon = { url: first.thumb, scaledSize: new google.maps.Size(48, 48) };
        if (m.photos.length > 1) options.label = { text: String(m.photos.length), color: '#fff', fontWeight: 'bold' };
        const marker = new google.maps.Marker(options);
        bounds.extend(position);
        marker.addListener('click', () => { info.setContent(card(m)); info.open(map, marker); });
    });
    // The tab may be hidden at first: a map without a size cannot be fitted
    const observer = new ResizeObserver(() => {
        if (!element.offsetWidth) return;
        observer.disconnect();
        if (MARKERS.length === 1) { map.setCenter(bounds.getCenter()); map.setZoom(10); }
        else if (MARKERS.length) map.fitBounds(bounds);
    });
    observer.observe(element);
}
</script>
<script async src="https://maps.googleapis.com/maps/api/js?key=__KEY__&callback=initMap"></script>
</body></html>"""


def build_map_html(markers: List[dict], key: str) -> str:
    text = {
        "brewery": _t("蔵元", "Brewery"), "taken": _t("撮影日", "Taken"),
        "unknown": _t("不明", "unknown"), "sources": _t("出典", "Sources"),
        "maps": _t("Google マップで見る", "View on Google Maps"),
    }
    # Markers last, so that user text containing a placeholder is left alone
    return (
        _MAP_HTML.replace("__KEY__", key)
        .replace("__TEXT__", to_script_json(text))
        .replace("__MARKERS__", to_script_json(markers))
    )


# ---------------------------------------------------------------------------
# Comment, gallery and administration
# ---------------------------------------------------------------------------

def _render_gallery(entries: List[dict]) -> None:
    columns = st.columns(3)
    for position, entry in enumerate(entries):
        with columns[position % 3]:
            try:
                st.image(_load_photo(entry["id"]))
            except PhotoStoreError as e:
                print(f"Photo map: photo {entry['id']} not loaded: {e}")
            taken = entry["taken_on"] or _t("撮影日不明", "date unknown")
            st.markdown(f"**{_plain(entry['sake_name'])}**  \n{_plain(entry['brewery'])}  \n{taken}")


def _render_search(entries: List[dict]) -> Optional[List[dict]]:
    """Search field. Returns the photos found, or None when nothing is searched for."""
    if not entries:
        return None
    if st.session_state.pop("photo_search_reset", False):
        st.session_state.photo_search = ""
    query = st.text_input(
        _t("写真をキーワードで検索", "Search photos by keyword"),
        placeholder=_t("例：名倉山、福島、純米大吟醸、冬、2026年11月",
                       "e.g. Nagurayama, Fukushima, winter, 2026-11"),
        help=_t("銘柄、蔵元、住所、説明、撮影日、季節から探します。"
                "スペースで区切ると、すべてを含む写真に絞り込みます。",
                "Searches sake, brewery, address, description, date and season. "
                "Separate keywords with spaces to find photos matching all of them."),
        max_chars=100,
        key="photo_search",
    )
    if not query.strip():
        return None
    return search_photos(entries, query)


def _render_results(found: List[dict]) -> None:
    if not found:
        st.info(_t("該当する写真がありません。別のキーワードをお試しください。",
                   "No photos found. Please try other keywords."))
        return
    count = len(found)
    st.subheader(_t(f"検索結果（{count}件）", f"Search results ({count})"))
    _render_gallery(found[:MAX_SEARCH_RESULTS])
    if count > MAX_SEARCH_RESULTS:
        st.caption(_t(
            f"新しい{MAX_SEARCH_RESULTS}件を表示しています。キーワードを追加すると絞り込めます。",
            f"Showing the newest {MAX_SEARCH_RESULTS}. Add keywords to narrow the results.",
        ))


def _render_comment(index: dict, latest: dict) -> None:
    comment = index.get("comment")
    if comment:
        text = _t(comment["ja"], comment["en"])
    else:
        text = _t(f"最新の写真は{latest['brewery']}の「{latest['sake_name']}」です。",
                  f"The newest photo is {latest['sake_name']} by {latest['brewery']}.")
    st.info(_plain(text), icon="💬")


def _render_admin(entries: List[dict]) -> None:
    password = st.secrets.get("PHOTO_ADMIN_PASSWORD", "")
    if not password or not entries:
        return
    with st.expander(_t("管理者：写真の削除", "Admin: delete photos")):
        with st.form("photo_admin", clear_on_submit=True):
            by_id = {e["id"]: e for e in entries}
            entry_id = st.selectbox(
                _t("写真", "Photo"), list(by_id),
                format_func=lambda i: f"{by_id[i]['sake_name']} / {by_id[i]['brewery']} / {by_id[i]['uploaded_at'][:16]}",
            )
            given = st.text_input(_t("管理者パスワード", "Admin password"), type="password")
            if not st.form_submit_button(_t("削除", "Delete")):
                return
        if not hmac.compare_digest(given.encode(), str(password).encode()):
            time.sleep(1)  # slows down guessing
            st.error(_t("パスワードが違います。", "Wrong password."))
            return
        try:
            _store().delete(entry_id)
        except PhotoStoreError as e:
            st.error(str(e))
            return
        _load_index.clear()
        st.rerun()


def display_photo_map(browser_key: str) -> None:
    """Render the whole tab. ``browser_key`` is the Google key for the map itself."""
    st.markdown(_t(
        "### 📷 日本酒フォトマップ\n日本酒ボトルの写真を投稿すると、蔵元の場所に表示されます。",
        "### 📷 Sake Photo Map\nShare a photo of a sake bottle and it appears at its brewery.",
    ))
    missing = [name for name in REQUIRED_SECRETS if not st.secrets.get(name, "")]
    if missing:
        st.info(_t("この機能はまだ設定されていません。", "This feature is not set up yet.")
                + " Secrets: " + ", ".join(f"`{name}`" for name in missing))
        return

    try:
        index = _load_index()
    except PhotoStoreError as e:
        print(f"Photo map: loading failed: {e}")
        st.error(_t("写真を読み込めませんでした。時間をおいて再度お試しください。",
                    "The photos could not be loaded. Please try again later."))
        return

    entries = newest_first(index["entries"])
    found = _render_search(entries)
    on_map = (entries if found is None else found)[:MAX_ON_MAP]
    lang = "en" if st.session_state.get("language") == "en" else "ja"
    markers = build_markers(on_map, _load_thumbs(on_map), lang)
    show_html(build_map_html(markers, browser_key), height=570)
    if found is not None:
        _render_results(found)

    _render_upload()

    if not entries:
        st.caption(_t("まだ写真がありません。最初の1枚を投稿してください！",
                      "No photos yet. Be the first to share one!"))
        return

    latest = entries[0]
    st.subheader(_t("最近の投稿", "Recent photos"))
    _render_comment(index, latest)
    _render_gallery(entries[:RECENT_COUNT])

    past = past_same_season(latest, entries)[:RECENT_COUNT]
    if past:
        name = SEASONS[entry_season(latest)]
        st.subheader(_t(f"同じ季節（{name['ja']}）の過去の写真", f"Past photos from {name['en']}"))
        _render_gallery(past)

    _render_admin(entries)
