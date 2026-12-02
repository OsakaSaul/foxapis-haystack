# SPDX-FileCopyrightText: 2026 FoxAPIs
#
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock, patch

import pytest
from haystack.tools import Tool, Toolset
from haystack.utils import Secret

from haystack_integrations.tools.foxapis import FoxAPIsError, FoxAPIsToolset

DEMO_KEY = "fxp_live_DEMO00000000000000000000000"


def reply(status=200, payload=None, text=None):
    r = MagicMock()
    r.status_code = status
    body = json.dumps(payload) if text is None else text
    r.text = body
    r.json.side_effect = lambda: json.loads(body)
    return r


@pytest.fixture
def toolset(monkeypatch):
    monkeypatch.setenv("FOXAPIS_API_KEY", DEMO_KEY)
    return FoxAPIsToolset()


class TestFoxAPIsToolset:
    def test_is_a_toolset_with_seven_tools(self, toolset):
        assert isinstance(toolset, Toolset)
        names = [t.name for t in toolset]
        assert names == list(FoxAPIsToolset.TOOL_NAMES)
        assert len(names) == 7
        assert all(isinstance(t, Tool) for t in toolset)

    def test_every_tool_has_a_json_schema_and_description(self, toolset):
        for t in toolset:
            assert t.description
            assert t.parameters["type"] == "object"
            assert "properties" in t.parameters

    def test_tool_names_keeps_only_those(self, monkeypatch):
        monkeypatch.setenv("FOXAPIS_API_KEY", DEMO_KEY)
        ts = FoxAPIsToolset(tool_names=["foxapis_layoffs", "foxapis_find_work_email"])
        assert sorted(t.name for t in ts) == ["foxapis_find_work_email", "foxapis_layoffs"]

    def test_unknown_tool_name_is_refused(self, monkeypatch):
        monkeypatch.setenv("FOXAPIS_API_KEY", DEMO_KEY)
        with pytest.raises(ValueError):
            FoxAPIsToolset(tool_names=["nope"])

    def test_post_tool_sends_bearer_key_and_drops_empty_fields(self, toolset):
        with patch("haystack_integrations.tools.foxapis.toolset.requests.request", return_value=reply(payload={"email": None})) as req:
            out = next(t for t in toolset if t.name == "foxapis_find_work_email").invoke(website="example.com")
        args, kwargs = req.call_args
        assert args == ("POST", "https://api.foxapis.com/v1/find_email")
        assert kwargs["headers"]["Authorization"] == "Bearer " + DEMO_KEY
        assert kwargs["json"] == {"website": "example.com"}
        assert json.loads(out) == {"email": None}

    def test_get_tool_sends_query_params(self, toolset):
        with patch("haystack_integrations.tools.foxapis.toolset.requests.request", return_value=reply(payload={"rows": []})) as req:
            next(t for t in toolset if t.name == "foxapis_layoffs").invoke(company="Example", state="CA", limit=3)
        args, kwargs = req.call_args
        assert args == ("GET", "https://api.foxapis.com/v1/layoffs/list")
        assert kwargs["params"] == {"company": "Example", "state": "CA", "limit": 3}
        assert kwargs["json"] is None

    def test_company_snapshot_waits_for_the_job(self, toolset):
        answers = [
            reply(status=202, payload={"job_id": "j1"}),
            reply(payload={"status": "running"}),
            reply(payload={"status": "done", "result": {"name": "Example"}}),
        ]
        with patch("haystack_integrations.tools.foxapis.toolset.requests.request", side_effect=answers) as req, patch(
            "haystack_integrations.tools.foxapis.toolset.time.sleep"
        ):
            out = next(t for t in toolset if t.name == "foxapis_company_snapshot").invoke(angle="supplier_contract", name="Example")
        assert [c.args[1] for c in req.call_args_list] == [
            "https://api.foxapis.com/v1/get_company_snapshot",
            "https://api.foxapis.com/v1/jobs/j1",
            "https://api.foxapis.com/v1/jobs/j1",
        ]
        assert json.loads(out)["status"] == "done"

    def test_http_error_raises_foxapis_error(self, toolset):
        with patch("haystack_integrations.tools.foxapis.toolset.requests.request", return_value=reply(status=401, text='{"detail":"bad key"}')):
            with pytest.raises(Exception) as err:
                next(t for t in toolset if t.name == "foxapis_enrich_person").invoke(name="Jane Example")
        assert "401" in str(err.value)

    def test_missing_key_is_a_plain_error(self, monkeypatch):
        monkeypatch.delenv("FOXAPIS_API_KEY", raising=False)
        ts = FoxAPIsToolset(api_key=Secret.from_env_var("FOXAPIS_API_KEY", strict=False))
        with pytest.raises(Exception) as err:
            next(t for t in ts if t.name == "foxapis_layoffs").invoke(company="Example")
        assert "FOXAPIS_API_KEY" in str(err.value)

    def test_serialization_never_writes_the_key(self, toolset):
        data = toolset.to_dict()
        assert DEMO_KEY not in json.dumps(data)
        again = FoxAPIsToolset.from_dict(data)
        assert [t.name for t in again] == [t.name for t in toolset]
        assert issubclass(FoxAPIsError, RuntimeError)
