"""
Tests for the Sake Photo Map: image handling, GitHub storage, analysis and the tab.

Runs offline. GitHub is an in-memory server that stores real git-like objects and
rejects non-fast-forward updates; OpenAI, Tavily and Google are faked.
Run with: python -m pytest
"""
import base64
import hashlib
import io
import json
import re
import sys
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import streamlit as st
from PIL import Image
from streamlit.testing.v1 import AppTest

from agents import photo_analysis as pa
from utils import photo_map, photo_store
from utils.photo_image import PhotoError, prepare_photo, season_of, today
from utils.photo_store import GitHubPhotoStore, PhotoStoreError
from utils.sake_brands import Brand, exact_brands, same_brewery, similar_brands

APP = str(Path(__file__).parent / "app.py")


# -- Fakes ------------------------------------------------------------------

class FakeGitHub:
    def __init__(self):
        self.objects, self.refs, self.requests = {}, {}, []
        self.before_update = None  # hook to simulate a concurrent commit
        self.lock = threading.Lock()

    def put(self, value):
        sha = hashlib.sha1(repr(value).encode()).hexdigest()
        self.objects[sha] = value
        return sha

    def files(self, branch="sake-photos"):
        return self.objects[self.objects[self.refs[branch]]["tree"]]

    def handle(self, method, path, query, body):
        path = path.removeprefix("/repos/me/photos")
        self.requests.append((method, path))
        if (method, path) == ("GET", ""):
            return 200, {}
        if path.startswith("/repos/"):
            return 404, {"message": "Not Found"}
        if method == "GET" and path.startswith("/git/ref/heads/"):
            sha = self.refs.get(path.split("/")[-1])
            return (200, {"object": {"sha": sha}}) if sha else (404, {"message": "Not Found"})
        if method == "GET" and path.startswith("/git/commits/"):
            return 200, {"tree": {"sha": self.objects[path.split("/")[-1]]["tree"]}}
        if method == "GET" and path.startswith("/contents/"):
            ref = query["ref"][0]
            tree = self.objects[self.objects[self.refs.get(ref, ref)]["tree"]]
            blob = tree.get(path.removeprefix("/contents/"))
            return (200, self.objects[blob]) if blob else (404, {"message": "Not Found"})
        if path == "/git/blobs":
            return 201, {"sha": self.put(base64.b64decode(body["content"]))}
        if path == "/git/trees":
            tree = dict(self.objects.get(body.get("base_tree"), {}))
            for item in body["tree"]:
                if item["sha"] is None:
                    if item["path"] not in tree:
                        return 422, {"message": "GitRPC::BadObjectState"}
                    del tree[item["path"]]
                else:
                    tree[item["path"]] = item["sha"]
            return 201, {"sha": self.put(tree)}
        if path == "/git/commits":
            return 201, {"sha": self.put(body)}
        if self.before_update:
            hook, self.before_update = self.before_update, None
            hook()
        if path == "/git/refs":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in self.refs:
                return 422, {"message": "Reference already exists"}
            self.refs[branch] = body["sha"]
            return 201, {}
        branch = path.split("/")[-1]
        if self.refs[branch] not in self.objects[body["sha"]]["parents"]:
            return 422, {"message": "Update is not a fast forward"}
        self.refs[branch] = body["sha"]
        return 200, {}


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            url = urlparse(self.path)
            status, reply = fake.handle(self.command, url.path, parse_qs(url.query), body)
            data = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = respond

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    fake.url = f"http://127.0.0.1:{server.server_port}"
    yield fake
    server.shutdown()
    server.server_close()


def make_store(github, repo="me/photos"):
    return GitHubPhotoStore("token", repo, api=github.url)


def make_photo(taken=None, size=(2000, 3000), gps=False, fmt="JPEG"):
    image = Image.new("RGB", size, "navy")
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    if gps:
        exif.get_ifd(0x8825)[1] = "N"
        exif[0x010F] = "SecretCamera"
    buffer = io.BytesIO()
    image.save(buffer, fmt, exif=exif)
    return buffer.getvalue()


def make_entry(entry_id="a", taken="2025-12-20", uploaded="2025-12-21T10:00:00+09:00", **extra):
    return {
        "id": entry_id, "sake_name": "獺祭", "brewery": "旭酒造", "address": "山口県岩国市",
        "lat": 34.1, "lng": 132.1, "place_id": "PID", "summary_ja": "華やか",
        "summary_en": "Fruity", "sources": [], "taken_on": taken, "date_from_file": True,
        "uploaded_at": uploaded, **extra,
    }


