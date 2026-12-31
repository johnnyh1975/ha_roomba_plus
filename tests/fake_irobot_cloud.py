"""A fake iRobot cloud: `install(aioclient_mock)` answers every request of Home
Assistant's shared session, so login, signing, parsing and the coordinator run for
real. An unknown request gets a 404 and is kept in `unanswered`. Classic robots only.
Where the answers come from: docs/development/tests.md#the-fake-cloud"""
from __future__ import annotations

import copy
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

import aiohttp
from yarl import URL

from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

FIXTURES = Path(__file__).parent / "fixtures"

USERNAME = "user@example.com"
PASSWORD = "password"

#: SYNTHETIC hosts: discovery's answer decides where everything else
#: goes, so any host works as long as the routes below use the same.
HTTP_BASE = "https://http.irobot.example"
HTTP_BASE_AUTH = "https://auth.irobot.example"
GIGYA_DOMAIN = "us1.gigya.example"

_DISCOVERY = "https://disc-prod.iot.irobotapi.com/v1/discover/endpoints"


def load_fixture(name: str) -> Any:
    """A capture from tests/fixtures, fresh on every call."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def classic_login_robot(*, sku: str, name: str) -> dict[str, Any]:
    """One robot of the iRobot login answer (`/v2/login` → `robots`).

    The keys and the capability values are those of roombapy-prime's
    `tests/fixtures/login_response_smart_tier.json`, a cleaned capture
    of an i7 (i755640); sku and name are the caller's."""
    return {
        "password": ":1:1234567890:FAKEPASSWORDPLACEHOLDER",
        "sku": sku,
        "softwareVer": "lewis+22.52.10+fixture",
        "name": name,
        "cap": {
            "binFullDetect": 2, "oMode": 2, "dockComm": 1, "wDevLoc": 2,
            "bleDevLoc": 1, "edge": 0, "maps": 3, "pmaps": 9, "mc": 2,
            "tLine": 2, "area": 1, "eco": 1, "multiPass": 2, "team": 1,
            "pp": 0, "lang": 2, "hm": 0, "5ghz": 1, "prov": 3, "sched": 2,
            "svcConf": 1, "ota": 2, "log": 2, "langOta": 0, "tileScan": 1,
            "ns": 1, "pose": 2, "addOnHw": 3,
        },
        "digiCap": {"appVer": 0},
        "svcDeplId": "v007",
        "user_cert": False,
    }


