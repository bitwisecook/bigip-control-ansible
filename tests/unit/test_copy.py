# SPDX-License-Identifier: MIT
"""An Access profile that another program changed through a copy: the virtual server has the
copy, and the tasks still name the original."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from typing import Any
from urllib.parse import unquote

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils import host
from bigip_control import Adaptor, Connection, Providers, RestDriver
from bigip_control.transport import Exchange, Request, Response
from bigip_control.transport.fixture import FixtureDevice

from .test_host import params, pool_fixture

PORTAL = "/P/portal"
SITE = "/P/vs"
PROFILES = "ltm/virtual/profiles"


def switched() -> tuple[FixtureDevice, str]:
    """The device after the switch, and the name of the copy."""
    device = pool_fixture()
    device.add_portal(PORTAL)
    device.serve(SITE, PORTAL)
    adaptor = Adaptor.open({host.AUTHORITY: RestDriver(Connection.fixture(device))}, providers=Providers.in_memory())
    east = adaptor.device(host.AUTHORITY)
    tx = east.transaction()
    tx.set(east.key("apm/policy/policy-item", f"{PORTAL}_ent"), ["caption"], "Begin")
    tx.activation(east.key("apm/profile/access", PORTAL), "copy")
    tx.accept_irreversible()
    tx.commit()
    [copy] = [name for name in device.virtual_profiles(SITE) if name.startswith(f"{PORTAL}_g")]
    return device, copy


@unittest.skipUnless(os.environ.get("BIGIP_FIXTURE_CAPABILITY"), "the switch needs the fixture library")
class CopyTest(unittest.TestCase):
    def test_the_attached_copy_is_not_a_difference(self) -> None:
        device, copy = switched()
        with tempfile.TemporaryDirectory() as journal:
            for _ in range(2):
                result = host.converge(params(journal, name=SITE, state="present"), "ltm/virtual", {},
                                       {PROFILES: [{"name": PORTAL}]}, check=False, driver=device)
                self.assertFalse(result["changed"])
                self.assertIn(copy, result["warnings"][-1])
        self.assertIn(copy, device.virtual_profiles(SITE))

    def test_an_absent_entry_detaches_the_copy(self) -> None:
        device, copy = switched()
        with tempfile.TemporaryDirectory() as journal:
            result = host.converge(params(journal, name=SITE, state="present", accept_irreversible=True),
                                   "ltm/virtual", {}, {}, absent={PROFILES: [PORTAL]}, check=False, driver=device)
        self.assertTrue(result["changed"])
        self.assertNotIn(copy, device.virtual_profiles(SITE))
        self.assertNotIn(PORTAL, device.virtual_profiles(SITE))

    def test_a_delete_of_the_original_names_the_copy(self) -> None:
        device, copy = switched()
        with tempfile.TemporaryDirectory() as journal, self.assertRaises(host.Failure) as caught:
            host.converge(params(journal, name=PORTAL, state="absent", accept_irreversible=True),
                          "apm/profile/access", {}, {}, check=False, driver=device)
        self.assertEqual(caught.exception.result["copies"], [copy])
        self.assertIn(copy, device.virtual_profiles(SITE))


class CopyNameTest(unittest.TestCase):
    def test_only_one_copy_of_a_profile_counts(self) -> None:
        one, two = f"{PORTAL}_g0123456789ab", f"{PORTAL}_gba9876543210"
        for names, want in [(["/Common/http", one], one), ([PORTAL, one], None), ([one, two], None),
                            ([f"{PORTAL}_guest"], None)]:
            self.assertEqual(host.copy_of(PROFILES, PORTAL, {(PROFILES, name) for name in names}), want)


class WafCopy(Exchange):
    """A device whose LTM policy names the copy of a WAF policy. The copy has another
    description and one more URL than the original. The device takes no write."""

    verifies_tls = True
    COPY = "/P/wp_g0123456789ab"

    def __init__(self) -> None:
        def policy(ident: str, path: str, description: str) -> dict[str, Any]:
            return {"id": ident, "name": path[3:], "fullPath": path, "partition": "P", "active": True,
                    "description": description, "enforcementMode": "blocking", "isModified": False}

        def url(ident: str, name: str) -> dict[str, Any]:
            return {"id": ident, "name": name, "protocol": "https", "type": "explicit", "method": "*",
                    "description": ""}

        one, two = "a" * 22, "b" * 22
        self.policies = {"/P/wp": policy(one, "/P/wp", "before"), self.COPY: policy(two, self.COPY, "after")}
        waf = "/mgmt/tm/asm/policies"
        action = {"name": "0", "fullPath": "0", "asm": True, "enable": True, "request": True, "policy": self.COPY}
        rule = {"name": "all", "fullPath": "all", "ordinal": 0, "conditionsReference": {"isSubcollection": True},
                "actionsReference": {"isSubcollection": True, "items": [action]}}
        site = {"name": "site", "partition": "P", "fullPath": "/P/site", "generation": 4, "controls": ["asm"],
                "requires": ["http"], "status": "published", "strategy": "/Common/first-match",
                "rulesReference": {"isSubcollection": True, "items": [rule]}}
        entries = {"Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"}}
        self.replies: dict[str, Any] = {
            "/mgmt/tm/sys/version": {"entries": {"local": {"nestedStats": {"entries": entries}}}},
            waf: {"items": list(self.policies.values())},
            f"{waf}/{one}": self.policies["/P/wp"],
            f"{waf}/{two}": self.policies[self.COPY],
            f"{waf}/{one}/urls": {"items": [url("u1", "/one")]},
            f"{waf}/{two}/urls": {"items": [url("u1", "/one"), url("u2", "/two")]},
            "/mgmt/tm/ltm/policy": {"items": [site]},
            "/mgmt/tm/ltm/policy/~P~site": site,
        }

    def send(self, request: Request) -> Response:
        path, _, query = request.target.partition("?")
        if request.method != "GET":
            raise AssertionError(f"The task sent {request.method} {path}")
        body = self.replies.get(path)
        if path == "/mgmt/tm/asm/policies" and "filter" in query:
            # The library looks for one policy by its full path.
            body = {"items": [policy for name, policy in self.policies.items() if f"'{name}'" in unquote(query)]}
        if body is None and path.startswith("/mgmt/tm/asm/"):
            body = {"items": []}
        status = 404 if body is None else 200
        return Response(status, (("Content-Type", "application/json"),), json.dumps(body or {"code": 404}).encode())


class WafCopyTest(unittest.TestCase):
    def run_task(self, desired: dict[str, Any], state: str = "present", **parts: Any) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as journal:
            return host.converge(params(journal, name="/P/wp", state=state), "asm/policy", desired,
                                 parts.get("parts", {}), absent=parts.get("absent"), check=False, driver=WafCopy())

    def test_the_policy_is_compared_with_its_copy(self) -> None:
        url = {"name": "https:/two", "protocol": "https", "name-value": "/two"}
        for desired, parts in [({"description": "after"}, {}), ({}, {"asm/policy/url": [url]})]:
            self.assertFalse(self.run_task(desired, parts=parts)["changed"])

    def test_an_entry_of_the_original_is_compared_with_the_copy(self) -> None:
        same = {"asm/policy/url": [{"name": "https:/one", "description": ""}]}
        self.assertFalse(self.run_task({}, parts=same)["changed"])
        with self.assertRaises(host.Failure) as failure:
            self.run_task({}, parts={"asm/policy/url": [{"name": "https:/one", "description": "new"}]})
        self.assertEqual(failure.exception.result["code"], "bigip.copy.superseded")

    def test_an_empty_list_changes_no_entry_and_says_so(self) -> None:
        result = self.run_task({}, parts={"asm/policy/url": []})
        self.assertFalse(result["changed"])
        self.assertIn("state: absent", result["warnings"][0])
        absent = self.run_task({}, parts={"asm/policy/url": []}, absent={"asm/policy/url": ["https:/none"]})
        self.assertNotIn("warnings", absent)

    def test_a_url_needs_its_protocol(self) -> None:
        for given in ({"parts": {"asm/policy/url": [{"name": "/two"}]}}, {"absent": {"asm/policy/url": ["/two"]}}):
            with self.assertRaises(host.Failure) as failure:
                self.run_task({}, **given)
            self.assertIn("http:/index.html", failure.exception.result["msg"])

    def test_a_change_that_the_copy_does_not_have_names_the_copy(self) -> None:
        with self.assertRaises(host.Failure) as other:
            self.run_task({"description": "third"})
        self.assertEqual(other.exception.result["code"], "bigip.copy.superseded")
        with self.assertRaises(host.Failure) as entry:
            self.run_task({}, absent={"asm/policy/url": ["https:/two"]})
        self.assertEqual(entry.exception.result["copies"], [WafCopy.COPY])
        with self.assertRaises(host.Failure) as gone:
            self.run_task({}, state="absent")
        self.assertEqual(gone.exception.result["copies"], [WafCopy.COPY])