def option_number(messages, name):
    """Number under which ``name`` was offered in the brand check, 0 if it was not."""
    found = re.search(rf"^(\d+)\. {name} \(", messages[1].content[0]["text"], re.M)
    return int(found[1]) if found else 0


class FakeLLM:
    """Returns prepared structured outputs and records the prompts."""

    def __init__(self, **overrides):
        self.prompts = {}
        self.replies = {
            pa.LabelReading: pa.LabelReading(
                is_sake_bottle=True, label_text="獺祭", romaji="DASSAI",
                brand_candidates=["獺祭"], grade="純米大吟醸", brewery=""),
            pa.LabelMatch: lambda messages: pa.LabelMatch(number=option_number(messages, "獺祭")),
            pa.SakeFacts: pa.SakeFacts(
                describes_sake=True, romaji="Dassai",
                brewery="株式会社獺祭", address="山口県岩国市周東町獺越2167-4",
                summary_ja="華やかな香り。", summary_en="Fruity aroma."),
            pa.PageComment: pa.PageComment(ja="新しい獺祭です。", en="A new Dassai."),
        }
        self.replies.update(overrides.get("replies", {}))

    def with_structured_output(self, schema):
        llm = self

        class Runner:
            def invoke(self, messages):
                llm.prompts[schema] = messages
                reply = llm.replies[schema]
                return reply(messages) if callable(reply) else reply

        return Runner()


class FakeTavily:
    def __init__(self, **kwargs):
        pass

    def search(self, query, **kwargs):
        return {"results": [{"title": "旭酒造", "url": "https://example.com/a", "content": "c"}]}


class FakeMaps:
    place_at = {"lat": 34.101, "lng": 132.1}
    types = ["street_address"]

    def __init__(self, **kwargs):
        pass

    def geocode(self, address, **kwargs):
        return [{"types": self.types, "geometry": {"location": {"lat": 34.1, "lng": 132.1}}}]

    def find_place(self, *args, **kwargs):
        return {"candidates": [{
            "place_id": "PID", "formatted_address": "山口県", "geometry": {"location": self.place_at},
        }]}


# -- Image ------------------------------------------------------------------

def test_date_comes_from_file_and_metadata_is_removed():
    prepared = prepare_photo(make_photo("2024:12:31 23:59:00", gps=True))
    assert prepared.taken_on == date(2024, 12, 31)
    for data, size in ((prepared.photo, (853, 1280)), (prepared.thumb, (240, 240))):
        image = Image.open(io.BytesIO(data))
        assert image.size == size
        assert not image.getexif()
        assert b"SecretCamera" not in data


@pytest.mark.parametrize("taken", [
    None, "0000:00:00 00:00:00", "garbage",
    (today() + timedelta(days=2)).strftime("%Y:%m:%d 00:00:00"),
])
def test_missing_or_implausible_dates_are_unknown(taken):
    assert prepare_photo(make_photo(taken)).taken_on is None


def test_heic_photos_work():
    assert prepare_photo(make_photo("2024:04:01 12:00:00", fmt="HEIF")).taken_on == date(2024, 4, 1)


def test_non_images_are_refused():
    with pytest.raises(PhotoError):
        prepare_photo(b"not an image")


def test_seasons():
    assert [season_of(date(2025, m, 1)) for m in (12, 2, 3, 6, 11)] == [
        "winter", "winter", "spring", "summer", "autumn"]


# -- Storage ----------------------------------------------------------------

def test_store_round_trip_on_new_branch(github):
    store = make_store(github)
    assert store.load()["entries"] == []

    store.add(make_entry("a"), b"photo", b"thumb", {"ja": "あ", "en": "a"})
    store.add(make_entry("b"), b"photo2", b"thumb2", {"ja": "い", "en": "b"})
    assert [e["id"] for e in store.load()["entries"]] == ["a", "b"]
    assert store.load()["comment"]["ja"] == "い"
    assert (store.photo("a"), store.thumb("b")) == (b"photo", b"thumb2")

    store.delete("a")
    index = store.load()
    assert [e["id"] for e in index["entries"]] == ["b"] and index["comment"] is None
    assert set(github.files()) == {"index.json", "photos/b.jpg", "thumbs/b.jpg"}
    assert set(github.refs) == {"sake-photos"}


