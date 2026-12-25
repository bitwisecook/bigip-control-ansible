# SPDX-License-Identifier: MIT
"""The runtime of the modules: the connection, the request ID of a task, check mode, diff mode
and a run that is in doubt.

A module reads, previews, qualifies and commits in one run of the library. It never sends a
change again after an error that says the result is not known: it fails with the ID of the run,
and the next task with the same play, host and name gets the outcome of that run first.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import itertools
import importlib
import json
import os
import re
import ssl
import tempfile
import urllib.error
import urllib.request
from typing import Any, Callable, Iterator

from ansible.module_utils.basic import AnsibleModule

try:
    from bigip_control import Adaptor, Connection, Providers, RestDriver, TmshDriver
    from bigip_control.errors import BigipError, InDoubtError, UnavailableError
    from bigip_control.secret import SecretToken
    from bigip_control.transport import Exchange, Request, Response

    HAS_LIBRARY = True
except ImportError:  # pragma: no cover - the module reports it
    HAS_LIBRARY = False
    Exchange = object  # type: ignore[assignment,misc]
    UnavailableError = Exception  # type: ignore[assignment,misc]

#: The limit of a whole change, in seconds: a module or a software change restarts services of the device.
CHANGE_TIMEOUT = 1800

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
        "ca_file": {"type": "path"},
        "timeout": {"type": "int", "default": 60},
        "change_timeout": {"type": "int", "default": CHANGE_TIMEOUT},
        "journal": {"type": "path", "required": True},
        "authority": {"type": "str", "default": AUTHORITY},
        "owner": {"type": "str"},
        "driver": {"type": "str"},
        "audit": {"type": "str", "choices": ["on-recovery", "always"], "default": "on-recovery"},
    },
}

#: The options that the action plugin adds: the key of the task.
INTERNAL = {"_bigip_task": {"type": "str"}}


def management_authority(server: str, server_port: int = 443) -> str:
    host = f"[{server}]" if ":" in server and not server.startswith("[") else server
    return f"{host}:{server_port}"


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
        ca_file: str | None = None,
        timeout: int = 60,
        **_: object,
    ) -> None:
        self.origin = "https://" + management_authority(server, server_port)
        self.authorization = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        if ca_file and not validate_certs:
            raise Failure("ca_file needs validate_certs.", code="bigip.connection.ca")
        try:
            # With a file, the context trusts only the authorities in it.
            self.context = ssl.create_default_context(cafile=ca_file or None)
        except OSError as error:
            raise Failure(f"The certificate authorities in {ca_file} cannot be read: {error}",
                          code="bigip.connection.ca") from error
        if not validate_certs:
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE
        self.verifies_tls = validate_certs
        self.timeout = timeout

    def send(self, request: Request) -> Response:
        headers = dict(request.headers)
        if all(name.casefold() != "authorization" for name in headers):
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
        except urllib.error.URLError as error:
            if isinstance(error.reason, ssl.SSLCertVerificationError):
                # The library keeps the code and the text of its own errors, and only the type of others.
                raise CertificateError(self.origin, error.reason) from error
            raise


class CertificateError(UnavailableError):
    """A certificate that is not trusted. The device got no request."""

    code = "bigip.transport.certificate"
    class_ = "unavailable"

    def __init__(self, origin: str, error: ssl.SSLCertVerificationError) -> None:
        self.text = f"The certificate of {origin} is not trusted, so nothing was sent: {error}"
        # The library reads only the text, the code and the class of an error that an exchange raises.
        Exception.__init__(self, self.text)

    def __str__(self) -> str:
        return self.text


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


def needs_shell(kind: str) -> bool:
    """Whether the library reads and writes the kind only through the shell of the device."""
    return kind.startswith("zonerunner/")


def open_device(
    provider: dict[str, Any],
    driver: Exchange | None = None,
    *,
    tmsh: bool = False,
    resolver: Callable[..., Any] | None = None,
    first_contact: bool = False,
) -> tuple[Any, Any]:
    """The adaptor and the device of a provider, with the journal in its folder."""
    os.makedirs(provider["journal"], exist_ok=True)
    connection = Connection.exchange(driver or driver_of(provider))
    if first_contact:
        authority = management_authority(provider["server"], provider.get("server_port", 443))
        connection = connection.with_authority(authority).with_account(provider["user"])
    drivers: list[RestDriver | TmshDriver] = [RestDriver(connection)]
    if tmsh:
        drivers.append(TmshDriver(Connection.shell_over_rest(connection)))
    providers = Providers.journal(provider["journal"])
    if resolver is not None:
        providers = providers.secrets(resolver)
    device_authority = provider.get("authority") or AUTHORITY
    adaptor = Adaptor.open({device_authority: drivers}, providers=providers)
    return adaptor, adaptor.device(device_authority)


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


def request_id(task: str, digest: str, attempt: int = 0) -> str:
    """The request ID of a change: the play, the host, the task, the digest of the planned
    change, and how many earlier runs had the same plan. A request ID is for one run."""
    text = f"{task}\n{digest}" + (f"\n{attempt}" if attempt else "")
    return "ansible-" + hashlib.sha256(text.encode()).hexdigest()[:32]


#: The states of a run that has not ended.
PENDING = ("admitted", "in-doubt", "prepared")


def next_request(adaptor: Any, tasks: Tasks, task: str, digest: str) -> str | None:
    """The request ID for a new run of a plan, or None if a run of this plan has not ended.

    The same plan can be right again after its run ended: a created object was deleted, or the
    change was not sent. That needs a new run. A run that has not ended is the run of an
    interrupted task: it becomes the last run of the task, and the caller gets its outcome."""
    for attempt in itertools.count():
        request = request_id(task, digest, attempt)
        try:
            run = adaptor.run_for_request(request)
        except BigipError as error:
            if error.code != "bigip.run.not-found":
                raise
            return request
        if run.status().state in PENDING:
            tasks.put(task, run.id)
            return None
    raise AssertionError("unreachable")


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


def settle(adaptor: Any, tasks: Tasks, task: str, timeout: float,
           *, check: bool = False) -> dict[str, Any] | None:
    """Gets the outcome of the last run of a task before a new plan."""
    run_id = tasks.get(task)
    if run_id is None:
        return None
    run = adaptor.run(run_id)
    if check:
        return checked_history(run)
    if run.status().state == "not-committed":
        # The run ended with no change, and the task that made it gave its failure.
        tasks.put(task, None)
        return {"run": run_id, "committed": False}
    return summary(finish_run(run, tasks, task, timeout))


def unfinished(run_id: str, **extra: Any) -> Failure:
    """The failure of a task whose run did not end within the limit of the task."""
    return Failure(
        f"Run {run_id} did not end within change_timeout, so the result of the change is not known."
        " The module does not send it again; the next run of this task gets its outcome first.",
        **{**extra, "code": "bigip.run.unfinished", "run": run_id},
    )


def finish_run(run: Any, tasks: Tasks, task: str, timeout: float) -> Any:
    tasks.put(task, run.id)
    try:
        outcome = run.outcome(timeout=timeout)
    except TimeoutError as error:
        raise unfinished(run.id) from error
    except BigipError:
        if run.status().state not in PENDING:
            tasks.put(task, None)
        raise
    tasks.put(task, None)
    return outcome


def checked_history(run: Any) -> dict[str, Any]:
    """Reads only the journal in check mode, even when a run could still send."""
    state = run.status().state
    if state in PENDING:
        raise Failure("Check mode cannot continue this pending run.", run=run.id, changed=False)
    return {"run": run.id, "committed": state == "committed"}


def summary(outcome: Any) -> dict[str, Any]:
    result = {"run": outcome.run.id, "committed": outcome.committed}
    if outcome.audit is not None:
        result["audit"] = outcome.audit
    return result


def execute(tx: Any, tasks: Tasks, task: str, timeout: float, result: dict[str, Any]) -> None:
    """Admits the checked transaction and records its run before any effect."""
    try:
        run = tx.submit(timeout=timeout)
        outcome = finish_run(run, tasks, task, timeout)
    except InDoubtError as error:
        tasks.put(task, error.run.id)
        raise failure(error, **result) from error
    except TimeoutError as error:
        if getattr(error, "run", None) is None:
            raise
        tasks.put(task, error.run.id)
        raise unfinished(error.run.id, **result) from error
    except Failure as error:
        details = {name: value for name, value in error.result.items() if name != "msg"}
        raise Failure(str(error), **{**result, **details}) from error
    details = summary(outcome)
    result["changed"] = details.pop("committed")
    result.update(details)


def show_preview(preview: Any, result: dict[str, Any]) -> None:
    """Adds a warning for each effect of the preview that the library cannot undo, and the
    warnings of the library. The digest is of the effects only, so it is the same on each device
    that has the same ones."""
    notes = [f"{note['target']}: {hide_communities(note['reason'])}" for note in preview.irreversible]
    if notes:
        result["irreversible"] = notes
        # Letters only: Ansible can mask a number of the input inside a digest with digits.
        digest = hashlib.sha256(json.dumps(sorted(notes)).encode()).hexdigest()[:16]
        result["irreversible_digest"] = digest.translate(str.maketrans("0123456789", "ghijklmnop"))
        result["warnings"] = [f"This change cannot be undone. {note}" for note in notes]
    unchecked = [f"Check this change. {note['target']}: {hide_communities(note['reason'])}" for note in preview.warnings]
    if unchecked:
        result["warnings"] = result.get("warnings", []) + unchecked


# DO uses the community string as the name of the object, and the preview names it.
COMMUNITY = re.compile(r"(SnmpCommunity /Common/).*?(?=, (?:possibly )?(?:remove|create|change module) |$)", re.DOTALL)
COMMUNITY_ENTRY = re.compile(r'("class":"SnmpCommunity","name":")(?:[^"\\]|\\.)*')


def hide_communities(value: Any) -> Any:
    """A part of a preview, without the SNMP community strings of the device and the declaration."""
    if isinstance(value, dict):
        return {key: hide_communities(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide_communities(item) for item in value]
    if isinstance(value, str):
        return COMMUNITY_ENTRY.sub(r"\1(hidden)", COMMUNITY.sub(r"\1(hidden)", value))
    return value


# The options with a whole document, which Ansible masks value by value.
DOCUMENTS = ("declaration", "parameters", "inputs")
SECRET_NAME = re.compile(r"pass|secret|private|community|token|credential|regkey|key$|hash", re.IGNORECASE)
LEVELS = {"none", "minimum", "nominal", "dedicated"}


def _sort_values(document: Any, readable: set[str], secret: set[str], field: str = "", plain: bool = False) -> None:
    """Sorts the names and values of a document into what a person may read and what not."""
    if isinstance(document, dict):
        kind = document.get("class")
        for key, value in document.items():
            community = isinstance(value, dict) and value.get("class") == "SnmpCommunity"
            (secret if community else readable).add(str(key))
            _sort_values(value, readable, secret, str(key), key == "class"
                         or key == "name" and kind != "SnmpCommunity"
                         or kind == "Provision" and value in LEVELS
                         or kind in ("VLAN", "Trunk", "Tunnel") and key in ("tag", "mtu"))
    elif isinstance(document, list):
        for value in document:
            _sort_values(value, readable, secret, field, plain)
    elif document is not None and not isinstance(document, bool):
        text = str(document)
        if SECRET_NAME.search(field) or not plain and text.isdigit():
            secret.add(text)
        elif plain:
            readable.add(text)


def unmask_names(module: Any) -> None:
    """Keeps names, classes, module levels, VLAN tags and MTUs of a document readable.

    Ansible masks each value of a `no_log` document in the whole result, so a class such as
    `VLAN` disappears from the warnings. Each other value stays masked, also a short number,
    because it can be a PIN. An SNMP community is masked also where it is the name of its object.
    """
    readable: set[str] = set()
    secret = {str(module.params.get(option) or "") for option in ("bootstrap_password", "replacement_password")}
    secret.add(str((module.params.get("provider") or {}).get("password") or ""))

    def find(params: Any) -> None:
        for option, value in params.items() if isinstance(params, dict) else ():
            if option in DOCUMENTS:
                _sort_values(value, readable, secret)
            else:
                find(value)

    find(module.params)
    module.no_log_values -= readable - secret
    module.no_log_values |= secret - {""}


def warn(module: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Gives the warnings of a result to the user, and the rest of the result."""
    unmask_names(module)
    for text in result.pop("warnings", []):
        module.warn(text)
    return result


