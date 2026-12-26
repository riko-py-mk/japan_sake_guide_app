"""
Regression tests for the agent, place search and chat rendering.

Everything runs offline: only the Google HTTP layer and the LLM are faked.
Run with: python -m pytest
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import googlemaps
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from streamlit.testing.v1 import AppTest

from agents import sake_agent
from agents.sake_agent import _compact_history, run_sake_agent
from agents.tools import create_sake_tools
from utils.map_data import strip_map_data, to_script_json

APP = str(Path(__file__).parent / "app.py")
DELIM = "=" * 50
PLACES_OUTPUT = (
    f"Sake locations in Tokyo:\n{DELIM}\nMAP_DATA_START\n"
    f'{{"locations": []}}\nMAP_DATA_END\n{DELIM}\nfooter'
)


class FakeAgent:
    """Appends fixed messages, as the compiled graph would."""

    def __init__(self, *new_messages):
        self.new_messages = list(new_messages)

    def invoke(self, state):
        return {"messages": state["messages"] + self.new_messages}


def place_turn():
    call = {"name": "search_sake_places", "args": {}, "id": "1"}
    return [
        AIMessage("", tool_calls=[call]),
        ToolMessage(PLACES_OUTPUT, tool_call_id="1"),
        AIMessage("LLM summary"),
    ]


@pytest.fixture
def details_requests(monkeypatch):
    """Fake Google responses; returns the params of each Place Details request."""
    seen = []
    location = {"location": {"lat": 35.0, "lng": 139.0}}

    def request(self, url, params, *args, **kwargs):
        if "geocode" in url:
            return {"results": [{"geometry": location}]}
        if "details" in url:
            seen.append(params)
            return {"result": {
                "formatted_address": "Addr", "geometry": location, "website": "https://e.com",
                "photos": [{"photo_reference": "ref"}],
                "reviews": [{"rating": 5, "text": "good"}],
            }}
        keyword = params.get("keyword") or params.get("query")
        return {"results": [
            {"place_id": f"{keyword}-{i}", "name": keyword, "geometry": location}
            for i in range(20)
        ]}

    monkeypatch.setattr(googlemaps.Client, "_request", request)
    return seen


def search_places(**kwargs):
    tools = create_sake_tools("tvly-x", google_maps_api_key="AIzaX")
    tool = next(t for t in tools if t.name == "search_sake_places")
    output = tool.invoke(kwargs)
    block = output.split("MAP_DATA_START")[1].split("MAP_DATA_END")[0]
    return output, json.loads(block)["locations"]


def test_place_search_answers_only_its_own_turn():
    response, history = run_sake_agent(FakeAgent(*place_turn()), "Find sake shops in Tokyo")
    assert response == PLACES_OUTPUT

    # History as older sessions stored it, i.e. with the map block still present
    for past in (history, [HumanMessage("q"), *place_turn()]):
        response, _ = run_sake_agent(FakeAgent(AIMessage("About Dassai")), "Dassai 23?", past)
        assert response == "About Dassai"


def test_place_details_are_returned(details_requests):
    _, locations = search_places(location="東京")
    assert len(locations) == len(details_requests) == 10
    assert all(p["photos"] and p["reviews"] and p["website"] for p in locations)
    assert {p["language"] for p in details_requests} == {"ja"}


def test_both_returns_shops_and_restaurants(details_requests):
    _, locations = search_places(location="Tokyo", search_type="both")
    assert {"sake shop", "izakaya"} <= {p["name"] for p in locations}


def test_brand_search_does_not_claim_availability(details_requests):
    output, _ = search_places(location="Tokyo", sake_name="Dassai")
    assert "may serve Dassai" in output
    assert "serving Dassai" not in output


def test_history_is_bounded_and_keeps_tool_pairs():
    messages = []
    for i in range(sake_agent.MAX_HISTORY_TURNS + 5):
        turn = place_turn()
        turn[1] = ToolMessage(PLACES_OUTPUT + "x" * 9000, tool_call_id="1")
        messages += [HumanMessage(f"q{i}"), *turn]

    history = _compact_history(messages)

    assert history[0].content == "q5"
    assert len(history) == sake_agent.MAX_HISTORY_TURNS * 4
    tool_messages = [m for m in history if isinstance(m, ToolMessage)]
    assert all("MAP_DATA" not in m.content for m in tool_messages)
    assert all(
        len(m.content) <= sake_agent.MAX_HISTORY_TOOL_CHARS + 3 for m in tool_messages
    )


def test_llm_never_sees_map_data(monkeypatch, details_requests):
    """Runs the real graph: tool output reaches the UI intact but the LLM stripped."""
    prompts = []

    class FakeLLM:
        def __init__(self, **kwargs):
            pass

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            prompts.append(messages)
            if len(prompts) == 1:
                call = {"name": "search_sake_places", "args": {"location": "Tokyo"}, "id": "1"}
                return AIMessage("", tool_calls=[call])
            return AIMessage("done")

    monkeypatch.setattr(sake_agent, "ChatOpenAI", FakeLLM)
    agent = sake_agent.create_sake_agent("sk-x", "tvly-x", google_maps_api_key="AIzaX")
    response, _ = run_sake_agent(agent, "Find sake shops in Tokyo")

    assert "MAP_DATA_START" in response
    tool_text = prompts[1][-1].content
    assert "Sake locations in Tokyo" in tool_text
    assert "MAP_DATA" not in tool_text


def test_default_model_request_and_reply(monkeypatch):
    """Real OpenAI client against a local server speaking the Responses API format."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            if len(requests) == 1:
                item = {"type": "function_call", "id": "fc_1", "call_id": "c1",
                        "name": "get_sake_rankings", "arguments": "{}", "status": "completed"}
            else:
                item = {"type": "message", "id": f"msg_{len(requests)}", "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "新政です", "annotations": []}]}
            reasoning = {"type": "reasoning", "id": f"rs_{len(requests)}", "summary": []}
            reply = json.dumps({
                "id": f"resp_{len(requests)}", "object": "response", "created_at": 0, "status": "completed",
                "model": body["model"], "output": [reasoning, item],
                "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    try:
        agent = sake_agent.create_sake_agent("sk-x", "tvly-x")
        response, history = run_sake_agent(agent, "人気の日本酒は？")
        follow_up, _ = run_sake_agent(agent, "他には？", history)
    finally:
        server.shutdown()
        server.server_close()

    assert response == follow_up == "新政です"
    path, body = requests[0]
    assert path == "/v1/responses"
    assert body["model"] == sake_agent.DEFAULT_OPENAI_MODEL
    assert body["reasoning"]["effort"] == "low"
    assert "temperature" not in body
    assert len(body["tools"]) == 8
    outputs = [i for i in requests[1][1]["input"] if i.get("type") == "function_call_output"]
    assert outputs and outputs[0]["call_id"] == "c1"


def test_map_data_helpers():
    assert "MAP_DATA" not in strip_map_data(PLACES_OUTPUT)
    assert strip_map_data(PLACES_OUTPUT).endswith("footer")
    value = {"name": "</script><script>alert(1)</script> 獺祭"}
    assert "<" not in to_script_json(value)
    assert json.loads(to_script_json(value)) == value


def app(content):
    at = AppTest.from_file(APP, default_timeout=40)
    at.secrets["OPENAI_API_KEY"] = "sk-x"
    at.secrets["TAVILY_API_KEY"] = "tvly-x"
    at.secrets["GOOGLE_MAPS_API_KEY"] = "AIzaX"
    at.session_state["messages"] = [{"role": "assistant", "content": content}]
    return at


def test_chat_shows_no_diagnostics():
    at = app("Kubota is from Niigata, see the map. 地図").run()
    assert not at.exception
    assert not at.warning and not at.tabs[0].info


def test_chat_renders_map_answer():
    content = PLACES_OUTPUT.replace("[]", '[{"name": "Shop", "lat": 35, "lng": 139}]')
    at = app(content).run()
    assert not at.exception and not at.error
    assert not any("MAP_DATA" in m.value for m in at.markdown)
    assert any("Map View" in s.value for s in at.subheader)


def test_new_answer_has_no_debug_panel(monkeypatch):
    monkeypatch.setattr(
        sake_agent, "run_sake_agent", lambda *a: ("Any location, see 地図", [])
    )
    at = app("hello").run()
    at.chat_input[0].set_value("hi").run()
    assert not at.exception
    assert at.session_state["messages"][-1]["content"] == "Any location, see 地図"
    assert not at.expander and not at.tabs[0].info