@pytest.mark.parametrize("existing", [False, True])
def test_simultaneous_uploads_are_both_kept(github, existing):
    store = make_store(github)
    if existing:
        store.add(make_entry("old"), b"p", b"t", None)
    github.before_update = lambda: make_store(github).add(make_entry("other"), b"p", b"t", None)
    store.add(make_entry("mine"), b"p", b"t", None)
    assert {"other", "mine"} <= {e["id"] for e in store.load()["entries"]}
    assert {"photos/other.jpg", "photos/mine.jpg"} <= set(github.files())


def test_wrong_repo_is_an_error_not_an_empty_map(github):
    with pytest.raises(PhotoStoreError):
        make_store(github, "me/missing").load()


# -- Analysis ---------------------------------------------------------------

def test_analysis_fills_company_address_and_position():
    llm = FakeLLM()
    result = pa.analyze_photo(llm, llm, FakeTavily(), FakeMaps(), b"jpeg")
    assert result.confirmed
    assert (result.sake_name, result.brewery) == ("獺祭", "株式会社獺祭")
    assert result.address.startswith("山口県")
    assert (result.location.lat, result.location.place_id) == (34.1, "PID")
    assert result.sources == [{"title": "旭酒造", "url": "https://example.com/a"}]
    assert "data:image/jpeg;base64," in str(llm.prompts[pa.LabelReading])


# -- Brand check ------------------------------------------------------------

NAGURAYAMA = Brand("名倉山", "名倉山酒造", "福島県")


def misread_label(**extra):
    """The real case that prompted this: 名倉山 in brush strokes, read as 長良山."""
    return pa.LabelReading(**{
        "is_sake_bottle": True, "label_text": "純米大吟醸 一回火入れ", "romaji": "NAGURAYAMA",
        "brand_candidates": ["長良山", "名倉山"], "grade": "純米大吟醸", "brewery": "", **extra,
    })


def nagurayama_facts(**extra):
    return pa.SakeFacts(**{
        "describes_sake": True, "romaji": "Nagurayama", "brewery": "名倉山酒造株式会社", "address": "会津若松市千石町2-46",
        "summary_ja": "会津の酒。", "summary_en": "Sake from Aizu.", **extra,
    })


def test_brand_lookup():
    assert exact_brands("名倉山") == [NAGURAYAMA]
    assert exact_brands("長良山") == []
    assert similar_brands(["長良山", "名倉山"])[0] == NAGURAYAMA
    assert similar_brands(["名倉山 純米大吟醸"])[0] == NAGURAYAMA
    # Grades on the label are not offered as brands
    names = {b.name for b in similar_brands(["長良山"], "純米大吟醸 純米")}
    assert not names & {"純米大吟醸", "純米"}
    assert same_brewery("名倉山酒造株式会社", "名倉山酒造")
    assert not same_brewery("名倉山酒造", "") and not same_brewery("株式会社", "株式会社")


def test_misreading_is_corrected_by_the_second_look():
    llm = FakeLLM(replies={
        pa.LabelReading: misread_label(),
        pa.LabelMatch: lambda m: pa.LabelMatch(number=option_number(m, "名倉山")),
        pa.SakeFacts: nagurayama_facts(),
    })
    result = pa.analyze_photo(llm, llm, FakeTavily(), FakeMaps(), b"jpeg")
    assert result.confirmed
    assert (result.sake_name, result.brewery) == ("名倉山", "名倉山酒造株式会社")
    assert result.address == "福島県会津若松市千石町2-46"
    assert "data:image" in str(llm.prompts[pa.LabelMatch])
    assert NAGURAYAMA not in result.alternatives


def test_unconfirmed_name_is_not_searched():
    llm = FakeLLM(replies={
        pa.LabelReading: misread_label(brand_candidates=["長良山"]),
        pa.LabelMatch: pa.LabelMatch(number=0),
    })
    result = pa.analyze_photo(llm, llm, FakeTavily(), FakeMaps(), b"jpeg")
    assert not result.confirmed and result.alternatives
    assert (result.sake_name, result.brewery, result.summary_ja) == ("長良山", "", "")
    assert pa.SakeFacts not in llm.prompts


