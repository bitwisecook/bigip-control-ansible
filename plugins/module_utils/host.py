# SPDX-License-Identifier: MIT
"""The runtime of the modules: the connection, the request ID of a task, check mode, diff mode
and a run that is in doubt.

A module reads, previews, qualifies and commits in one run of the library. It never sends a
change again after an error that says the result is not known: it fails with the ID of the run,
and the next task with the same play, host and name gets the outcome of that run first.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import ssl
import tempfile
import urllib.error
import urllib.request
from typing import Any

from ansible.module_utils.basic import AnsibleModule

try:
    from bigip_control import Adaptor, Connection, Providers, RestDriver
    from bigip_control.errors import BigipError, InDoubtError
    from bigip_control.transport import Exchange, Request, Response

    HAS_LIBRARY = True
except ImportError:  # pragma: no cover - the module reports it
    HAS_LIBRARY = False
    Exchange = object  # type: ignore[assignment,misc]

#: The authority of the device in the adaptor of a task.
AUTHORITY = "device"

#: The file that maps the key of each task to its last run, in a folder of its own in the
#: journal folder: the journal reads each record at its top level as a run.
TASKS = os.path.join("ansible", "tasks.json")

PROVIDER = {
    "type": "dict",
    "required": True,
    "options": {
        "server": {"type": "str", "required": True},
        "server_port": {"type": "int", "default": 443},
        "user": {"type": "str", "required": True},
        "password": {"type": "str", "required": True, "no_log": True},
        "validate_certs": {"type": "bool", "default": True},
        "timeout": {"type": "int", "default": 60},
        "journal": {"type": "path", "required": True},
        "owner": {"type": "str"},
        "driver": {"type": "str"},
        "audit": {"type": "str", "choices": ["on-recovery", "always"], "default": "on-recovery"},
    },
}

#: The options that the action plugin adds: the key of the task.
INTERNAL = {"_bigip_task": {"type": "str"}}


class HttpsDriver(Exchange):
    """The exchange of the collection: iControl REST over HTTPS with the standard library, with
    basic authentication."""

    def __init__(
        self,
        *,
        server: str,
        server_port: int = 443,
        user: str,
        password: str,
        validate_certs: bool = True,
        timeout: int = 60,
        **_: object,
    ) -> None:
        self.origin = f"https://{server}:{server_port}"
        self.authorization = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.context = ssl.create_default_context()
        if not validate_certs:
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE
        self.verifies_tls = validate_certs
        self.timeout = timeout

    def send(self, request: Request) -> Response:
        headers = dict(request.headers)
        headers["Authorization"] = self.authorization
        http = urllib.request.Request(
            self.origin + request.target,
            data=request.content or None,
            headers=headers,
            method=request.method,
        )
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=self.context), _NoRedirect()
        )
        try:
            with opener.open(http, timeout=self.timeout) as answer:
                return Response(answer.status, tuple(answer.headers.items()), answer.read())
        except urllib.error.HTTPError as answer:
            return Response(answer.code, tuple(answer.headers.items()), answer.read())


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def driver_of(provider: dict[str, Any]) -> Exchange:
    """The exchange of the provider: the class that ``driver`` names, or the HTTPS client."""
    name = provider.get("driver")
    if not name:
        return HttpsDriver(**provider)
    module, _, attribute = name.rpartition(".")
    cls = getattr(importlib.import_module(module), attribute)
    return cls(**provider)


def open_device(provider: dict[str, Any], driver: Exchange | None = None) -> tuple[Any, Any]:
    """The adaptor and the device of a provider, with the journal in its folder."""
    os.makedirs(provider["journal"], exist_ok=True)
    adaptor = Adaptor.open(
        {AUTHORITY: RestDriver(Connection.exchange(driver or driver_of(provider)))},
        providers=Providers.journal(provider["journal"]),
    )
    return adaptor, adaptor.device(AUTHORITY)


class Tasks:
    """The last run of each task, in a file in the journal folder. It only finds a run
    faster: the journal record with the request ID is the proof."""

    def __init__(self, journal: str) -> None:
        self.path = os.path.join(journal, TASKS)

    def _read(self) -> dict[str, str]:
        try:
            with open(self.path, encoding="utf-8") as file:
                return json.load(file)
        except FileNotFoundError:
            return {}

    def get(self, task: str) -> str | None:
        return self._read().get(task)

    def put(self, task: str, run: str | None) -> None:
        runs = self._read()
        if run is None:
            runs.pop(task, None)
        else:
            runs[task] = run
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".tasks-")
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(runs, file, sort_keys=True)
        os.replace(temporary, self.path)


def request_id(task: str, digest: str) -> str:
    """The request ID of a change: the play, the host, the task and the digest of the planned
    change. The same task with the same plan finds the same run in a new process; a later
    change of the task gets a new ID, because a request ID is for one preview."""
    return "ansible-" + hashlib.sha256(f"{task}\n{digest}".encode()).hexdigest()[:32]


def plain(state: Any) -> Any:
    """The value of a field state, as a task gives it."""
    kind = state.state
    if kind == "known":
        return state.value
    if kind in ("null", "unset"):
        return None
    return {"state": kind}


def fields_of(observation: Any) -> dict[str, Any]:
    """The fields of an observation and its parts, as plain values."""
    out: dict[str, Any] = {name: plain(state) for name, state in observation.fields.items()}
    parts: dict[str, list[dict[str, Any]]] = {}
    for name, part in observation.parts.items():
        entry = {"name": part.key.name or name}
        entry.update(fields_of(part))
        parts.setdefault(part.key.kind, []).append(entry)
    for kind, entries in parts.items():
        out.setdefault("parts", {})[kind] = entries
    return out


def claim_of(claim: Any) -> dict[str, Any]:
    """The fields of an ownership claim."""
    return {
        "owner": claim.owner,
        "managed": claim.managed,
        "revision": claim.revision,
        "actor": claim.actor,
        "approval": claim.approval,
        "at": claim.at,
    }


class Failure(Exception):
    """A failure of the task, with the fields of its result."""

    def __init__(self, msg: str, **result: Any) -> None:
        super().__init__(msg)
        self.result = {"msg": msg, **result}


def failure(error: BigipError, **extra: Any) -> Failure:
    """The failure of a task for an error of the library. A change whose result is not known
    gives the ID of its run."""
    result: dict[str, Any] = {"code": error.code, "retryable": error.retryable(), **extra}
    if isinstance(error, InDoubtError):
        result["run"] = error.run.id
        return Failure(
            f"{error} The result of the change is not known. The module does not send it again;"
            f" the next run of this task gets the outcome of run {error.run.id} first.",
            **result,
        )
    run = error.run
    if run is not None:
        result["run"] = run.id
    return Failure(str(error), **result)


def settle(adaptor: Any, tasks: Tasks, task: str, timeout: float) -> dict[str, Any] | None:
    """Gets the outcome of the last run of a task that was in doubt, before a new plan."""
    run = tasks.get(task)
    if run is None:
        return None
    try:
        outcome = adaptor.run(run).outcome(timeout=timeout)
    except InDoubtError as error:
        raise failure(error) from error
    tasks.put(task, None)
    earlier: dict[str, Any] = {"run": run, "committed": outcome.committed}
    if outcome.audit is not None:
        earlier["audit"] = outcome.audit
    return earlier


def converge(
    params: dict[str, Any],
    kind: str,
    desired: dict[str, Any],
    parts: dict[str, list[dict[str, Any]]],
    *,
    check: bool,
    driver: Exchange | None = None,
) -> dict[str, Any]:
    """Makes one object have the fields that the task gives, or deletes it.

    ``desired`` has the catalogue name and value of each field that the task gives. ``parts``
    has, for each part kind, the fields of each part that the task gives, by its name.
    """
    provider = params["provider"]
    adaptor, device = open_device(provider, driver)
    tasks = Tasks(provider["journal"])
    task = params.get("_bigip_task") or f"{kind} {params['name']}"
    timeout = float(provider.get("timeout") or 60)
    try:
        earlier = settle(adaptor, tasks, task, timeout)
        key = device.key(kind, params["name"])

        before = device.load(keys=[key], timeout=timeout).get(key)
        present = before is not None and before.presence == "present"
        if params.get("state", "present") == "absent" and not present:
            result = {"changed": False, "preview": {}}
            if earlier:
                result["earlier"] = earlier
            return result
        existing = set(before.parts) if present else set()

        def edits(tx: Any) -> None:
            if params.get("state", "present") == "absent":
                tx.delete(key)
                return
            tx.converge(key, desired, managed=list(desired))
            # A part that is there gets each field that the task gives, through the path of
            # its object; a part that is not there is added.
            for part_kind, entries in parts.items():
                field = part_kind.rsplit("/", 1)[-1]
                for entry in entries:
                    fields = {k: v for k, v in entry.items() if k != "name"}
                    if entry["name"] in existing:
                        for name, value in fields.items():
                            if value is None:
                                tx.clear(key, [field, entry["name"], name])
                            else:
                                tx.set(key, [field, entry["name"], name], value)
                    else:
                        tx.add(key.part(part_kind, entry["name"]), fields)
        owner = provider.get("owner")
        draft = device.transaction(owner=owner)
        edits(draft)
        draft.load(timeout=timeout)
        preview = draft.preview()
        result: dict[str, Any] = {
            "preview": preview.as_dict(),
            "changed": changes(preview),
            "diff": diff(before, preview),
        }
        if earlier:
            result["earlier"] = earlier
        if preview.blockers:
            raise failure(preview.blockers[0], **{**result, "changed": False})
        if check or not result["changed"]:
            return result
        tx = device.transaction(request_id=request_id(task, preview.digest), owner=owner,
                                audit=provider.get("audit") or "on-recovery")
        edits(tx)
        try:
            run = tx.submit(timeout=timeout)
            tasks.put(task, run.id)
            outcome = run.outcome(timeout=timeout)
        except InDoubtError as error:
            tasks.put(task, error.run.id)
            raise failure(error, **result) from error
        tasks.put(task, None)
        result["run"] = outcome.run.id
        result["changed"] = outcome.committed
        if outcome.audit is not None:
            result["audit"] = outcome.audit
        after = device.load(keys=[key], timeout=timeout).get(key)
        if after is not None and after.presence == "present":
            result["object"] = fields_of(after)
        return result
    except BigipError as error:
        raise failure(error) from error


def changes(preview: Any) -> bool:
    """Whether a preview changes the device."""
    return any(change["classification"] != "no_change" for change in preview.changes)


def diff(before: Any, preview: Any) -> dict[str, Any]:
    """The redacted difference of a preview, for diff mode: the value before and the value
    after each change, by the key and the path. A secret has the redacted form of the
    preview."""
    old: dict[str, Any] = {}
    new: dict[str, Any] = {}
    for change in preview.changes:
        if change["classification"] == "no_change":
            continue
        key = change["key"]
        where = [key["kind"], key["name"] or "", *map(str, change["path"])]
        edit = change["edit"]
        if edit["op"] == "set":
            value = edit.get("value")
        elif edit["op"] == "add":
            value = "added"
        elif edit["op"] == "delete":
            value = "deleted"
        else:
            value = None
        before_value = change["before"]
        if edit["op"] == "delete" and before is not None and not change["path"]:
            before_value = "present"
        _put(old, where, before_value)
        _put(new, where, value)
    return {
        "before": json.dumps(old, indent=2, sort_keys=True) + "\n",
        "after": json.dumps(new, indent=2, sort_keys=True) + "\n",
    }


def _put(tree: dict[str, Any], where: list[str], value: Any) -> None:
    """Puts a value into nested dicts, by its path."""
    for name in where[:-1]:
        tree = tree.setdefault(name, {})
    tree[where[-1]] = value


def spec_of(options: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The ``argument_spec`` of the options of a kind."""
    spec: dict[str, dict[str, Any]] = {}
    for name, option in options.items():
        entry: dict[str, Any] = {"type": option["type"]}
        if "elements" in option:
            entry["elements"] = option["elements"]
        if option.get("required"):
            entry["required"] = True
        if "options" in option:
            entry["options"] = spec_of(option["options"])
        spec[name] = entry
    return spec


