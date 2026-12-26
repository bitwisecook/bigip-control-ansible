# bitwisecook.bigip_control

An Ansible collection for BIG-IP, on the Python binding of
[bigip-control](https://github.com/bitwisecook/bigip-control-rs).

- `onboarding` previews and applies device baseline provisioning or Declarative Onboarding.
- `workload` previews and applies a native workload document, using its owner and placement.
- `facts` reads the objects of a kind, or one object.
- `object` manages one object of any kind that the library manages, with the field names of
  the catalogue.
- A module for each kind that the library manages, such as `ltm_pool`, has typed options. The
  generator of bigip-control writes these modules from the catalogue. Do not edit them.

## Collection releases

Push a version tag that matches the version in `galaxy.yml`. After the
Ansible test matrix passes, CI publishes the collection archive and its
SHA-256 checksum to GitHub Releases.

## Behaviour

- A module sends a change only through the one write path of the library: it reads, previews,
  qualifies and commits in one run.
- Check mode gives the preview and sends nothing. Diff mode gives the redacted difference.
- A module manages only the options that the task gives.
- The request ID of a change is from the play, the host, the task and the digest of the planned
  change. A module that stops before it returns finds the same run in its next process, and
  never sends the change again.
- If the result of a change is not known, the task fails with the ID of the run. The next run
  of the same task gets the outcome of that run first. Keep the folder of `provider.journal`.
- A module never retries by the type of an error.

## Writes that the library permits

The library sends a write only if a check on a real device qualified it, for the
same version and build. The records of this SDK revision are for BIG-IP 21.1.0.4
build 0.0.3. Without a record the preview has the code `bigip.qualify.capability`,
and nothing is sent. A task fails then, and its result has the preview.
Check mode fails too. If it cannot read the version of the device, only the task itself
finds a missing record. It then fails and sends nothing.

With a record:

- `onboarding`: `native` (modules), `dns`, `ntp`, `extension` and `software`
- the push of `config_sync` to a device group
- `workload`: `native` for the object kinds of the list, `iapp` and `iapps_lx`
- LTM: nodes, pools and members, HTTP and TCP monitors, HTTP and SSL profiles,
  virtual servers and their profiles, iRules, policies, cipher rules and cipher groups
- the certificate entries of a client SSL profile
- `tmsh` scripts, and WAF signatures and signature sets
- in a workload document also: the LTM policies of a virtual server, the rules of an LTM
  policy, and internal data groups with their records
- DNS iRules, the entries of a DNS server, of an A pool and of an A wide IP, tunnels
  and ZoneRunner objects
- a change, but no create, of an access profile, an access policy or its items, and
  of a WAF policy

Without a record, so refused for now:

- `onboarding`: `do`
- a passphrase of an SSL profile
- a new firewall policy and external data groups

`catalogue/capabilities.toml` of the SDK has the full list.

## Example

```yaml
# The library talks to the BIG-IP over HTTPS. Thus the play runs on this computer.
- hosts: localhost
  gather_facts: false
  vars:
    # These values tell each task how to reach the device.
    bigip:
      server: bigip.example.net
      user: "{{ bigip_user }}"
      password: "{{ bigip_password }}"
      # The library records each change in this folder. Keep the folder between runs.
      journal: /var/lib/bigip-control/journal
  tasks:
    # This task changes one member of a pool that exists.
    - name: Set the ratio of a pool member
      bitwisecook.bigip_control.ltm_pool:
        name: /Common/web
        members:
          # Only this member changes. Each other member keeps its values.
          - name: /Common/web1:80
            # The member gets this ratio. A second run finds the value and changes nothing.
            ratio: 5
        provider: "{{ bigip }}"
```

## Device certificate

A module verifies the certificate of the device against the certificate
authorities of the system. To use your own authority, give its PEM file in
`ca_file` of the provider. Then only the authorities in that file are trusted.
The certificate must have the name or the address of `server` in its subject
alternative name. Python 3.13 and later also check that a certificate of your own
authority has the authority key identifier extension.

```yaml
bigip:
  # The certificate of the device must have this name.
  server: bigip.example.net
  # Only the authorities in this file are trusted.
  ca_file: /etc/ssl/company-ca.pem
```

`validate_certs: false` accepts each certificate. The library then sends no
secret through the connection. The peers of `config_sync` and `workload_stage`
also have `ca_file`, and are always verified. A certificate that is not trusted
gives the code `bigip.transport.certificate`, and nothing is sent.

## Time limits

`timeout` of the provider is the limit of one request. `change_timeout` is the
limit of a whole change, 1800 seconds if you do not set it, because a module, a
package or the software can take many minutes. If a change takes longer, the task
fails and does not send it again. The next run of the same task, with the same
journal, gets its outcome first.

## Running licence status

Use the read-only module to see the running device's licensed version, platform,
end date and service-check date. Fields the device does not report are null.

```yaml
# This task only reads. It changes nothing on the device.
- name: Read the running licence status
  bitwisecook.bigip_control.license_status:
    provider: "{{ bigip }}"
  # Later tasks find the result in this variable.
  register: licence
```

## First-contact password replacement

Use `config_sync_group` to read the configured members and exact commit
revisions from an individual management endpoint. Read each peer
independently when checking convergence.

```yaml
# This task only reads the state of one device group.
- name: Read the device's view of the edge ConfigSync group
  bitwisecook.bigip_control.config_sync_group:
    provider: "{{ bigip_connection }}"
    group: /Common/edge
  # The next example uses values from this result.
  register: edge_config_sync
```

Use `config_sync` for a reviewed group push after the writer's changes.
Supply all member endpoints and the exact previous and expected revision
tuples from the group reads. Check mode previews the peer preconditions.
Use the same request ID, intent and journal when repeating an uncertain
task. For other tasks managing those peers, set `provider.authority` to
the matching ConfigSync authority and use that journal.

```yaml
# This task pushes the configuration of one device to the others in its group.
- name: Deliver the reviewed edge revision
  bitwisecook.bigip_control.config_sync:
    group: /Common/edge
    # The configuration of this device goes to the other devices.
    writer: edge_a
    # The same request ID always means the same push. A new release needs a new ID.
    request_id: "edge-{{ release }}"
    # The push stops if one of these two revisions is not on the device.
    previous: "{{ prior_revision }}"
    expected: "{{ writer_revision }}"
    # Give the management address of each device in the group.
    peers: "{{ edge_management_endpoints }}"
    journal: "{{ bigip_journal }}"
    # A device that receives the push can also save it. This line accepts that.
    accept_receiving_save: true
```

The onboarding module can replace the provider user's expired management
password over verified HTTPS. Supply the two passwords from Ansible Vault
and keep the same version and journal when recovering the task.

```yaml
# Use this task one time, for a password that the device calls expired.
- name: Replace the expired management password
  bitwisecook.bigip_control.onboarding:
    provider: "{{ bigip }}"
    # This engine signs in with the old password and sets the new one.
    engine: first_contact
    # Keep both passwords in Ansible Vault. The first is the expired one.
    bootstrap_password: "{{ vault_bigip_bootstrap_password }}"
    replacement_password: "{{ vault_bigip_replacement_password }}"
    # Change this name when you change the two passwords.
    password_version: site-east-bootstrap-v1
    # The library cannot give the old password back. This line accepts that.
    accept_irreversible: true
```

Check mode shows the account change. Apply checks the device's expiry response
before submitting the change. Recovery checks the replacement credential.
Use the replacement for subsequent management tasks.

## Declarative Onboarding

**DO can delete objects and turn off modules that the declaration does not name.** If the
declaration names one VLAN, DO deletes the others in Common. If it has a `Provision`
class, DO turns off each module that the class leaves out. Check mode names the VLANs,
self IPs, routes, tunnels and modules that DO would delete or change.
For other classes, such as trunks, it says that a delete is possible. It gives only the
number of SNMP communities, because DO uses the community string as the name. If somebody
replaces one community with another after the check, their number stays the same and the
deployment does not notice.

Name each object and module that must stay, with its present values, also if check mode
does not name it. The `declaration` option of the module has the details.

A deployment needs two things: `accept_irreversible: true`, and `accepted_effects` with
the digest of the effects that you accept.

1. Run the task in check mode. It gives each effect as a warning, and the digest as
   `irreversible_digest`.
2. Read the effects, and put the digest in `accepted_effects`.

Without the right digest, the task fails, names the effects and sends nothing. One
digest fits each device that has the same effects.

**From an earlier build.** Two things apply to a build with an SDK before `ef88c8e6`:

- Finish each open DO run before you update, with the same task. The library refuses an
  older draft, and the task must preview it again.
- The journal and the task output of such a build can have the SNMP community strings of the
  device in plain text. If you used DO with it, change each community string of that device.
  A new build does not remove the strings from the old files.

## Management DNS and NTP

The onboarding module takes `engine: dns` with `name_servers` or `search`, and
`engine: ntp` with `servers`. Check mode shows the ordered lists the task would
change. Empty lists clear the corresponding setting. A change to name resolution
or time sources requires `accept_irreversible: true`.

## Software image installation

The onboarding module previews installation into an inactive boot volume.
Set `engine: software`, `image` to an ISO that is already staged on the device,
`image_sha256` to the reviewed SHA-256, and `volume` to the inactive location.
Keep the same inputs and journal when recovering the operation. Live submission
requires a capability record for the exact device build. Booting the target volume is
a separate operation.

## Device extension packages

Use the onboarding module with `engine: extension` and an exact RPM identity
without its `.rpm` suffix.

```yaml
# The RPM file must already be in the downloads folder of the device.
- name: Install the staged worker extension
  bitwisecook.bigip_control.onboarding:
    provider: "{{ bigip }}"
    # This engine installs, upgrades or removes an extension package.
    engine: extension
    package_action: install
    # Give the full name of the package, without `.rpm`.
    package_name: example-worker-1.2.0-0001.noarch
    # The library cannot undo the installation. This line accepts that.
    accept_irreversible: true
```

Install reads the staged RPM from the device's REST downloads directory.
Set `package_sha256` to the expected SHA-256 of the staged RPM for install or
upgrade. The device reads the digest again before the package task is sent.
Upgrade and uninstall require a complete iApps LX catalogue with no workload
instances while package ownership of blocks is unresolved.
Use `package_action: uninstall` to remove the exact installed identity.
To upgrade, set `package_action: upgrade`, set `package_from` to the reviewed
installed identity and set `package_name` to the staged replacement. Both
identities must share the RPM name and architecture. Check mode queries the
installed inventory and shows the device-wide effect.

## Native workload stages

Use `workload_stage` to apply one native document across an ordered set of
BIG-IP management authorities. A stage shares a durable journal with the
tasks that manage its devices. Its release and stage names identify an
immutable request once the journal records it.

```yaml
# This task applies one workload to two devices, as one stage.
- name: Deploy checkout to the edge authorities
  bitwisecook.bigip_control.workload_stage:
    # The release and the stage name this change. Use a new name for a new change.
    release: "{{ checkout_release }}"
    stage: edge
    document: "{{ checkout_workload }}"
    # The document names two roles. This line gives each role a device.
    placement: {primary: east-a, secondary: west-a}
    # Give the management address and the account of each device.
    peers: "{{ checkout_management_endpoints }}"
    # If the run stops, the same task continues from this journal.
    journal: "{{ bigip_journal }}"
```

Each peer supplies `authority`, `server`, `user` and `password`. Their list order
sets the switch order. Check mode previews a new stage or reads its journal
status. Repeat an interrupted apply with the same inputs to recover only that
stage. A changed document, peer order, management endpoint or policy needs a
new release or stage when it changes the bound intent.

For a manual ConfigSync group, set `policy: hold` and add a `config_sync`
entry with `writer`, `group`, `peers`, `expected`, and
`accept_receiving_save: true`. `peers` inside the entry maps each authority
to its full CM device name. The top-level `peers` list supplies the verified
management endpoints for the writer and every receiver. Place the document
roles on the writer. For a sync-failover group, also set `traffic_group`.
Check mode returns the verified prior revision and peer evidence. Repeating
the same stage after an uncertain push recovers from group readback.

## Declarative API workloads

Use the workload module with an explicit owner and a JSON declaration. The
declaration supplies the application path from its partition and name.

```yaml
# This task sends one application document to the Declarative API of the device.
- name: Deploy the shop application
  bitwisecook.bigip_control.workload:
    provider: "{{ bigip }}"
    # This engine uses the Declarative API.
    engine: declared
    # Only a task with the same owner can change this application later.
    owner: payments
    # The document gives the partition and the name of the application.
    document: "{{ lookup('file', 'shop.json') }}"
```

Check mode previews creation or replacement. Supply documents without protected
inputs. To retire an application, replace `document` with
`retire_application: /P/shop` and keep its existing owner. Review the check-mode
preview and set `accept_irreversible: true` to apply the retirement.

## Classic iApp workloads

Use the workload module with `engine: iapp` and the exact installed template
generation. The protected parameters can come from Ansible Vault.

```yaml
# This task makes one iApp service from a template that is on the device.
- name: Create the shop iApp
  bitwisecook.bigip_control.workload:
    provider: "{{ bigip }}"
    engine: iapp
    # Only a task with the same owner can change this service later.
    owner: payments
    # The library cannot undo each effect of the template. This line accepts that.
    accept_irreversible: true
    iapp:
      name: /Common/shop
      template: /Common/web
      # The task stops if the template is not at the generation that you reviewed.
      generation: 5
      # Change this name when you change the parameters.
      parameters_version: r1
      # The parameters can have secrets. Thus they come from Ansible Vault.
      parameters: "{{ vault_shop_parameters }}"
```

Check mode previews the known service footprint without resolving parameters.
The parameters have the keys `variables`, `tables` and `lists`, as in iControl
REST, and each one is a list of entries with a `name`:
`{variables: [{name: net__port, value: "443"}]}`. BIG-IP accepts a service only
in the partition of its template, or with a template in `/Common`.
To reconfigure an existing service, set `iapp.action: reconfigure` and supply
the reviewed template and new versioned parameters. To retire an existing service, give `iapp: {action: retire, name: /P/shop}`
with the owner and `accept_irreversible: true`. Check mode shows the service and
its folder. Classic iApp writes require live capability records.

## iApps LX workload lifecycle

Use the workload module with `engine: iapps_lx` to plan a lifecycle action
for an existing block.

```yaml
# This task activates a block that exists and is not active.
- name: Activate the shop block
  bitwisecook.bigip_control.workload:
    provider: "{{ bigip }}"
    engine: iapps_lx
    owner: payments
    # The library cannot undo the work of the block. This line accepts that.
    accept_irreversible: true
    iapps_lx:
      # This is the ID of the block on the device.
      block_id: 9ec8ded9-3d05-4822-92df-ae6b104a1854
      # The other actions are `deactivate` and `delete`.
      action: activate
```

The actions are `activate`, `deactivate`, and `delete`. Deactivation must be
confirmed by readback before deletion. A write requires a qualified
capability for its lifecycle action.

To create an unbound block, set `action: create` and supply the
reviewed template and its protected inputs.

```yaml
# This task makes a new block from an iApps LX template.
- name: Create the shop block
  bitwisecook.bigip_control.workload:
    provider: "{{ bigip }}"
    engine: iapps_lx
    owner: payments
    accept_irreversible: true
    iapps_lx:
      action: create
      creation:
        # This is the name of the new block.
        name: shop
        # The task stops if the template is not at the generation that you reviewed.
        template_id: 91f50c46-cbc2-45cc-a086-e9ef9383eb3e
        generation: 6
        # Change this name when you change the inputs.
        inputs_version: r1
        # The inputs can have secrets. Thus they come from Ansible Vault.
        inputs: "{{ vault_shop_lx_inputs }}"
  # The result has the ID of the new block.
  register: shop_creation
```

Supply inputs as a mapping from the reviewed template's input IDs to
values. A confirmed creation returns the device-assigned UUID as the
absolute name in the audit key.

Use `action: update_inputs` to replace the inputs of an existing block.
Supply `block_id` and an `input_update` mapping with `inputs_version` and
`inputs`. The input map must include every input ID. A bound workload can
restart during its update. Use a new immutable version when inputs change.

## WAF policies on a pair

**Known limit:** the library refuses to change a WAF policy that serves traffic if a device
group of the pair has `asm-sync` enabled. The preview and check mode then have the error
`bigip.copy.synchronised`, or `bigip.copy.sync-unread` if the library cannot read the setting.

The library changes such a policy through a copy. With `asm-sync` enabled, BIG-IP later
replaces the copy on the second unit with a new policy, which can block requests that your
policy permits. Keep `asm-sync` disabled for as long as traffic uses a copy.
`asm-sync` is disabled by default. This command shows the value for each device group:

```text
# This command only reads. It shows `asm-sync` for each device group.
tmsh list cm device-group asm-sync
```

With `asm-sync` disabled, the lab changed the policy on both units with one workload
stage, and each unit served the new policy after a failover.

## Copies that take the place of a policy

A change of a WAF policy or an Access policy that serves traffic can go through a copy. The
library copies the policy, changes the copy, and gives it the traffic in one step. The copy has
the name of the original and a suffix, such as `/Common/shop_g0123456789ab`. The original stays
on the device without a change.

With the original name in your files:

- The same task again changes nothing, because the library compares it with the copy.
- An LTM policy rule or a virtual server that names the original keeps the copy. The task warns
  with `bigip.copy.kept` if the library made that choice.
- If you remove the Access profile from the `profiles` of a virtual server, the copy is removed from it.
- The next change of the policy fails with `bigip.copy.superseded`, and the error names the copy. Give the task
  the name of the copy, and the change goes to the policy that traffic uses.

A task with `state: absent` for an original that has a copy fails, and the error names the copy. A delete of
the original would leave the copy in use. First take the copy out of each virtual server and LTM
policy that names it, and delete the copy.

## External data groups

BIG-IP takes the file of an external data group only when it creates the group. The
library refuses a task that gives an existing group another file. Use three tasks:

1. Create a group with a new name and the new file.
2. Change the iRule to the new name.
3. Delete the old group.

Do not delete a group and create it again under the same name while an iRule uses it.
The new file must be on the device before the first task. The present library has no
capability record for external data groups, so it refuses the first and the last task.

## Entries of an object

A list such as the `members` of a pool names the entries that the task changes.
Each entry has a `state`. With `present`, the default, a missing entry is added,
and an entry that is there gets the values of the task. With `absent`, the entry
is deleted. An entry that the task does not list does not change. Thus an empty list, such as
`members: []`, changes no entry, and the task gives a warning.

The name of an entry in `urls` or `websocket_urls` of a WAF policy starts with the protocol, such as
`http:/index.html` or `wss:/chat`. The task fails before the first write if it does not.

```yaml
# This task changes one member and deletes one. Each other member stays as it is.
- bitwisecook.bigip_control.ltm_pool:
    name: /Common/web
    members:
      # This member gets the ratio 5. If it is not there, the task adds it.
      - {name: "/Common/web1:80", ratio: 5}
      # This member is deleted.
      - {name: "/Common/web2:80", state: absent}
    provider: "{{ bigip }}"
```

The device also has a field `state` on a pool member, to force it offline. The
module has no option for it, because the library cannot read it back. The option
`session` with `user-disabled` stops new sessions to a member.

The library refuses to delete an object that it cannot restore, such as a client SSL
profile with its own certificate. Set `accept_irreversible: true` on the task to accept
that. It can restore a pool with its members and a virtual server with its profiles.

Give the port of a new pool member as a number. The library refuses a name that BIG-IP
would write in another form, and its message has the name to use. The same holds for the
address of a data group record in a workload document: give its prefix length.

**Older SDK revisions reset settings of pool members.** With an SDK up to `449e3626`,
a change of an existing pool member over REST reset `description`, `priorityGroup`,
`connectionLimit` and the own monitor of every member in the pool, and the task reported
success. The SDK revision of this repository changes only the member that you name.

If you used an older build, compare the members of each pool that it changed with an
archive from before that change. The journal does not have the lost values. The file
`docs/design/errors.md` of the SDK says how to find such a run.

For a kind whose entries no device check has qualified, the library refuses the task
and sends nothing.

## Secrets of an object

A secret option, such as the `passphrase` of a client SSL profile or of one of
its certificate entries, needs `secret_version`:

```yaml
# This task gives a client SSL profile a certificate and its key.
- bitwisecook.bigip_control.ltm_profile_client_ssl:
    name: /Shop/web
    cert_key_chain:
      - name: rsa
        # The certificate and the key must already be on the device.
        cert: /Shop/web.crt
        key: /Shop/web.key
        # Keep the passphrase of the key in Ansible Vault.
        passphrase: "{{ web_key_passphrase }}"
    # The library cannot read a passphrase back. Change this name to send a new one.
    secret_version: "2026-07"
    # The library cannot give an earlier passphrase back. This line accepts that.
    accept_irreversible: true
```

BIG-IP never shows a secret, so the module cannot compare it. Change
`secret_version` when you change the secret. The module sends the secret again
for a new version, and also when the journal does not show that the device got
this version. The preview, the result and the journal have the version and never
the secret. A change of a secret has no inverse, so it needs
`accept_irreversible`.

No device check has qualified a passphrase yet, so the library refuses this example for now.
Without `passphrase`, the library permits it.

No module shows a secret that is on the device. `facts` gives such a field without its value.
`rest_read` and `tmsh_read` put the text `(hidden)` in place of the value. They find the field
by its name, so they cannot hide a secret in free text, such as a description or an iRule.

**Files of earlier SDK versions:** before SDK v4 the library did not know that some fields are
secrets, such as SNMP communities, bind passwords, and access and API keys. Thus a journal,
a log or a saved preview of an earlier version can have their values. Protect or
delete these files. If other people could read them, change the secrets on the device.

## DNS objects

DNS servers, DNS pools and wide IPs have no module of their own. Create them,
with their plain fields, in a native document of the workload module:

```yaml
document: |
  # This is the version of the document format.
  version: 1
  application: checkout-dns
  # Only a workload with the same owner can change these objects later.
  owner: payments
  components:
    # The pool has the addresses for the answers.
    answers:
      kind: gtm/pool/a
      # The placement of the task gives this role a device.
      role: dns
      name: /Common/checkout
      # A client can keep an answer for 30 seconds.
      spec: {ttl: 30}
    # The wide IP is the name that clients ask for.
    site:
      kind: gtm/wideip/a
      role: dns
      name: /Common/www.example.com
      spec: {description: Checkout}
```

Give the role a place on the task: `placement: {dns: device}`.

A document does not yet hold the entries of these objects: the virtual servers
of a DNS server, the members of a DNS pool and the pools of a wide IP. Use the
`object` module for them. Its `parts` add or change entries, and its
`absent_parts` delete them.

```yaml
# This task moves a wide IP from one pool to another.
- bitwisecook.bigip_control.object:
    kind: gtm/wideip/a
    name: /Common/www.example.com
    # The wide IP gets this pool.
    parts:
      gtm/wideip/a/pools:
        - name: /Common/checkout
    # The wide IP loses this pool. The pool itself stays on the device.
    absent_parts:
      gtm/wideip/a/pools: [/Common/old]
    provider: "{{ bigip }}"
```

## Python library

The modules need the `bigip_control` package on the host that runs them, with
Python 3.11 or later. `sdk.rev` is the revision of bigip-control-rs that this
collection is tested with. Build its wheel, then install it:

```bash
# Get the SDK revision that `sdk.rev` names.
tools/sdk.sh fetch
# Build the Python wheel from that revision.
tools/sdk.sh build
# Install the wheel for the Python that Ansible uses.
python3 -m pip install build/release/*.whl
```

`BIGIP_CONTROL_SDK` names the SDK checkout, if it is not `../bigip-control-rs`.

## Tests

```bash
# Run the unit tests and the playbooks. They need no device.
tests/run-playbook.sh
```

`ANSIBLE_PYTHON` names the Python that runs the modules, if it is not `python3`.
`BIGIP_CONTROL_PYTHON` is the folder of the package, when it is not installed.
The previews and the recovery of unqualified writes need the [synthetic capabilities](tests/fixtures/capability/README.md).

```bash
# Make the generated files again and compare them with the files here.
BIGIP_CONTROL_GENERATE=../bigip-control-rs/target/debug/bigip-control-generate tests/check-generated.sh
```

## Package

`tools/package.sh` makes the Galaxy archive in `dist/`. It publishes nothing.