def layer_transaction(
    params: dict[str, Any],
    layer: str,
    draft_of: Callable[[Any, str | None], Any],
    *,
    check: bool,
    driver: Exchange | None = None,
    tmsh: bool = False,
    resolver: Callable[..., Any] | None = None,
    revision: str | None = None,
    first_contact: bool = False,
    review_effects: bool = False,
) -> dict[str, Any]:
    """Runs a device onboarding or workload draft through the checked transaction API.

    With ``review_effects``, a change that cannot be undone needs ``accepted_effects``, the
    digest of the effects that an earlier run or check mode showed.
    """
    provider = params["provider"]
    tasks = Tasks(provider["journal"])
    task = "\n".join((layer, provider["server"], str(provider.get("server_port", 443)),
                      params.get("_bigip_task") or ""))
    timeout = float(provider.get("timeout") or 60)
    change_timeout = float(provider.get("change_timeout") or CHANGE_TIMEOUT)
    try:
        adaptor, device = open_device(provider, driver, tmsh=tmsh, resolver=resolver, first_contact=first_contact)
        earlier = settle(adaptor, tasks, task, change_timeout, check=check)
        # A DO revision has a single request ID. The journal can find that request
        # even when the task file was cleared after an acknowledged outcome.
        stable_request = None
        if revision is not None:
            stable_request = request_id(task, revision)
            try:
                previous = adaptor.run_for_request(stable_request)
            except BigipError as error:
                if error.code != "bigip.run.not-found":
                    raise
            else:
                if check:
                    previous_outcome = checked_history(previous)
                elif earlier is not None and earlier["run"] == previous.id:
                    previous_outcome = earlier
                else:
                    previous_outcome = summary(finish_run(previous, tasks, task, change_timeout))
                return {"changed": False, "preview": {}, "earlier": previous_outcome}

        draft = draft_of(device, stable_request)
        draft.load(timeout=timeout)
        preview = draft.preview()
        result: dict[str, Any] = {
            "preview": hide_communities(preview.as_dict()),
            "changed": bool(preview.units),
            "diff": diff(None, preview),
        }
        show_preview(preview, result)
        if earlier is not None:
            result["earlier"] = earlier
        if preview.blockers:
            raise failure(preview.blockers[0], **{**result, "changed": False})
        if check or not result["changed"]:
            return result
        seen = result.get("irreversible_digest")
        if review_effects and params.get("accept_irreversible") and seen and params.get("accepted_effects") != seen:
            raise Failure("Nothing was sent. This change cannot be undone, and accepted_effects does not name its "
                          f"effects. If you accept them, set accepted_effects to {seen}. The effects: "
                          + " | ".join(result["irreversible"]),
                          code="bigip.host.effects", **{**result, "changed": False})
        tx = draft
        if stable_request is None:
            request = next_request(adaptor, tasks, task, preview.digest)
            if request is None:
                return layer_transaction(params, layer, draft_of, check=check, driver=driver,
                                         tmsh=tmsh, resolver=resolver, revision=revision,
                                         first_contact=first_contact, review_effects=review_effects)
            stored = draft.stored()
            stored["request_id"] = request
            tx = device.restore(stored)
        tx.set_audit(provider.get("audit") or "on-recovery")
        if params.get("accept_irreversible"):
            tx.accept_irreversible()
        execute(tx, tasks, task, change_timeout, result)
        return result
    except BigipError as error:
        raise failure(error) from error
    except TimeoutError as error:
        raise Failure(f"The device did not answer within {timeout:g} seconds.",
                      code="bigip.task.timeout") from error