class KindModule:
    """The module of one kind of the catalogue."""

    def __init__(self, kind: str, version: int, options: dict[str, dict[str, Any]]) -> None:
        self.kind = kind
        self.version = version
        self.options = options

    def argument_spec(self) -> dict[str, dict[str, Any]]:
        spec = {
            "provider": PROVIDER,
            "name": {"type": "str", "required": True},
            "state": {"type": "str", "choices": ["present", "absent"], "default": "present"},
            **INTERNAL,
        }
        spec.update(spec_of(self.options))
        return spec

    def desired(self, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
        """The fields that the task gives, by catalogue name, and the parts."""
        desired: dict[str, Any] = {}
        parts: dict[str, list[dict[str, Any]]] = {}
        for name, option in self.options.items():
            value = params.get(name)
            if value is None:
                continue
            if "options" in option:
                entries = []
                for item in value:
                    entry = {"name": item["name"]}
                    for sub, sub_option in option["options"].items():
                        if sub != "name" and item.get(sub) is not None:
                            entry[sub_option["field"]] = item[sub]
                    entries.append(entry)
                parts[option["part"]] = entries
                continue
            desired[option["field"]] = value
        return desired, parts

    def run(self) -> None:
        module = AnsibleModule(argument_spec=self.argument_spec(), supports_check_mode=True)
        if not HAS_LIBRARY:
            module.fail_json(msg="The bigip_control Python package is not installed.")
        desired, parts = self.desired(module.params)
        try:
            result = converge(module.params, self.kind, desired, parts, check=module.check_mode)
        except Failure as error:
            module.fail_json(**error.result)
        if not module._diff:
            result.pop("diff", None)
        module.exit_json(**result)