def test_brand_and_brewery_together_need_no_second_look():
    llm = FakeLLM(replies={
        pa.LabelReading: misread_label(brand_candidates=["名倉山"], brewery="名倉山酒造株式会社")})
    _, brand, _ = pa.identify_sake(llm, b"jpeg")
    assert brand == NAGURAYAMA and pa.LabelMatch not in llm.prompts


@pytest.mark.parametrize("number", [-1, 99])
def test_invalid_option_numbers_are_ignored(number):
    llm = FakeLLM(replies={
        pa.LabelReading: misread_label(), pa.LabelMatch: pa.LabelMatch(number=number)})
    assert pa.identify_sake(llm, b"jpeg")[1] is None


def test_search_results_about_something_else_are_dropped():
    llm = FakeLLM(replies={pa.SakeFacts: nagurayama_facts(
        describes_sake=False, summary_ja="検索結果には情報がありません。", brewery="小町酒造")})
    result = pa.look_up_sake(llm, FakeTavily(), FakeMaps(), "名倉山")
    assert (result.brewery, result.summary_ja, result.sources) == ("名倉山酒造", "", [])


def test_web_cannot_move_a_known_brand():
    llm = FakeLLM(replies={pa.SakeFacts: nagurayama_facts(
        brewery="小町酒造株式会社", address="岐阜県各務原市蘇原伊吹町2-15")})
    result = pa.look_up_sake(llm, FakeTavily(), FakeMaps(), "名倉山")
    assert result.brewery == "名倉山酒造"
    # The wrong address is dropped, and the place found is not in Fukushima either
    assert (result.address, result.location) == ("", None)


def test_name_shared_by_breweries_needs_the_brewery(monkeypatch):
    brands = [Brand("泉", "甲酒造", "福島県"), Brand("泉", "乙酒造", "岐阜県")]
    monkeypatch.setattr("utils.sake_brands.load_brands", lambda: brands)
    llm = FakeLLM(replies={pa.SakeFacts: nagurayama_facts(brewery="", address="")})
    assert pa.look_up_sake(llm, FakeTavily(), FakeMaps(), "泉").alternatives == brands
    result = pa.look_up_sake(llm, FakeTavily(), FakeMaps(), "泉", "乙酒造")
    assert (result.brewery, result.alternatives) == ("乙酒造", brands[:1])


def test_evaluation_script_counts_both_steps(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent / "scripts"))
    from evaluate_photo_labels import evaluate

    (tmp_path / "a.jpg").write_bytes(make_photo())
    (tmp_path / "labels.csv").write_text("file,sake_name\na.jpg,名倉山\n", encoding="utf-8")
    llm = FakeLLM(replies={
        pa.LabelReading: misread_label(),
        pa.LabelMatch: lambda m: pa.LabelMatch(number=option_number(m, "名倉山")),
    })
    assert evaluate(llm, tmp_path) == {
        "photos": 1, "first": 0, "checked": 1, "wrong_but_confirmed": 0}


def test_position_follows_the_address(monkeypatch):
    # A same-named business elsewhere must not be linked
    monkeypatch.setattr(FakeMaps, "place_at", {"lat": 35.6, "lng": 139.7})
    location = pa.locate_brewery(FakeMaps(), "旭酒造", "山口県岩国市")
    assert (location.lat, location.place_id) == (34.1, "")
    # An address that only resolves to "Japan" is not a position
    monkeypatch.setattr(FakeMaps, "types", ["country", "political"])
    assert pa.locate_brewery(FakeMaps(), "旭酒造", "???") is None


def test_past_photos_of_the_same_season():
    latest = make_entry("new", "2025-12-20")
    entries = [
        latest, make_entry("feb", "2025-02-01"), make_entry("jan", "2023-01-05"),
        make_entry("summer", "2025-07-01"), make_entry("later", "2025-12-25"),
        make_entry("undated", None),
    ]
    assert [e["id"] for e in photo_map.past_same_season(latest, entries)] == ["feb", "jan"]
    assert photo_map.past_same_season(entries[-1], entries) == []


# -- Search -----------------------------------------------------------------