def converge(
    params: dict[str, Any],
    kind: str,
    desired: dict[str, Any],
    parts: dict[str, list[dict[str, Any]]],
    *,
    absent: dict[str, list[str]] | None = None,
    secrets: dict[tuple[str, ...], str] | None = None,
    collections: dict[str, str] | None = None,
    check: bool,
    driver: Exchange | None = None,
) -> dict[str, Any]:
    """Makes one object have the fields that the task gives, or deletes it.

    ``desired`` has the catalogue name and value of each field that the task gives. ``parts``
    has, for each part kind, the fields of each part that the task gives, by its name.
    ``secrets`` has each secret that the task gives, by its field, or by the part kind, the
    name of the part and its field. The library gets a token for it, and never the value.
    ``absent`` has, for each part kind, the names of the parts to delete. A part that neither
    of them names does not change. ``collections`` has the field of the object that has the parts
    of a kind, such as ``urls`` for ``asm/policy/url``, where the kind does not end with it.
    """
    absent = absent or {}
    for part_kind, names in absent.items():
        both = set(names) & {entry["name"] for entry in parts.get(part_kind, [])}
        if both:
            raise Failure(f"The task both adds and deletes {part_kind} {', '.join(sorted(both))}.",
                          changed=False)
    for part_kind in {**parts, **absent}:
        for name in [*absent.get(part_kind, []), *(entry["name"] for entry in parts.get(part_kind, []))]:
            check_entry_name(part_kind, name)
    empty = sorted(part_kind.rsplit("/", 1)[-1] for part_kind, entries in parts.items()
                   if not entries and part_kind not in absent)
    provider = params["provider"]
    secrets = secrets or {}
    version = params.get("secret_version")
    if secrets and not version:
        raise Failure("The task gives a secret, so it needs secret_version. Change the version with the secret.",
                      changed=False)
    # The name of a token says which field it is for, so that the journal knows it in the next run.
    tokens = {"ansible-" + hashlib.sha256("\n".join((kind, params["name"], *where)).encode()).hexdigest()[:24]: where
              for where in secrets}

    def resolve(lookup: Any) -> str | None:
        where = tokens.get(lookup.location) if lookup.version == version else None
        return secrets[where] if where else None

    adaptor, device = open_device(provider, driver, tmsh=needs_shell(kind),
                                  resolver=resolve if secrets else None)
    tasks = Tasks(provider["journal"])
    task = params.get("_bigip_task") or f"{kind} {params['name']}"
    timeout = float(provider.get("timeout") or 60)
    change_timeout = float(provider.get("change_timeout") or CHANGE_TIMEOUT)
    try:
        earlier = settle(adaptor, tasks, task, change_timeout, check=check)
        key = device.key(kind, params["name"])

        before = device.load(keys=[key], timeout=timeout).observation(key)
        present = before is not None and before.presence == "present"
        if before is not None and before.presence == "unknown":
            raise Failure(f"The account does not see whether {kind} {params['name']} exists. "
                          "Check its role in the partition.", code="bigip.presence.unknown",
                          changed=False)
        if params.get("state", "present") == "absent" and not present:
            result = {"changed": False, "preview": {}}
            if earlier:
                result["earlier"] = earlier
            return result
        if params.get("state", "present") == "absent":
            refuse_delete_with_copy(device, kind, params["name"], timeout)
        existing = {(part.key.kind, part.key.name or name)
                    for name, part in before.parts.items()} if present else set()
        # The library gives a part the name of its field, a slash and its own name.
        fields_of_parts = {part.key.kind: name.removesuffix("/" + part.key.name)
                           for name, part in (before.parts.items() if present else ())
                           if part.key.name and name.endswith("/" + part.key.name)}

        def collection(part_kind: str) -> str:
            return fields_of_parts.get(part_kind) or (collections or {}).get(part_kind) or part_kind.rsplit("/", 1)[-1]

        if present:
            refuse_entries_of_copy(device, kind, params["name"], {
                (part_kind, name) for part_kind, names in absent.items() for name in names} - existing, timeout)
        # The device has the copy of a profile in its place: the task means the copy.
        attached = {(part_kind, name): copy
                    for part_kind, names in [*absent.items(), *((k, [e["name"] for e in v]) for k, v in parts.items())]
                    for name in names if (copy := copy_of(part_kind, name, existing))}
        if attached:
            parts = {part_kind: [{**entry, "name": attached.get((part_kind, entry["name"]), entry["name"])}
                                 for entry in entries] for part_kind, entries in parts.items()}
            absent = {part_kind: [attached.get((part_kind, name), name) for name in names]
                      for part_kind, names in absent.items()}

        def edits(tx: Any) -> None:
            if params.get("state", "present") == "absent":
                tx.delete(key)
                return
            tx.converge(key, desired, managed=list(desired))
            # A part that is there gets each field that the task gives, through the path of
            # its object; a part that is not there is added.
            for part_kind, entries in parts.items():
                field = collection(part_kind)
                for entry in entries:
                    fields = {"name" if k == NAME_FIELD else k: v for k, v in entry.items() if k != "name"}
                    if (part_kind, entry["name"]) in existing:
                        for name, value in fields.items():
                            if value is None:
                                tx.clear(key, [field, entry["name"], name])
                            else:
                                tx.set(key, [field, entry["name"], name], value)
                    else:
                        tx.add(key.part(part_kind, entry["name"]), fields)
            for part_kind, names in absent.items():
                for name in sorted(set(names)):
                    if (part_kind, name) in existing:
                        tx.delete(key.part(part_kind, name))
            for token, where in tokens.items():
                path = [collection(where[0]), *where[1:]] if len(where) > 1 else list(where)
                tx.secret(key, path, SecretToken(token, version=version))
        owner = provider.get("owner")
        draft = device.transaction(owner=owner)
        edits(draft)
        draft.load(timeout=timeout)
        preview = draft.preview()
        result: dict[str, Any] = {
            "preview": hide_communities(preview.as_dict()),
            "changed": changes(preview),
            "diff": diff(before, preview),
        }
        show_preview(preview, result)
        for part_kind in empty:
            result.setdefault("warnings", []).append(
                f"The list of {part_kind} entries is empty, so the task changes no entry. To delete an entry, "
                "give its name with state: absent.")
        for (_part, name), copy in sorted(attached.items()):
            result.setdefault("warnings", []).append(
                f"{params['name']} has {copy}, the copy of {name} that traffic uses. The task applies to the copy.")
        if earlier:
            result["earlier"] = earlier
        if preview.blockers:
            raise failure(preview.blockers[0], **{**result, "changed": False})
        if check or not result["changed"]:
            return result
        request = next_request(adaptor, tasks, task, preview.digest)
        if request is None:
            return converge(params, kind, desired, parts, absent=absent, secrets=secrets,
                            collections=collections, check=check, driver=driver)
        tx = device.transaction(request_id=request, owner=owner,
                                audit=provider.get("audit") or "on-recovery")
        edits(tx)
        if params.get("accept_irreversible"):
            tx.accept_irreversible()
        execute(tx, tasks, task, change_timeout, result)
        after = device.load(keys=[key], timeout=timeout).observation(key)
        if after is not None and after.presence == "present":
            result["object"] = fields_of(after)
        return result
    except BigipError as error:
        raise failure(error) from error
    except TimeoutError as error:
        raise Failure(f"The device did not answer within {timeout:g} seconds.",
                      code="bigip.task.timeout") from error


