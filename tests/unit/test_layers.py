# SPDX-License-Identifier: MIT

import base64
import json
import os
import tempfile
import unittest
from unittest.mock import Mock

from bigip_control.transport import Exchange, Response

from ansible_collections.bitwisecook.bigip_control.plugins.module_utils import host
from ansible_collections.bitwisecook.bigip_control.plugins.modules import license_status, onboarding, workload
from ansible_collections.bitwisecook.bigip_control.tests.unit.test_host import params, pool_fixture
from ansible_collections.bitwisecook.bigip_control.tests.fixture_driver import (
    DO, EXTENSION_PACKAGE, EXTENSION_PREDECESSOR, FOLDER, BaselineExchange, ClassicIAppExchange, ExtensionExchange,
)

WORKLOAD = """
version: 1
application: checkout
owner: payments
dimensions:
  cohort: {values: [blue, green]}
components:
  backend:
    kind: ltm/pool
    role: edge
    for_each: [cohort]
    name: /P/backend-{cohort}
    spec:
      load-balancing-mode: ratio-member
  shared:
    kind: ltm/pool
    name: /P/checkout
    management: borrowed
"""

DECLARATION = {
    "class": "Device",
    "schemaVersion": "1.9.0",
    "async": True,
    "Common": {
        "class": "Tenant",
        "license": {"class": "License", "regKey": "fixture-private-license"},
    },
}


class MaskTest(unittest.TestCase):
    """Ansible masks each value of a `no_log` document in the whole result."""

    def test_names_and_short_numbers_stay_readable_and_secrets_do_not(self) -> None:
        document = {"Common": {
            "class": "Tenant", "internal": {"class": "VLAN", "tag": 10, "mtu": 1500},
            "self": {"class": "SelfIp", "address": "192.0.2.1/24", "vlan": "internal"},
            "modules": {"class": "Provision", "ltm": "nominal"},
            "admin": {"class": "User", "password": 12345, "note": "fixture-note", "code": 4711},
            "quiet": {"class": "SnmpCommunity", "access": "ro"},
            "other": {"class": "SnmpCommunity", "name": "private/one"},
        }}
        module = Mock()
        module.params = {"provider": {"password": "1500"}, "declaration": document}
        module.no_log_values = {"Tenant", "VLAN", "10", "1500", "SelfIp", "192.0.2.1/24", "internal", "Provision",
                                "nominal", "User", "12345", "fixture-note", "4711", "ro", "private/one"}
        host.unmask_names(module)
        self.assertEqual(module.no_log_values, {
            "1500", "192.0.2.1/24", "12345", "fixture-note", "4711", "ro", "quiet", "other", "private/one"})

    def test_no_result_names_an_snmp_community_of_the_device(self) -> None:
        # DO uses the community string as the name of the object.
        declaration = {**DECLARATION, "Common": {"class": "Tenant", "fixture-new": {"class": "SnmpCommunity"}}}
        with tempfile.TemporaryDirectory() as journal:
            shown = onboarding.run({"provider": params(journal)["provider"], "engine": "do", "declaration": declaration,
                                    "document_version": "v1"}, True, BaselineExchange())
        text = json.dumps(shown, default=str)
        self.assertIn("(names are hidden; the device has 1, and the document names 1)", " ".join(shown["warnings"]))
        for value in ("fixture, community", "community, ", "fixture-new"):
            self.assertNotIn(value, text)

    def test_the_library_keeps_the_values_of_a_declaration_out_of_the_result(self) -> None:
        values = [f"fixture-value-{number}" for number in range(4)]
        declaration = {**DECLARATION, "Common": {
            "class": "Tenant", "license": {"class": "License", "regKey": values[0]},
            "admin": {"class": "User", "userType": "regular", "password": values[1], "shell": values[2]},
            "dns": {"class": "DNS", "nameServers": [values[3]], "code": 47114711},
        }}
        with tempfile.TemporaryDirectory() as journal:
            shown = onboarding.run({"provider": params(journal)["provider"], "engine": "do", "declaration": declaration, "document_version": "v1"}, True, BaselineExchange())
        text = json.dumps(shown, default=str)
        for value in (*values, "47114711"):
            self.assertNotIn(value, text)


