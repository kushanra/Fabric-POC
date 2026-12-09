"""
Release-time checks against Fabric / Power BI.

- ``find_running_pipelines``: is a pipeline run in progress in the target
  environment? Releasing on top of a running master/silver/gold run competes
  for Spark capacity and swaps code underneath it.
- ``probe_model`` / ``refresh_model``: does a semantic model still answer a
  query and complete a refresh? A release that publishes cleanly can still
  leave Direct Lake models unable to read Curated.

All calls use the release service principal through ``token_credential``.
"""

from __future__ import annotations

import glob
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

FABRIC_API = "https://api.fabric.microsoft.com/v1"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
POWERBI_API = "https://api.powerbi.com/v1.0/myorg"
POWERBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"

ACTIVE_JOB_STATES = {"NotStarted", "InProgress"}


class ReleaseChecksClient:
    def __init__(self, token_credential, session: Optional[requests.Session] = None, timeout: int = 120):
        self._credential = token_credential
        self._session = session or requests.Session()
        self._timeout = timeout

    def _request(self, method: str, url: str, scope: str, body: Optional[dict] = None) -> tuple[int, Any]:
        """Returns (status, parsed body). Network errors become status 0 so callers can report them."""
        try:
            token = self._credential.get_token(scope).token
            response = self._session.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=body,
                timeout=self._timeout,
            )
        except Exception as exc:  # token or transport failure
            return 0, {"error": str(exc)}
        try:
            parsed = response.json() if response.content else {}
        except ValueError:
            parsed = {"error": response.text[:500]}
        return response.status_code, parsed

    # -- Fabric core ---------------------------------------------------------

    def list_items(self, workspace_id: str, item_type: str) -> Optional[dict[str, str]]:
        """displayName -> item id for one item type. None when the workspace cannot be listed."""
        items: dict[str, str] = {}
        url = f"{FABRIC_API}/workspaces/{workspace_id}/items?type={item_type}"
        while url:
            status, body = self._request("GET", url, FABRIC_SCOPE)
            if status != 200:
                return None
            for item in body.get("value", []):
                items[item.get("displayName")] = item.get("id")
            url = body.get("continuationUri")
        return items

    def active_job_instances(self, workspace_id: str, item_id: str) -> Optional[list[dict[str, Any]]]:
        status, body = self._request("GET", f"{FABRIC_API}/workspaces/{workspace_id}/items/{item_id}/jobs/instances", FABRIC_SCOPE)
        if status != 200:
            return None
        return [job for job in body.get("value", []) if job.get("status") in ACTIVE_JOB_STATES]

    # -- Semantic models -----------------------------------------------------

    def execute_dax(self, workspace_id: str, dataset_id: str, query: str) -> tuple[str, str]:
        """
        Run one DAX query. Returns (outcome, detail) where outcome is:
          "ok"        the query returned
          "error"     the model answered with an error (HTTP 400 or an error in the result)
          "unchecked" the query could not be run at all (auth, permissions, throttling, network)
        """
        status, body = self._request(
            "POST",
            f"{POWERBI_API}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries",
            POWERBI_SCOPE,
            {"queries": [{"query": query}], "serializerSettings": {"includeNulls": True}},
        )
        if status == 200:
            for result in body.get("results", []):
                if result.get("error"):
                    return "error", _short(result["error"])
            return "ok", ""
        if status == 400:
            return "error", _short(body)
        return "unchecked", f"HTTP {status}: {_short(body)}"

    def latest_refresh(self, workspace_id: str, dataset_id: str) -> tuple[int, Optional[dict[str, Any]]]:
        status, body = self._request(
            "GET", f"{POWERBI_API}/groups/{workspace_id}/datasets/{dataset_id}/refreshes?$top=1", POWERBI_SCOPE
        )
        entries = body.get("value", []) if status == 200 else []
        return status, (entries[0] if entries else None)

    def start_refresh(self, workspace_id: str, dataset_id: str) -> tuple[int, Any]:
        return self._request(
            "POST",
            f"{POWERBI_API}/groups/{workspace_id}/datasets/{dataset_id}/refreshes",
            POWERBI_SCOPE,
            {"notifyOption": "NoNotification"},
        )


def _short(value: Any, limit: int = 400) -> str:
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= limit else text[:limit] + "..."


# ---------------------------------------------------------------------------
# Running pipelines
# ---------------------------------------------------------------------------