#: The rule of the library for the names of secret fields (crates/call/src/secret.rs), in the
#: letters that REST, tmsh and the modules have in common.
SECRET_ENDINGS = ("password", "passwd", "passphrase", "secret", "hmac", "privatekey", "sharedkey")
SECRET_NAMES = frozenset((
    "accesskey", "apiauthkey", "apikey", "authkey", "awssecretkey", "bindpw", "clientjwekey",
    "clientsidekey", "communityname", "controlkey", "cookiekey", "customerkey", "encryptionkey",
    "encryptkey", "hpkekey", "jwtrefreshtokenenckey", "masterkey", "mdmtoken", "restrictedkey",
    "snmpcommunity", "symunitkey", "token", "trapcommunity"))
HIDDEN = "(hidden)"
#: A tmsh property at the start of a line or of a block, with its value.
TMSH_PROPERTY = re.compile(r'(?m)(^[ \t]*|\{[ \t]+)([a-z][a-z0-9-]*)([ \t]+)("(?:\\.|[^"\\])*"|[^\s{}]+)')


def is_secret_field(where: str, field: str) -> bool:
    """Whether the field is a secret. ``where`` is the REST path or the tmsh component."""
    name = field.replace("-", "").replace("_", "").lower()
    if name == "community":
        return "snmp" in where
    if name == "key":
        return "dynad" in where
    if name in ("registrationkey", "addonkeys"):
        return "license" in where
    name = name.removesuffix("encrypted")
    return name in SECRET_NAMES or name.endswith(SECRET_ENDINGS)