class FakeIRobotCloud:
    """iRobot's cloud for one account, as roombapy-prime talks to it."""

    def __init__(self, *, username: str = USERNAME, password: str = PASSWORD) -> None:
        self.username = username
        self.password = password
        #: The login answer's `robots`, by BLID.
        self.robots: dict[str, dict[str, Any]] = {}
        #: GET /v1/{blid}/pmaps: the list, as the cloud sends it.
        self.pmaps: dict[str, list[dict[str, Any]]] = {}
        #: GET /v1/{blid}/pmaps/{id}/versions/{v}/umf, by (blid, id, v).
        self.umf: dict[tuple[str, str, str], dict[str, Any]] = {}
        #: GET /v1/{blid}/missionhistory: newest first, as captured.
        self.missions: dict[str, list[dict[str, Any]]] = {}
        #: GET /v1/robots/{blid}/parts.
        self.parts: dict[str, dict[str, Any]] = {}
        #: GET /v1/user/favorites and /v1/user/automations.
        self.favorites: list[dict[str, Any]] = []
        self.automations: dict[str, Any] = {}
        #: Every request answered, as (method, path), in order.
        self.requests: list[tuple[str, str]] = []
        #: The same with the query, for a test that needs it.
        self.urls: list[str] = []
        #: Requests no route knows, as "METHOD url": a test asserts
        #: this stays empty.
        self.unanswered: list[str] = []
        #: Logins the password was wrong for.
        self.rejected_logins = 0
        #: The account is locked after too many attempts.
        self.locked = False
        #: Logins refused so.
        self.locked_logins = 0
        #: The network to iRobot is down: every request fails to connect.
        self.unreachable = False
        #: Requests that failed so.
        self.failed_connections = 0

    # -- the account -------------------------------------------------

    def add_classic_robot(
        self,
        blid: str,
        *,
        sku: str = "i755640",
        name: str = "Roomba",
        pmaps: list[dict[str, Any]] | None = None,
        missions: list[dict[str, Any]] | None = None,
        parts: dict[str, Any] | None = None,
    ) -> None:
        """A Classic robot on this account, with what the cloud keeps
        for it. Without `pmaps` it has no Smart Map (a 600 or 900)."""
        self.robots[blid] = classic_login_robot(sku=sku, name=name)
        self.pmaps[blid] = copy.deepcopy(pmaps) if pmaps is not None else []
        self.missions[blid] = copy.deepcopy(missions) if missions is not None else []
        self.parts[blid] = copy.deepcopy(parts) if parts is not None else {
            "robot_id": blid, "num_parts": 0, "parts": [],
        }

    def report_mission(self, blid: str, record: dict[str, Any]) -> None:
        """The cloud has filed a mission: it heads the history from the
        next request on, as the newest record does in the captures."""
        self.missions[blid].insert(0, copy.deepcopy(record))

    def calls(self, path_pattern: str) -> int:
        """How many answered requests' paths match `path_pattern`."""
        return sum(1 for _, path in self.requests if re.search(path_pattern, path))

    # -- plumbing ----------------------------------------------------

    def install(self, aioclient_mock: AiohttpClientMocker) -> None:
        """Answer every request on Home Assistant's shared session."""
        for method in ("get", "post", "put", "delete"):
            aioclient_mock.request(method, re.compile(r"^https://"), side_effect=self._handle)

    async def _handle(self, method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        method = method.upper()
        if self.unreachable:
            self.failed_connections += 1
            raise aiohttp.ClientConnectionError("network unreachable")
        answer = self._route(method, url, data)
        if answer is None:
            self.unanswered.append(f"{method} {url}")
            return AiohttpClientMockResponse(method, url, status=404, json={"message": "Not Found"})
        status, body = answer
        self.requests.append((method, url.path))
        self.urls.append(f"{method} {url}")
        return AiohttpClientMockResponse(method, url, status=status, json=body)

    def _route(self, method: str, url: URL, data: Any) -> tuple[int, Any] | None:
        base = f"{url.scheme}://{url.host}"
        path = url.path
        if method == "GET" and str(url.with_query(None)) == _DISCOVERY:
            return 200, self._discovery()
        if method == "POST" and url.host == f"accounts.{GIGYA_DOMAIN}" and path == "/accounts.login":
            return 200, self._gigya_login(data)
        if method == "POST" and base == HTTP_BASE and path == "/v2/login":
            return 200, self._irobot_login()
        if base != HTTP_BASE_AUTH or method != "GET":
            return None
        parts = path.strip("/").split("/")
        if parts == ["v1", "user", "favorites"]:
            return 200, copy.deepcopy(self.favorites)
        if parts == ["v1", "user", "automations"]:
            return 200, copy.deepcopy(self.automations)
        if len(parts) == 4 and parts[:2] == ["v1", "robots"] and parts[3] == "parts":
            blid = urllib.parse.unquote(parts[2])
            return (200, copy.deepcopy(self.parts[blid])) if blid in self.parts else None
        if len(parts) >= 3 and parts[0] == "v1":
            blid = urllib.parse.unquote(parts[1])
            if blid not in self.robots:
                return None
            if parts[2:] == ["pmaps"]:
                return 200, copy.deepcopy(self.pmaps[blid])
            if parts[2:] == ["missionhistory"]:
                return 200, copy.deepcopy(self.missions[blid])
            if len(parts) == 7 and parts[2] == "pmaps" and parts[4] == "versions" and parts[6] == "umf":
                key = (blid, urllib.parse.unquote(parts[3]), urllib.parse.unquote(parts[5]))
                return (200, copy.deepcopy(self.umf[key])) if key in self.umf else None
        return None

    # -- the login ---------------------------------------------------

    def _discovery(self) -> dict[str, Any]:
        """SYNTHETIC: the keys roombapy-prime's login reads from
        discovery (deployments by `current_deployment`, `gigya`)."""
        return {
            "current_deployment": "prod",
            "deployments": {
                "prod": {
                    "mqtt": "mqtt.irobot.example",
                    "httpBase": HTTP_BASE,
                    "httpBaseAuth": HTTP_BASE_AUTH,
                },
            },
            "gigya": {"datacenter_domain": GIGYA_DOMAIN, "api_key": "fake-api-key"},
        }

    def _gigya_login(self, data: Any) -> dict[str, Any]:
        """SYNTHETIC shape (the keys `_login_gigya` reads). A wrong
        password answers Gigya's error code for an invalid login, which
        roombapy-prime reports as rejected credentials."""
        if self.locked:
            # SYNTHETIC too: the code and words auth.py knows a lock by.
            self.locked_logins += 1
            return {"errorCode": 403120, "errorMessage": "Account temporarily locked out"}
        form = urllib.parse.parse_qs(data if isinstance(data, str) else "")
        login_id = (form.get("loginID") or [""])[0]
        password = (form.get("password") or [""])[0]
        if login_id != self.username or password != self.password:
            self.rejected_logins += 1
            return {"errorCode": 403042, "errorMessage": "Invalid LoginID"}
        return {
            "errorCode": 0,
            "UID": "fake-uid",
            "UIDSignature": "fake-signature",
            "signatureTimestamp": "1789747781",
        }

    def _irobot_login(self) -> dict[str, Any]:
        """The shape of roombapy-prime's
        `tests/fixtures/login_response_smart_tier.json` (a cleaned
        capture), with this account's robots."""
        return {
            "credentials": {
                "AccessKeyId": "test-access-key-id-not-a-real-aws-key",
                "SecretKey": "FAKEsecretFAKEsecretFAKEsecretFAKEsecretFA",
                "SessionToken": "FAKE_SESSION_TOKEN_PLACEHOLDER",
                "Expiration": "2099-01-01T00:00:00+00:00",
                "CognitoId": "us-east-1:11111111-1111-1111-1111-111111111111",
            },
            "robots": copy.deepcopy(self.robots),
            "connection_tokens": [],
        }


#: The robot of the i3+ captures, under the placeholder id.
I3PLUS_BLID = "0123456789ABCDEF"
#: The active map and its version in irobot_pmaps_i3plus.json.
I3PLUS_MAP = "D8MepS5KRD6DTWlG-g5IEw"
I3PLUS_MAP_VERSION = "251229T165154"


def i3plus_cloud() -> FakeIRobotCloud:
    """An account with the robot of the i3+ captures
    (tests/fixtures/irobot_*_i3plus.json). No capture of its map's UMF exists, so the
    request for it stays unanswered: see I3PLUS_NO_UMF."""
    cloud = FakeIRobotCloud()
    cloud.add_classic_robot(
        I3PLUS_BLID, sku="i355640", name="Robbie",
        pmaps=load_fixture("irobot_pmaps_i3plus.json"),
        missions=load_fixture("irobot_missionhistory_i3plus.json"),
        parts=load_fixture("irobot_parts_i3plus.json"),
    )
    return cloud


#: The UMF request i3plus_cloud() has no answer for.
I3PLUS_NO_UMF = (
    f"GET https://auth.irobot.example/v1/{I3PLUS_BLID}/pmaps/"
    f"{I3PLUS_MAP}/versions/{I3PLUS_MAP_VERSION}/umf?activeDetails=2"
)


def idle_on_the_i3plus_map() -> dict[str, Any]:
    """A real robot's first state, idle on the dock (recording
    classic_i7_plain_dock_recharge_bin_full.json), on the map
    i3plus_cloud() serves: the recording's own map is not in a capture."""
    state: dict[str, Any] = load_fixture(
        "recordings/classic_i7_plain_dock_recharge_bin_full.json")["initial"]
    state["pmaps"] = [{I3PLUS_MAP: I3PLUS_MAP_VERSION}]
    return state
