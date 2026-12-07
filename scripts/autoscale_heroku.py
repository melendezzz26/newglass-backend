"""Heroku formation API adapter. It accepts only the Staging app and Standard sizes."""
from dataclasses import dataclass
import json
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from .autoscale_policy import Formation


@dataclass(frozen=True)
class Observed:
    desired: Formation
    running: Formation
    worker_names: frozenset[str]

    def settled(self):
        return (self.desired == self.running
                and self.worker_names == {f"worker.{lane}" for lane in range(1, self.desired.worker + 1)})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HerokuFormation:
    def __init__(self, app_id, token):
        self.app_id = str(UUID(app_id))
        if not token or any(char.isspace() for char in token):
            raise ValueError("Invalid Heroku token")
        self.headers = {"Accept": "application/vnd.heroku+json; version=3",
                        "Authorization": "Bearer " + token, "Content-Type": "application/json"}
        self.http = build_opener(NoRedirect)

    def _request(self, path="", updates=None):
        request = Request("https://api.heroku.com/apps/" + self.app_id + path, headers=self.headers,
                          method="GET" if updates is None else "PATCH",
                          data=None if updates is None else json.dumps({"updates": updates}).encode())
        try:
            with self.http.open(request, timeout=5) as response:
                return json.loads(response.read(1024 * 1024))
        except HTTPError as error:
            raise RuntimeError(f"Heroku API HTTP {error.code}") from None

    def observe(self):
        app = self._request()
        if (app["id"] != self.app_id or app["name"] != "newglass-api-staging"
                or app.get("space") or app.get("maintenance")):
            raise RuntimeError("Staging app or router state could not be verified")
        sizes = {"web": "standard-1x", "worker": "standard-2x"}
        formation = {row["type"]: row for row in self._request("/formation")}
        if (any(formation[axis]["size"].lower() != size for axis, size in sizes.items())
                or any(row["quantity"] for axis, row in formation.items() if axis not in sizes)):
            raise RuntimeError("Unexpected Heroku formation or size")
        dynos = [row for row in self._request("/dynos") if row["type"] in sizes and row["state"] == "up"]
        if any(row["size"].lower() != sizes[row["type"]] for row in dynos):
            raise RuntimeError("Unexpected running dyno size")
        return Observed(Formation(formation["web"]["quantity"], formation["worker"]["quantity"]),
                        Formation(sum(row["type"] == "web" for row in dynos),
                                  sum(row["type"] == "worker" for row in dynos)),
                        frozenset(row["name"] for row in dynos if row["type"] == "worker"))

    def set_quantity(self, axis, before, target):
        if axis not in {"web", "worker"}:
            raise ValueError("Unknown dyno process type")
        observed = self.observe()
        if observed.desired == target:
            return  # A previously uncertain PATCH already applied.
        other = "worker" if axis == "web" else "web"
        if observed.desired != before or not observed.settled() or getattr(before, other) != getattr(target, other):
            raise RuntimeError("Formation drift before PATCH")
        if abs(getattr(before, axis) - getattr(target, axis)) != 1:
            raise ValueError("Scale step must be one dyno")
        self._request("/formation", [{"type": axis, "quantity": getattr(target, axis)}])