class DeclaredExchange(Exchange):
    collection = "/mgmt/shared/declarative/app-service"
    item = collection + "/~P~shop"

    def __init__(self):
        self.document = None
        self.writes = []

    def send(self, request):
        def reply(status, body):
            return Response(status, (("Content-Type", "application/json"),), json.dumps(body).encode())

        endpoint = (request.method, request.target)
        if endpoint == ("GET", "/mgmt/tm/cm/device"):
            return reply(200, {"items": [{"selfDevice": True, "machineId": "fixture"}]})
        if endpoint == ("GET", FOLDER):
            return reply(200, {"fullPath": "/P"})
        if endpoint == ("GET", self.collection):
            return reply(200, [] if self.document is None else [{"name": "shop", "partition": "P"}])
        if endpoint == ("DELETE", self.item):
            self.document = None
            self.writes.append("DELETE")
            return Response(204, (), b"")
        if endpoint == ("GET", self.item):
            if self.document is None:
                return reply(404, {"code": 404})
            return reply(200, self.document)
        if endpoint == ("GET", "/mgmt/tm/sys/version"):
            entries = {"Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"}}
            return reply(200, {"entries": {"version": {"nestedStats": {"entries": entries}}}})
        if endpoint in (("POST", self.collection), ("PUT", self.item)):
            self.document = json.loads(request.content)
            self.document["name"] = "/P/shop"
            self.document["resources"][0]["properties"]["fullPath"] = "/P/shop/web"
            self.writes.append(request.method)
            return reply(200, {})
        raise AssertionError(f"Unexpected Declarative API request {endpoint}")