def find_running_pipelines(client: ReleaseChecksClient, workspaces: dict[str, str]) -> tuple[list[str], list[str]]:
    """
    Look for pipeline runs in progress.

    ``workspaces`` maps a label (layer name) to a workspace id.
    Returns (running, unchecked): pipelines with an active run, and things that
    could not be checked.
    """
    running: list[str] = []
    unchecked: list[str] = []
    for label, workspace_id in workspaces.items():
        pipelines = client.list_items(workspace_id, "DataPipeline")
        if pipelines is None:
            unchecked.append(f"{label} workspace (could not list pipelines)")
            continue
        for name, item_id in sorted(pipelines.items()):
            active = client.active_job_instances(workspace_id, item_id)
            if active is None:
                unchecked.append(f"{name} ({label})")
            elif active:
                started = active[0].get("startTimeUtc") or "start time unknown"
                running.append(f"{name} ({label}) - {active[0].get('status')}, started {started}")
    return running, unchecked


# ---------------------------------------------------------------------------
# Semantic model health
# ---------------------------------------------------------------------------

def model_tables(model_dir: str) -> list[str]:
    """Table names of a semantic model in the repo; Direct Lake tables when it has any."""
    direct_lake: list[str] = []
    all_tables: list[str] = []
    for path in sorted(glob.glob(os.path.join(model_dir, "definition", "tables", "*.tmdl"))):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError:
            continue
        match = re.search(r"^table\s+(.+?)\s*$", text, re.MULTILINE)
        if not match:
            continue
        name = match.group(1)
        if len(name) >= 2 and name[0] == "'" and name[-1] == "'":
            name = name[1:-1].replace("''", "'")
        all_tables.append(name)
        if re.search(r"^\s*mode:\s*directLake\s*$", text, re.MULTILINE):
            direct_lake.append(name)
    return direct_lake or all_tables


def _dax_table(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


@dataclass
class ProbeResult:
    outcome: str  # "ok", "error" (the model answered with an error) or "unchecked" (could not query it)
    detail: str = ""
    failing_tables: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"

    @property
    def checked(self) -> bool:
        return self.outcome != "unchecked"


def probe_model(client: ReleaseChecksClient, workspace_id: str, dataset_id: str, tables: list[str]) -> ProbeResult:
    """Count the rows of every table. A table Direct Lake cannot read makes the query fail."""
    if not tables:
        outcome, detail = client.execute_dax(workspace_id, dataset_id, 'EVALUATE ROW("ok", 1)')
        return ProbeResult(outcome, detail)
    columns = ", ".join(f'"t{i}", COUNTROWS({_dax_table(t)})' for i, t in enumerate(tables))
    outcome, detail = client.execute_dax(workspace_id, dataset_id, f"EVALUATE ROW({columns})")
    if outcome != "error":
        return ProbeResult(outcome, detail)
    # Find which tables fail so the message names them.
    failing = []
    for table in tables:
        table_outcome, _ = client.execute_dax(
            workspace_id, dataset_id, f'EVALUATE ROW("n", COUNTROWS({_dax_table(table)}))'
        )
        if table_outcome == "error":
            failing.append(table)
    return ProbeResult("error", detail, failing)


@dataclass
class RefreshResult:
    status: str  # Completed, Failed, Disabled, Cancelled, Timeout or NotStarted
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "Completed"

    @property
    def failed(self) -> bool:
        """The refresh ran and did not complete (as opposed to not starting or still running)."""
        return self.status in {"Failed", "Disabled", "Cancelled"}


def refresh_model(
    client: ReleaseChecksClient,
    workspace_id: str,
    dataset_id: str,
    timeout_seconds: int = 900,
    poll_seconds: int = 15,
) -> RefreshResult:
    """Trigger a refresh (Direct Lake reframe) and wait for it to finish."""
    _status, previous = client.latest_refresh(workspace_id, dataset_id)
    previous_marker = (previous or {}).get("requestId") or (previous or {}).get("startTime")

    status, body = client.start_refresh(workspace_id, dataset_id)
    if status not in (200, 202):
        return RefreshResult("NotStarted", f"HTTP {status}: {_short(body)}")

    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        time.sleep(poll_seconds)
        poll_status, latest = client.latest_refresh(workspace_id, dataset_id)
        if poll_status != 200 or not latest:
            continue
        marker = latest.get("requestId") or latest.get("startTime")
        if marker == previous_marker:
            continue  # our refresh is not listed yet
        state = latest.get("status")
        if state == "Completed":
            return RefreshResult(state)
        if state in ("Failed", "Disabled", "Cancelled"):
            return RefreshResult(state, _short(latest.get("serviceExceptionJson") or ""))
    return RefreshResult("Timeout", f"refresh did not finish within {timeout_seconds}s")