@pytest.mark.parametrize("query, expected", [
    ("", "abc"), ("　", "abc"), ("!?", "abc"),
    ("獺祭", "a"), ("名倉山酒造", "b"), ("nagurayama", "b"), ("ＮＡＧＵＲＡ", "b"),
    ("純米大吟醸", "b"), ("福島", "b"), ("福島県", "b"), ("Fukushima", "b"),
    ("華やか", "a"), ("fruity", "a"),
    ("冬", "a"), ("Autumn", "b"), ("november", "b"), ("2026", "b"), ("2026-11", "b"),
    ("2026年11月", "b"),
    ("福島　秋", "b"), ("福島 冬", ""), ("存在しない", ""),
    ("東京", "c"), ("東京都", "c"), ("Tokyo", "c"), ("京都", ""), ("京都府", ""), ("Kyoto", ""),
    ("澤乃井", "c"), ("沢乃井", "c"),
])
def test_keyword_search(query, expected):
    entries = [
        make_entry("a"),
        make_entry("b", "2026-11-10", sake_name="名倉山", brewery="名倉山酒造株式会社",
                   address="福島県会津若松市千石町2-46", romaji="Nagurayama",
                   grade="純米大吟醸", summary_ja="", summary_en=""),
        make_entry("c", None, sake_name="澤乃井", brewery="小澤酒造",
                   address="東京都青梅市沢井2-770", summary_ja="", summary_en=""),
    ]
    assert "".join(e["id"] for e in photo_map.search_photos(entries, query)) == expected


# -- Map --------------------------------------------------------------------

def test_markers_group_photos_and_text_cannot_inject():
    evil = make_entry("b", sake_name="</script><img onerror=x> __KEY__",
                      sources=[{"title": "x", "url": "javascript:alert(1)"}])
    markers = photo_map.build_markers([make_entry("a"), evil], {}, "ja")
    assert len(markers) == 1 and len(markers[0]["photos"]) == 2
    assert "query_place_id=PID" in markers[0]["photos"][0]["url"]
    html = photo_map.build_map_html(markers, "KEY")
    assert html.count("</script>") == 2
    assert "<img onerror" not in html and "javascript:" not in html
    assert photo_map._plain("[a](http://x)") == r"\[a\]\(http\://x\)"


# -- Tab --------------------------------------------------------------------

@pytest.fixture
def app(github, monkeypatch):
    monkeypatch.setattr(photo_store.GitHubPhotoStore.__init__, "__defaults__",
                        (photo_store.DEFAULT_BRANCH, github.url))
    llm = FakeLLM()
    monkeypatch.setattr(photo_map, "create_llm", lambda *a: llm)
    monkeypatch.setattr(photo_map, "TavilyClient", FakeTavily)
    monkeypatch.setattr(photo_map.googlemaps, "Client", FakeMaps)
    monkeypatch.setattr(photo_map, "time", SimpleNamespace(sleep=lambda s: None))
    st.cache_data.clear()
    st.cache_resource.clear()

    at = AppTest.from_file(APP, default_timeout=40)
    at.secrets.update({
        "OPENAI_API_KEY": "sk-x", "TAVILY_API_KEY": "tvly-x", "GOOGLE_MAPS_API_KEY": "AIzaX",
        "PHOTO_GITHUB_TOKEN": "t", "PHOTO_GITHUB_REPO": "me/photos",
        "PHOTO_ADMIN_PASSWORD": "pw",
    })
    at.llm = llm
    return at


def button(at, label):
    return next(b for b in at.button if b.label == label)


def upload(at, data, name="sake.jpg"):
    at.file_uploader[0].set_value((name, data, "image/jpeg")).run()
    button(at, "写真を解析").click().run()
    return at