class LayersTest(unittest.TestCase):
    def test_management_onboarding_previews_dns_clear_and_ordered_ntp(self):
        class NetworkExchange(BaselineExchange):
            def send(self, request):
                if (request.method, request.target) != ("POST", "/mgmt/tm/util/bash"):
                    return super().send(request)
                arguments = json.loads(request.content)["utilCmdArgs"]
                if "show sys version" in arguments:
                    output = "Sys::Version\nMain Package\n  Version  21.1.0.4\n  Build    0.0.3\n"
                elif "list /sys dns all-properties" in arguments:
                    output = "sys dns {\n name-servers none\n search { old.example }\n}\n"
                elif "list /sys ntp all-properties" in arguments:
                    output = "sys ntp {\n servers none\n timezone America/Los_Angeles\n}\n"
                else:
                    return super().send(request)
                return self.reply({"kind": "tm:util:bash:runstate", "commandResult": output + "\n__bigip_shell_status=0\n"})

        with tempfile.TemporaryDirectory() as journal:
            exchange = NetworkExchange()
            for service, field, value in (("dns", "search", []), ("ntp", "servers", ["192.0.2.2", "192.0.2.1"])):
                inputs = params(journal, engine=service, accept_irreversible=True, **{field: value})
                result = onboarding.run(inputs, True, exchange)
                self.assertTrue(result["changed"])
                self.assertEqual(result["preview"]["units"][0]["footprint"], [f"device.management.{service}.{field}"])
                self.assertEqual(result["preview"]["differences"][0]["edit"]["value"], " ".join(value))
                with self.assertRaises(host.Failure) as denied:
                    onboarding.run(inputs, False, exchange)
                self.assertEqual(denied.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(exchange.writes, [])

    def test_software_onboarding_previews_inactive_volume_and_checks_qualification(self):
        image = "BIGIP-21.1.0.4.0.0.3.iso"

        class SoftwareExchange(BaselineExchange):
            def send(self, request):
                if (request.method, request.target) != ("POST", "/mgmt/tm/util/bash"):
                    return super().send(request)
                arguments = json.loads(request.content)["utilCmdArgs"]
                if "show sys version" in arguments:
                    output = "Sys::Version\nMain Package\n  Version  21.1.0.4\n  Build    0.0.3\n"
                elif "list /sys software image" in arguments:
                    output = f"sys software image {image} {{\n build 0.0.3\n product BIG-IP\n verified yes\n version 21.1.0.4\n}}\n"
                elif "show /sys software status field-fmt" in arguments:
                    output = (
                        "sys software status HD1.1 {\n active yes\n build 0.0.3\n product BIG-IP\n status complete\n version 21.1.0.4\n volume HD1.1\n}\n"
                        "sys software status HD1.2 {\n active no\n build none\n product none\n status complete\n version none\n volume HD1.2\n}\n"
                    )
                else:
                    return super().send(request)
                return self.reply({"kind": "tm:util:bash:runstate", "commandResult": output + "\n__bigip_shell_status=0\n"})

        with tempfile.TemporaryDirectory() as journal:
            exchange = SoftwareExchange()
            inputs = params(journal, engine="software", image=image, image_sha256="0123456789abcdef" * 4,
                            volume="HD1.2", accept_irreversible=True)
            result = onboarding.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            self.assertEqual(result["preview"]["units"][0]["footprint"], ["device.software.volume.HD1.2"])
            with self.assertRaises(host.Failure) as denied:
                onboarding.run(inputs, False, exchange)
            self.assertEqual(denied.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(exchange.writes, [])

    def test_license_status_uses_the_protected_baseline_read(self):
        with tempfile.TemporaryDirectory() as journal:
            exchange = BaselineExchange()
            result = license_status.read(params(journal), exchange)
            self.assertEqual(exchange.reads, ["/mgmt/tm/sys/license"])
            self.assertEqual(exchange.writes, [])
            self.assertEqual(result, {"changed": False, "license": {
                "licensed_version": "21.1.0", "platform_id": "Z100k",
                "license_end_date": None, "service_check_date": None,
            }})

    def test_first_contact_recovers_with_the_replacement_credential_and_never_resends(self):
        class BootstrapExchange(Exchange):
            verifies_tls = True
            changed = False
            patches = 0

            def send(self, request):
                account = "admin:" + ("fixture-replacement" if self.changed else "fixture-expired")
                auth = "Basic " + base64.b64encode(account.encode()).decode()
                self.assert_authorization(request, auth)
                if (request.method, request.target) == ("GET", "/mgmt/tm/sys/version"):
                    if self.changed:
                        version = {"Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"}}
                        status, payload = 200, {"entries": {"local": {"nestedStats": {"entries": version}}}}
                    else:
                        status, payload = 401, {"code": 401, "message":
                            "Authentication failed: Password expired. Update password via /mgmt/shared/authz/users."}
                    return Response(status, (), json.dumps(payload).encode())
                if (request.method, request.target) == ("PATCH", "/mgmt/shared/authz/users/admin"):
                    self.patches += 1
                    self.changed = True
                    raise OSError("fixture lost the management reply")
                raise AssertionError(f"Unexpected first-contact request {request.method} {request.target}")

            @staticmethod
            def assert_authorization(request, expected):
                if dict(request.headers).get("Authorization") != expected:
                    raise AssertionError("Unexpected first-contact credential")

        exchange = BootstrapExchange()
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="first_contact", password_version="v1",
                            bootstrap_password="fixture-expired", replacement_password="fixture-replacement",
                            accept_irreversible=True)
            preview = onboarding.run(inputs, True, exchange)
            self.assertTrue(preview["changed"])
            self.assertEqual(preview["preview"]["units"][0]["footprint"], ["device.management-account.admin.password"])
            self.assertNotIn("fixture-expired", json.dumps(preview))
            self.assertNotIn("fixture-replacement", json.dumps(preview))
            self.assertEqual(exchange.patches, 0)
            with self.assertRaises(host.Failure) as lost:
                onboarding.run(inputs, False, exchange)
            self.assertEqual(exchange.patches, 1)
            recovered = onboarding.run(inputs, False, exchange)
            self.assertFalse(recovered["changed"])
            self.assertEqual(recovered["earlier"]["run"], lost.exception.result["run"])
            self.assertFalse(recovered["earlier"]["committed"])
            self.assertEqual(exchange.patches, 1)

    def test_declarative_api_workload_previews_deploys_and_converges(self):
        exchange = DeclaredExchange()
        document = {"partition": "P", "name": "shop", "resources": [
            {"kind": "tm:ltm:pool", "properties": {"name": "web", "description": "initial"}},
        ]}
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="declared", owner="payments", document=json.dumps(document))
            result = workload.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            self.assertEqual(result["preview"]["units"][0]["footprint"], ["/P/shop"])
            self.assertEqual(exchange.writes, [])
            self.assertTrue(workload.run(inputs, False, exchange)["changed"])
            document["resources"][0]["properties"]["description"] = "updated"
            inputs["document"] = json.dumps(document)
            self.assertTrue(workload.run(inputs, False, exchange)["changed"])
            self.assertFalse(workload.run(inputs, True, exchange)["changed"])
            self.assertEqual(exchange.writes, ["POST", "PUT"])
            retirement = params(journal, engine="declared", owner="payments", retire_application="/P/shop",
                                accept_irreversible=True)
            preview = workload.run(retirement, True, exchange)
            self.assertTrue(preview["changed"])
            self.assertEqual(preview["preview"]["units"][0]["footprint"], ["/P/shop"])
            self.assertEqual(exchange.writes, ["POST", "PUT"])
            self.assertTrue(workload.run(retirement, False, exchange)["changed"])
            self.assertFalse(workload.run(retirement, True, exchange)["changed"])
            self.assertEqual(exchange.writes, ["POST", "PUT", "DELETE"])

    def test_iapps_lx_lifecycle_uses_observed_state_and_the_same_capability_gate(self):
        block_id = "9ec8ded9-3d05-4822-92df-ae6b104a1854"
        path = "/mgmt/shared/iapp/blocks/" + block_id

        class LXExchange(Exchange):
            verifies_tls = True

            def send(self, request):
                endpoint = (request.method, request.target)
                if endpoint == ("GET", path):
                    result = {
                        "id": block_id, "name": "shop", "state": "UNBOUND", "generation": 9,
                        "inputProperties": [{"id": "password", "value": "fixture-protected-input"}],
                    }
                elif endpoint == ("GET", "/mgmt/shared/iapp/blocks"):
                    result = {"totalItems": 0, "items": []}
                elif endpoint == ("GET", "/mgmt/tm/sys/version"):
                    result = {"entries": {"version": {"nestedStats": {"entries": {
                        "Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.3"},
                    }}}}}
                else:
                    raise AssertionError(f"Unexpected iApps LX request {endpoint}")
                return Response(200, (), json.dumps(result).encode())

        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="iapps_lx", owner="payments", accept_irreversible=True,
                            iapps_lx={"block_id": block_id, "action": "activate"})
            exchange = LXExchange()
            for action in ("activate", "delete", "deactivate"):
                inputs["iapps_lx"]["action"] = action
                result = workload.run(inputs, True, exchange)
                self.assertEqual(result["changed"], action != "deactivate")
                if result["changed"]:
                    self.assertEqual(result["preview"]["units"][0]["footprint"], [path])
                    self.assertNotIn("fixture-protected-input", json.dumps(result))
            inputs["iapps_lx"]["action"] = "activate"
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")

            inputs["iapps_lx"] = {"action": "create", "creation": {
                "name": "new-workload", "template_id": "91f50c46-cbc2-45cc-a086-e9ef9383eb3e",
                "generation": 9, "inputs_version": "r1", "inputs": {"password": "fixture-protected-input"},
            }}
            result = workload.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            self.assertEqual(result["preview"]["units"][0]["footprint"], ["/mgmt/shared/iapp/blocks"])
            self.assertNotIn("fixture-protected-input", json.dumps(result))
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")

            inputs["iapps_lx"] = {"action": "update_inputs", "block_id": block_id, "input_update": {
                "inputs_version": "r2", "inputs": {"password": "replacement-input"},
            }}
            result = workload.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            self.assertEqual(result["preview"]["units"][0]["footprint"], [path])
            self.assertNotIn("replacement-input", json.dumps(result))
            self.assertNotIn("fixture-protected-input", json.dumps(result))
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")

    @unittest.skipUnless(os.getenv("BIGIP_LX_FIXTURE_CAPABILITY"), "requires synthetic LX fixture capability")
    def test_iapps_lx_activation_recovers_only_the_acknowledged_patch(self):
        block_id = "9ec8ded9-3d05-4822-92df-ae6b104a1854"
        path = "/mgmt/shared/iapp/blocks/" + block_id

        class ActivationExchange(Exchange):
            verifies_tls = True

            def __init__(self, acknowledge):
                self.acknowledge = acknowledge
                self.state = "UNBOUND"
                self.patches = []

            def send(self, request):
                endpoint = (request.method, request.target)
                if endpoint == ("GET", path):
                    result = {"id": block_id, "name": "shop", "state": self.state,
                              "generation": 9 if self.state == "UNBOUND" else 10}
                elif endpoint == ("GET", "/mgmt/tm/sys/version"):
                    entries = {"Version": {"description": "21.1.0.4"}, "Build": {"description": "0.0.987"}}
                    result = {"entries": {"version": {"nestedStats": {"entries": entries}}}}
                elif endpoint == ("PATCH", path):
                    self.patches.append(json.loads(request.content))
                    self.state = "BINDING"
                    if not self.acknowledge:
                        raise OSError("fixture lost the activation reply")
                    result = {"id": block_id}
                else:
                    raise AssertionError(f"Unexpected iApps LX activation request {endpoint}")
                return Response(200, (), json.dumps(result).encode())

        for acknowledge in (True, False):
            with self.subTest(acknowledge=acknowledge), tempfile.TemporaryDirectory() as journal:
                exchange = ActivationExchange(acknowledge)
                inputs = params(journal, engine="iapps_lx", owner="payments", accept_irreversible=True,
                                iapps_lx={"block_id": block_id, "action": "activate"})
                inputs["provider"]["timeout"] = 2
                self.assertTrue(workload.run(inputs, True, exchange)["changed"])
                self.assertEqual(exchange.patches, [])

                with self.assertRaises(host.Failure) as pending:
                    workload.run(inputs, False, exchange)
                run = pending.exception.result["run"]
                self.assertIn(run, str(pending.exception))
                exchange.state = "BOUND"

                with self.assertRaises(host.Failure) as checked:
                    workload.run(inputs, True, exchange)
                self.assertEqual(checked.exception.result["run"], run)
                self.assertFalse(checked.exception.result["changed"])
                if acknowledge:
                    recovered = workload.run(inputs, False, exchange)
                    self.assertFalse(recovered["changed"])
                    self.assertEqual(recovered["earlier"]["run"], run)
                    self.assertTrue(recovered["earlier"]["committed"])
                else:
                    with self.assertRaises(host.Failure) as still_pending:
                        workload.run(inputs, False, exchange)
                    self.assertEqual(still_pending.exception.result["run"], run)
                self.assertEqual(exchange.patches, [{"state": "BINDING"}])

    def test_classic_iapp_keeps_inputs_out_of_its_preview_and_stops_at_capability_gate(self):
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="iapp", owner="payments", accept_irreversible=True,
                            iapp={"name": "/P/shop", "template": "/P/web", "generation": 5,
                                  "parameters_version": "r1",
                                  "parameters": {"variables": [{"name": "secret", "value": "private-iapp-fixture"}]}})
            preview = workload.run(inputs, True, ClassicIAppExchange(exists=False))
            self.assertTrue(preview["changed"])
            self.assertEqual(preview["preview"]["units"][0]["footprint"], ["/P/shop.app", "/P/shop.app/shop"])
            self.assertNotIn("private-iapp-fixture", json.dumps(preview))
            # The library cannot check how the template stores the inputs.
            [unchecked] = [text for text in preview["warnings"] if text.startswith("Check this change.")]
            self.assertIn("a double quote or a backslash", unchecked)
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, ClassicIAppExchange(exists=False))
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")

            inputs["iapp"]["action"] = "reconfigure"
            exchange = ClassicIAppExchange()
            updated = workload.run(inputs, True, exchange)
            self.assertTrue(updated["changed"])
            self.assertNotIn("private-iapp-fixture", json.dumps(updated))
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(exchange.writes, [])

            inputs["iapp"] = {"name": "/P/shop", "action": "retire"}
            exchange = ClassicIAppExchange(exists=False)
            self.assertFalse(workload.run(inputs, True, exchange)["changed"])
            exchange.exists = True
            preview = workload.run(inputs, True, exchange)
            self.assertTrue(preview["changed"])
            self.assertEqual(preview["preview"]["units"][0]["footprint"], ["/P/shop.app", "/P/shop.app/shop"])
            self.assertNotIn("private-iapp-fixture", json.dumps(preview))
            with self.assertRaises(host.Failure) as refused:
                workload.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(exchange.writes, [])

    def test_native_workload_check_apply_and_recovery_do_not_edit_the_borrowed_pool(self):
        device = pool_fixture()
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, document=WORKLOAD, placement={"edge": "device"}, _bigip_task="checkout")
            preview = workload.run(inputs, True, device)
            self.assertTrue(preview["changed"])
            footprints = {key for unit in preview["preview"]["units"] for key in unit["footprint"]}
            self.assertEqual(footprints, {"/P/backend-blue", "/P/backend-green"})
            self.assertEqual(device.commits, 0)
            device.fault("PATCH", "/mgmt/tm/transaction/", True)
            with self.assertRaises(host.Failure) as doubt:
                workload.run(inputs, False, device)
            run_id = doubt.exception.result["run"]
            self.assertEqual(device.commits, 1)
            with self.assertRaises(host.Failure) as check:
                workload.run(inputs, True, device)
            self.assertEqual(check.exception.result["run"], run_id)
            resumed = workload.run(inputs, False, device)
            self.assertEqual(resumed["earlier"]["run"], run_id)
            self.assertFalse(resumed["changed"])
            self.assertEqual(device.commits, 1)

    def test_declarative_onboarding_previews_only_scope_and_missing_lab_capability_refuses_submit(self):
        exchange = BaselineExchange()
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="do", declaration=DECLARATION, document_version="v1",
                            accept_irreversible=True)
            result = onboarding.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            [unit] = result["preview"]["units"]
            self.assertEqual(unit["footprint"], ["device.DO.License"])
            self.assertNotIn("fixture-private-license", json.dumps(result))
            self.assertIn("remove VLAN /Common/later", " ".join(result["warnings"]))
            # Nobody has accepted the effects that the preview shows.
            self.assertEqual(len(result["warnings"]), len(result["preview"]["irreversible"]))
            for accepted in (None, "0123456789abcdef"):
                with self.assertRaises(host.Failure) as unseen:
                    onboarding.run({**inputs, "accepted_effects": accepted}, False, exchange)
                self.assertEqual(unseen.exception.result["code"], "bigip.host.effects")
                self.assertFalse(unseen.exception.result["changed"])
                self.assertIn(result["irreversible_digest"], str(unseen.exception))
                self.assertIn(result["preview"]["irreversible"][0]["reason"], str(unseen.exception))
            inputs["accepted_effects"] = result["irreversible_digest"]
            with self.assertRaises(host.Failure) as refused:
                onboarding.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")
            # A `Provision` class turns off each module that it leaves out.
            modules = {**DECLARATION, "Common": {"class": "Tenant", "modules": {"class": "Provision", "ltm": "minimum"}}}
            shown = onboarding.run({**inputs, "declaration": modules, "document_version": "v2"}, True, exchange)
            self.assertIn("change module gtm from nominal to none", " ".join(shown["warnings"]))
            self.assertNotEqual(shown["irreversible_digest"], inputs["accepted_effects"])
        self.assertIn(DO + "/inspect", exchange.reads)
        self.assertEqual(exchange.writes, [])

    def test_extension_onboarding_uses_inventory_and_refuses_unqualified_changes(self):
        exchange = ExtensionExchange()
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="extension", package_name=EXTENSION_PACKAGE,
                            accept_irreversible=True)
            for installed in (False, True):
                exchange.installed = installed
                for action in ("install", "uninstall"):
                    with self.subTest(installed=installed, action=action):
                        inputs["package_action"] = action
                        result = onboarding.run(inputs, True, exchange)
                        changed = (action == "install") != installed
                        self.assertEqual(result["changed"], changed)
                        if changed:
                            self.assertEqual(
                                result["preview"]["units"][0]["footprint"], ["device.extension-packages"],
                            )
                            with self.assertRaises(host.Failure) as refused:
                                onboarding.run(inputs, False, exchange)
                            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")
            self.assertEqual(exchange.writes, [])

    def test_extension_upgrade_reviews_exact_predecessor_and_replacement(self):
        exchange = ExtensionExchange(predecessor=True)
        with tempfile.TemporaryDirectory() as journal:
            inputs = params(journal, engine="extension", package_name=EXTENSION_PACKAGE,
                            package_from=EXTENSION_PREDECESSOR, package_action="upgrade",
                            accept_irreversible=True)
            result = onboarding.run(inputs, True, exchange)
            self.assertTrue(result["changed"])
            self.assertEqual(result["preview"]["units"][0]["footprint"], ["device.extension-packages"])
            self.assertIn(EXTENSION_PREDECESSOR, json.dumps(result["preview"]))
            self.assertIn(EXTENSION_PACKAGE, json.dumps(result["preview"]))
            with self.assertRaises(host.Failure) as refused:
                onboarding.run(inputs, False, exchange)
            self.assertEqual(refused.exception.result["code"], "bigip.qualify.capability")
            exchange.blocks = [{"id": exchange.query, "name": "fixture-workload", "state": "BOUND"}]
            with self.assertRaises(host.Failure) as dependent:
                onboarding.run(inputs, True, exchange)
            self.assertEqual(dependent.exception.result["code"], "bigip.ownership.other")
            exchange.installed, exchange.predecessor = True, False
            self.assertFalse(onboarding.run(inputs, True, exchange)["changed"])
            exchange.predecessor = True
            with self.assertRaises(host.Failure) as ambiguous:
                onboarding.run(inputs, True, exchange)
            self.assertEqual(ambiguous.exception.result["code"], "bigip.preview.changed")
            self.assertEqual(exchange.writes, [])

    def test_native_onboarding_uses_device_provisioning_and_no_workload_write(self):
        exchange = BaselineExchange()
        with tempfile.TemporaryDirectory() as journal:
            result = onboarding.run(params(journal, engine="native", module="ltm", level="nominal"), True, exchange)
        self.assertTrue(result["changed"])
        [unit] = result["preview"]["units"]
        self.assertEqual(unit["key"]["kind"], "sys/provision")
        self.assertTrue(result["preview"]["irreversible"])
        self.assertIn("provisioning", exchange.reads)
        self.assertEqual(exchange.writes, [])

    def test_same_do_version_uses_the_journal_even_after_the_task_index_is_cleared(self):
        from unittest.mock import patch

        adaptor, device = Mock(), Mock()
        run = adaptor.run_for_request.return_value
        run.id = "recorded-run"
        run.status.return_value.state = "committed"
        outcome = run.outcome.return_value
        outcome.run.id = run.id
        outcome.committed = True
        outcome.audit = None
        with tempfile.TemporaryDirectory() as journal, patch.object(host, "open_device", return_value=(adaptor, device)):
            inputs = params(journal, engine="do", declaration=DECLARATION, document_version="v1")
            applied = onboarding.run(inputs, False)
            checked = onboarding.run(inputs, True)
        self.assertFalse(applied["changed"])
        self.assertEqual(checked["earlier"], {"run": "recorded-run", "committed": True})
        self.assertEqual(applied["earlier"], checked["earlier"])
        run.outcome.assert_called_once()
        device.onboarding.assert_not_called()