def hide_secrets(where: str, value: Any) -> Any:
    """The JSON of a device without the values of its secret fields."""
    if isinstance(value, list):
        return [hide_secrets(where, item) for item in value]
    if not isinstance(value, dict):
        return value
    return {name: HIDDEN if is_secret_field(where, name) and item not in (None, "", "none")
            else hide_secrets(where, item) for name, item in value.items()}


def hide_tmsh_secrets(component: str, text: str) -> str:
    """The text of tmsh without the values of its secret properties. Each object starts at
    the start of a line, and its first line says what it is."""
    def hide(where: str, match: re.Match[str]) -> str:
        start, name, space, value = match.groups()
        if value in ('""', "none") or not is_secret_field(where, name):
            return match.group(0)
        return f"{start}{name}{space}{HIDDEN}"

    objects = re.split(r"(?m)^(?=[^\s}])", text)
    return "".join(TMSH_PROPERTY.sub(functools.partial(hide, f"{component} {one.partition(chr(10))[0]}"), one)
                   for one in objects)


#: The key of an entry for the catalogue field ``name``, because ``name`` is the entry itself.
#: A WAF URL is such an entry: ``https:/login`` has the field ``name`` with ``/login``.
NAME_FIELD = "name-value"


#: The start of the name of a URL entry of a WAF policy. The device refuses another
#: form only after the library has started to write.
URL_NAMES = {
    "asm/policy/url": (re.compile(r"https?:."), "http:/index.html or https:/index.html"),
    "asm/policy/websocket-url": (re.compile(r"wss?:."), "ws:/chat or wss:/chat"),
}