def test_upload_check_publish_and_delete(app, github):
    make_store(github).add(make_entry("old", "2023-01-05", "2023-01-06T10:00:00+09:00"),
                           make_photo(), make_photo(size=(9, 9)), None)
    at = upload(app.run(), make_photo("2024:12:30 10:00:00"))
    assert not at.exception and not at.error
    assert [t.value for t in at.text_input[1:4]] == ["獺祭", "株式会社獺祭", "山口県岩国市周東町獺越2167-4"]
    assert at.date_input[0].value == date(2024, 12, 30)
    assert len(make_store(github).load()["entries"]) == 1  # nothing is public yet
    at.text_input(key="photo_search").set_value("存在しない").run()

    button(at, "地図に公開").click().run()
    assert not at.exception and not at.error
    entry = make_store(github).load()["entries"][-1]
    assert entry["taken_on"] == "2024-12-30" and entry["date_from_file"]
    assert at.text_input(key="photo_search").value == ""
    assert (entry["romaji"], entry["grade"]) == ("Dassai", "純米大吟醸")
    assert entry["lat"] == 34.1 and entry["summary_ja"] == "華やかな香り。"
    assert "2023-01-05" in at.llm.prompts[pa.PageComment][1].content
    assert any("新しい獺祭です。" in i.value for i in at.info)
    assert "同じ季節（冬）の過去の写真" in [s.value for s in at.subheader]

    form = at.text_input[-1]
    form.set_value("wrong")
    button(at, "削除").click().run()
    assert len(make_store(github).load()["entries"]) == 2
    at.text_input[-1].set_value("pw")
    button(at, "削除").click().run()
    assert [e["id"] for e in make_store(github).load()["entries"]] == ["old"]


def test_non_sake_photo_is_rejected(app, github):
    app.llm.replies[pa.LabelReading] = pa.LabelReading(
        is_sake_bottle=False, label_text="", romaji="", brand_candidates=[], grade="", brewery="")
    at = upload(app.run(), make_photo())
    assert at.warning and "地図に公開" not in [b.label for b in at.button]
    assert not github.refs


def test_search_filters_map_and_gallery(app, github, monkeypatch):
    pages = []
    monkeypatch.setattr(photo_map, "show_html", lambda html, height: pages.append(html))
    store = make_store(github)
    store.add(make_entry("a"), make_photo(), b"t", None)
    store.add(make_entry("b", "2025-07-01", sake_name="名倉山", lat=37.5), make_photo(), b"t", None)
    at = app.run()
    assert "獺祭" in pages[-1] and "名倉山" in pages[-1]

    at.text_input(key="photo_search").set_value("名倉山").run()
    assert not at.exception
    assert "獺祭" not in pages[-1] and "名倉山" in pages[-1]
    assert "検索結果（1件）" in [s.value for s in at.subheader]

    at.text_input(key="photo_search").set_value("なし").run()
    assert any("該当する写真がありません" in i.value for i in at.info)
    at.text_input(key="photo_search").set_value("").run()
    assert not any("検索結果" in s.value for s in at.subheader)


def test_correcting_a_misread_name(app, github):
    app.llm.replies.update({
        pa.LabelReading: misread_label(brand_candidates=["長良山"]),
        pa.LabelMatch: pa.LabelMatch(number=0),
        pa.SakeFacts: nagurayama_facts(),
    })
    at = upload(app.run(), make_photo("2024:11:10 10:00:00"))
    assert any("確認できません" in w.value for w in at.warning)
    at.text_input[0].set_value("名倉山")
    at.date_input[0].set_value(date(2024, 11, 9))
    button(at, "再検索").click().run()
    assert not at.exception and not at.error and not at.warning
    assert [t.value for t in at.text_input[:3]] == [
        "名倉山", "名倉山酒造株式会社", "福島県会津若松市千石町2-46"]
    assert at.date_input[0].value == date(2024, 11, 9)

    button(at, "地図に公開").click().run()
    entry = make_store(github).load()["entries"][0]
    assert (entry["sake_name"], entry["summary_ja"]) == ("名倉山", "会津の酒。")


def test_choosing_another_brand(app):
    app.llm.replies.update({
        pa.LabelReading: misread_label(), pa.LabelMatch: pa.LabelMatch(number=0),
        pa.SakeFacts: nagurayama_facts(),
    })
    at = upload(app.run(), make_photo())
    next(b for b in at.button if b.label.startswith("名倉山")).click().run()
    assert at.text_input[0].value == "名倉山" and not at.warning
    assert not any(b.label.startswith("名倉山") for b in at.button)


def test_analysis_limit(app, monkeypatch):
    monkeypatch.setattr(photo_map, "MAX_ANALYSES_PER_DAY", 0)
    at = upload(app.run(), make_photo())
    assert "上限" in at.warning[0].value and not app.llm.prompts


def test_tab_without_setup_leaves_the_app_working(app):
    del app.secrets["PHOTO_GITHUB_TOKEN"]
    at = app.run()
    assert not at.exception
    assert any("PHOTO_GITHUB_TOKEN" in i.value for i in at.info)
    assert at.chat_input
