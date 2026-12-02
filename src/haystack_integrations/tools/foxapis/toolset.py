# SPDX-FileCopyrightText: 2026 FoxAPIs
#
# SPDX-License-Identifier: MIT

"""A Haystack Toolset for FoxAPIs: sourced company, person, funding, layoff and executive-change records."""

import json
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

import requests
from haystack.tools import Tool, Toolset
from haystack.utils import Secret, deserialize_secrets_inplace

DEFAULT_BASE_URL = "https://api.foxapis.com"
USER_AGENT = "foxapis-haystack/0.1.0"
_PENDING = ("queued", "running", "pending", "processing")


class FoxAPIsError(RuntimeError):
    """Raised when FoxAPIs answers with an error."""


def _obj(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


_STR = {"type": "string"}


def _s(description: str) -> Dict[str, Any]:
    return {"type": "string", "description": description}


def _i(description: str) -> Dict[str, Any]:
    return {"type": "integer", "description": description}


class FoxAPIsToolset(Toolset):
    """
    Seven tools that read sourced company and people records from https://api.foxapis.com.

    Credits are spent from the account of the key; what each call costs is listed at
    https://foxapis.com/pricing. A key with free starting credits: https://foxapis.com/trial

    ```python
    from haystack.components.agents import Agent
    from haystack.components.generators.chat import OpenAIChatGenerator
    from haystack_integrations.tools.foxapis import FoxAPIsToolset

    agent = Agent(chat_generator=OpenAIChatGenerator(), tools=FoxAPIsToolset())
    ```

    The key is read from the environment variable `FOXAPIS_API_KEY` unless you pass `api_key`.
    """

    TOOL_NAMES = (
        "foxapis_enrich_person",
        "foxapis_find_work_email",
        "foxapis_company_snapshot",
        "foxapis_form_d_raises",
        "foxapis_layoffs",
        "foxapis_executive_changes",
        "foxapis_federal_contract_awards",
    )

    def __init__(
        self,
        api_key: Secret = Secret.from_env_var("FOXAPIS_API_KEY"),  # noqa: B008
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = 60,
        poll_seconds: int = 90,
        tool_names: Optional[List[str]] = None,
    ) -> None:
        """
        :param api_key: The FoxAPIs key, as a Haystack Secret. Defaults to the environment variable `FOXAPIS_API_KEY`.
        :param base_url: The FoxAPIs address.
        :param timeout: Seconds to wait for one HTTP call.
        :param poll_seconds: Seconds to wait for a background job (the company snapshot runs as one).
        :param tool_names: Keep only these tools (names from `TOOL_NAMES`). Default: all seven.
        """
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.poll_seconds = poll_seconds
        self.tool_names = list(tool_names) if tool_names else None
        unknown = [n for n in (self.tool_names or []) if n not in self.TOOL_NAMES]
        if unknown:
            raise ValueError(f"Unknown tool name(s): {unknown}. Choose from {list(self.TOOL_NAMES)}.")
        tools = self._make_tools()
        if self.tool_names:
            tools = [t for t in tools if t.name in self.tool_names]
        super().__init__(tools=tools)

    # ---- HTTP

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
    ) -> Any:
        key = self.api_key.resolve_value()
        if not key:
            raise FoxAPIsError("Set FOXAPIS_API_KEY or pass api_key. Free starting credits: https://foxapis.com/trial")
        params = {k: v for k, v in (query or {}).items() if v not in (None, "")}
        payload = {k: v for k, v in body.items() if v is not None} if body is not None else None
        response = requests.request(
            method,
            self.base_url + path,
            params=params or None,
            json=payload,
            headers={"Authorization": "Bearer " + key, "User-Agent": USER_AGENT},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise FoxAPIsError(f"FoxAPIs {response.status_code}: {response.text[:200]}")
        try:
            data = response.json() if response.text else None
        except ValueError:
            data = {"raw": response.text}
        if response.status_code == 202 and isinstance(data, dict) and data.get("job_id"):
            return self._wait_for_job(str(data["job_id"]))
        return data

    def _wait_for_job(self, job_id: str) -> Any:
        deadline = time.monotonic() + self.poll_seconds
        last: Any = None
        while time.monotonic() < deadline:
            last = self._request("GET", "/v1/jobs/" + urllib.parse.quote(job_id, safe=""))
            state = last.get("status") if isinstance(last, dict) else None
            if state not in _PENDING:
                return last
            time.sleep(3)
        return last

    @staticmethod
    def _text(payload: Any) -> str:
        return json.dumps(payload, indent=2, default=str)

    # ---- tool functions (each returns the JSON answer as text)

    def _enrich_person(
        self,
        name: str,
        company: Optional[str] = None,
        title: Optional[str] = None,
        linkedin_url: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> str:
        body = {"name": name, "company": company, "title": title, "linkedin_url": linkedin_url, "domain": domain, "mode": "light"}
        return self._text(self._request("POST", "/v1/enrich_person", body=body))

    def _find_work_email(self, website: str, name: Optional[str] = None) -> str:
        return self._text(self._request("POST", "/v1/find_email", body={"website": website, "name": name}))

    def _company_snapshot(self, angle: str, name: Optional[str] = None, domain: Optional[str] = None) -> str:
        body = {"angle": angle, "name": name, "domain": domain}
        return self._text(self._request("POST", "/v1/get_company_snapshot", body=body))

    def _form_d_raises(
        self,
        state: Optional[str] = None,
        industry: Optional[str] = None,
        amount_min: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 10,
    ) -> str:
        query = {"state": state, "industry": industry, "amount_min": amount_min, "date_from": date_from, "date_to": date_to, "limit": limit}
        return self._text(self._request("GET", "/v1/raises/form-d/list", query=query))

    def _layoffs(
        self,
        company: Optional[str] = None,
        state: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        min_employees: Optional[int] = None,
        limit: int = 10,
    ) -> str:
        query = {"company": company, "state": state, "date_from": date_from, "date_to": date_to, "min_employees": min_employees, "limit": limit}
        return self._text(self._request("GET", "/v1/layoffs/list", query=query))

    def _executive_changes(
        self,
        company: Optional[str] = None,
        person: Optional[str] = None,
        cik: Optional[int] = None,
        filed_from: Optional[str] = None,
        filed_to: Optional[str] = None,
        page_size: int = 10,
    ) -> str:
        body = {"company": company, "person": person, "cik": cik, "filed_from": filed_from, "filed_to": filed_to, "page_size": page_size}
        return self._text(self._request("POST", "/v1/executive_changes", body=body))

    def _federal_contract_awards(
        self,
        company: Optional[str] = None,
        recipient_uei: Optional[str] = None,
        award_id: Optional[str] = None,
        page_size: int = 10,
    ) -> str:
        body = {"company": company, "recipient_uei": recipient_uei, "award_id": award_id, "page_size": page_size}
        return self._text(self._request("POST", "/v1/contracts/award", body=body))

    # ---- tool definitions

    def _make_tools(self) -> List[Tool]:
        def tool(name: str, description: str, parameters: Dict[str, Any], fn: Callable[..., str]) -> Tool:
            return Tool(name=name, description=description, parameters=parameters, function=fn)

        return [
            tool(
                "foxapis_enrich_person",
                "Resolve a named person to sourced identity and contact fields. Use when you need who a person is "
                "and how to reach them. Do not use it for credit, employment or housing decisions.",
                _obj(
                    {
                        "name": _s("Full name of the person."),
                        "company": _s("Their company, if known."),
                        "title": _s("Their job title, if known."),
                        "linkedin_url": _s("LinkedIn profile address, if known."),
                        "domain": _s("Company web domain, if known."),
                    },
                    ["name"],
                ),
                self._enrich_person,
            ),
            tool(
                "foxapis_find_work_email",
                "Find the best work email for a person at a company website, with its verification status. "
                "Charged only when an email is found.",
                _obj(
                    {
                        "website": _s("Company website or domain, for example example.com."),
                        "name": _s("The full name of the person, when known."),
                    },
                    ["website"],
                ),
                self._find_work_email,
            ),
            tool(
                "foxapis_company_snapshot",
                "Short sourced snapshot of one company, written for one decision. It runs in the background and "
                "this tool waits for the result. Free when the company cannot be found.",
                _obj(
                    {
                        "angle": {
                            "type": "string",
                            "description": "The decision the snapshot is for.",
                            "enum": [
                                "supplier_contract",
                                "job_offer",
                                "acquirer",
                                "acquihire",
                                "lender_landlord",
                                "selling_to",
                                "investor_partner",
                                "reseller",
                                "compete",
                                "franchise",
                            ],
                        },
                        "name": _s("Company name."),
                        "domain": _s("Company web domain."),
                    },
                    ["angle"],
                ),
                self._company_snapshot,
            ),
            tool(
                "foxapis_form_d_raises",
                "List recent private-placement raises filed on Form D, newest first, each with its record link. "
                "Each returned record is charged, so keep limit small.",
                _obj(
                    {
                        "state": _s("Two-letter US state code."),
                        "industry": _s("Industry group text."),
                        "amount_min": _i("Smallest offering amount in US dollars."),
                        "date_from": _s("Filed on or after this date (YYYY-MM-DD)."),
                        "date_to": _s("Filed on or before this date (YYYY-MM-DD)."),
                        "limit": _i("Most records to return."),
                    }
                ),
                self._form_d_raises,
            ),
            tool(
                "foxapis_layoffs",
                "List US layoff notices with company, place, headcount and the notice link. "
                "Each returned record is charged, so keep limit small.",
                _obj(
                    {
                        "company": _s("Company name words."),
                        "state": _s("Two-letter US state code."),
                        "date_from": _s("Notices on or after this date (YYYY-MM-DD)."),
                        "date_to": _s("Notices on or before this date (YYYY-MM-DD)."),
                        "min_employees": _i("Smallest number of affected employees."),
                        "limit": _i("Most records to return."),
                    }
                ),
                self._layoffs,
            ),
            tool(
                "foxapis_executive_changes",
                "Executive appointments and departures reported in company filings, newest first, with the filing "
                "link. Each returned filing is charged, so keep page_size small.",
                _obj(
                    {
                        "company": _s("Words from the company name."),
                        "person": _s("First and last name of the person."),
                        "cik": _i("The company's registry number (CIK)."),
                        "filed_from": _s("Filed on or after this date (YYYY-MM-DD)."),
                        "filed_to": _s("Filed on or before this date (YYYY-MM-DD)."),
                        "page_size": _i("Most filings to return."),
                    }
                ),
                self._executive_changes,
            ),
            tool(
                "foxapis_federal_contract_awards",
                "US federal contract awards with recipient, agency, amount, dates and the official record link. "
                "Give exactly one of company, recipient_uei or award_id.",
                _obj(
                    {
                        "company": _s("Words from the company name."),
                        "recipient_uei": _s("The 12-character Unique Entity ID of the recipient."),
                        "award_id": _s("One award id."),
                        "page_size": _i("Most records to return."),
                    }
                ),
                self._federal_contract_awards,
            ),
        ]

    # ---- serialization (the key is a Secret, never written out as text)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": f"{self.__class__.__module__}.{self.__class__.__name__}",
            "data": {
                "api_key": self.api_key.to_dict(),
                "base_url": self.base_url,
                "timeout": self.timeout,
                "poll_seconds": self.poll_seconds,
                "tool_names": self.tool_names,
            },
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FoxAPIsToolset":
        inner = dict(data.get("data", {}))
        deserialize_secrets_inplace(inner, keys=["api_key"])
        return cls(**inner)