def check_entry_name(part_kind: str, name: str) -> None:
    """Stop a task that names a URL entry without its protocol."""
    form, example = URL_NAMES.get(part_kind, (None, ""))
    if form and not form.match(name):
        raise Failure(f"The name of the {part_kind} entry {name!r} needs the protocol before the URL, "
                      f"such as {example}.", changed=False)


def copy_of(part_kind: str, name: str, existing: set[tuple[str, str]]) -> str | None:
    """The copy of an Access profile that a virtual server has in place of the profile
    ``name``, or None. The library gives a copy the name of its original and a digest."""
    if part_kind != "ltm/virtual/profiles" or (part_kind, name) in existing:
        return None
    copies = [one for kind, one in existing
              if kind == part_kind and re.fullmatch(re.escape(name) + "_g[0-9a-fA-F]{12}", one)]
    return copies[0] if len(copies) == 1 else None


def copies_of(device: Any, kind: str, name: str, timeout: float) -> dict[str, Any]:
    """The copies of a policy or profile that the device has, by name."""
    if kind not in ("asm/policy", "apm/profile/access"):
        return {}
    view = device.load(kind, timeout=timeout)
    return {key.name: view.observation(key) for key in view.keys()
            if key.kind == kind and re.fullmatch(re.escape(name) + "_g[0-9a-fA-F]{12}", key.name or "")
            and view.observation(key).presence == "present"}


def refuse_delete_with_copy(device: Any, kind: str, name: str, timeout: float) -> None:
    """Stop the delete of a policy or profile that has a copy. The delete names only the
    original, so traffic would keep the copy."""
    copies = sorted(copies_of(device, kind, name, timeout))
    if copies:
        raise Failure(
            f"The device has {', '.join(copies)}, a copy of {kind} {name} that an earlier change made, and "
            "traffic can use it. A delete of the original does not remove the copy. First take the copy out "
            "of each virtual server and LTM policy that names it, and delete the copy. Then run the task again.",
            changed=False, copies=copies)


def refuse_entries_of_copy(device: Any, kind: str, name: str, missing: set[tuple[str, str]], timeout: float) -> None:
    """Stop the removal of an entry that only a copy has. The original has nothing to
    remove, so the library would report no change."""
    if not missing:
        return
    for copy, observed in copies_of(device, kind, name, timeout).items():
        for part_name, part in observed.parts.items():
            if (part.key.kind, part.key.name or part_name) in missing:
                raise Failure(
                    f"{copy} has the entry {part.key.name or part_name}, and {name} does not. Traffic can use "
                    "the copy, so remove the entry there.", changed=False, copies=[copy])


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
        elif edit["op"] == "secret":
            value = f"secret, version {edit['token'].get('version')}"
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
    """Puts a value into nested dicts, by its path. An object can be new and have changes of
    its fields too. Then its own value has the name ``.``."""
    for name in where[:-1]:
        inner = tree.setdefault(name, {})
        if not isinstance(inner, dict):
            inner = tree[name] = {} if inner is None else {".": inner}
        tree = inner
    if isinstance(tree.get(where[-1]), dict) and not isinstance(value, dict):
        tree, where = tree[where[-1]], ["."]
        if value is None:
            return
    tree[where[-1]] = value


#: The option that adds or deletes an object, or a part of one.
STATE = {"type": "str", "choices": ["present", "absent"], "default": "present"}


def spec_of(options: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The ``argument_spec`` of the options of a kind."""
    spec: dict[str, dict[str, Any]] = {}
    for name, option in options.items():
        entry: dict[str, Any] = {"type": option["type"]}
        if "elements" in option:
            entry["elements"] = option["elements"]
        if option.get("required"):
            entry["required"] = True
        if option.get("secret"):
            entry["no_log"] = True
        if "options" in option:
            entry["options"] = spec_of(option["options"])
            if "part" in option:
                entry["options"]["state"] = STATE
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
            "state": STATE,
            "accept_irreversible": {"type": "bool", "default": False},
            **INTERNAL,
        }
        spec.update(spec_of(self.options))
        if any(option.get("secret") or any(sub.get("secret") for sub in option.get("options", {}).values())
               for option in self.options.values()):
            spec["secret_version"] = {"type": "str", "no_log": False}
        return spec

    def desired(
        self, params: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]], dict[str, list[str]], dict[tuple[str, ...], str]]:
        """The fields that the task gives, by catalogue name, the parts, the names of the
        parts that the task deletes, and the secrets."""
        secrets: dict[tuple[str, ...], str] = {}
        desired: dict[str, Any] = {}
        parts: dict[str, list[dict[str, Any]]] = {}
        absent: dict[str, list[str]] = {}
        for name, option in self.options.items():
            value = params.get(name)
            if value is None:
                continue
            if "options" in option:
                entries = []
                for item in value:
                    if item.get("state") == "absent":
                        absent.setdefault(option["part"], []).append(item["name"])
                        continue
                    entry = {"name": item["name"]}
                    for sub, sub_option in option["options"].items():
                        if sub_option.get("secret"):
                            if item.get(sub) is not None:
                                secrets[(option["part"], item["name"], sub_option["field"])] = item[sub]
                        elif sub != "name" and item.get(sub) is not None:
                            field = sub_option["field"]
                            entry[NAME_FIELD if field == "name" else field] = item[sub]
                    entries.append(entry)
                parts[option["part"]] = entries
                continue
            if option.get("secret"):
                secrets[(option["field"],)] = value
            else:
                desired[option["field"]] = value
        return desired, parts, absent, secrets

    def run(self) -> None:
        module = AnsibleModule(argument_spec=self.argument_spec(), supports_check_mode=True)
        if not HAS_LIBRARY:
            module.fail_json(msg="The bigip_control Python package is not installed.")
        desired, parts, absent, secrets = self.desired(module.params)
        try:
            result = converge(module.params, self.kind, desired, parts, absent=absent, secrets=secrets,
                              collections={option["part"]: option["field"] for option in self.options.values()
                                           if "options" in option},
                              check=module.check_mode)
        except Failure as error:
            module.fail_json(**warn(module, error.result))
        if not module._diff:
            result.pop("diff", None)
        module.exit_json(**warn(module, result))
