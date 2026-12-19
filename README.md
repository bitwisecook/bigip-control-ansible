# bitwisecook.bigip_control

An Ansible collection for BIG-IP, on the Python binding of
[bigip-control](https://github.com/bitwisecook/bigip-control-rs).

- `facts` reads the objects of a kind, or one object.
- `object` manages one object of any kind that the library manages, with the field names of
  the catalogue.
- A module for each kind that the library manages, such as `ltm_pool`, has typed options. The
  generator of bigip-control writes these modules from the catalogue. Do not edit them.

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

## Example

```yaml
- hosts: localhost
  gather_facts: false
  vars:
    bigip:
      server: bigip.example.net
      user: "{{ bigip_user }}"
      password: "{{ bigip_password }}"
      journal: /var/lib/bigip-control/journal
  tasks:
    - name: Set the ratio of a pool member
      bitwisecook.bigip_control.ltm_pool:
        name: /Common/web
        members:
          - name: /Common/web1:80
            ratio: 5
        provider: "{{ bigip }}"
```

## Tests

```bash
BIGIP_CONTROL_PYTHON=../bigip-control-rs/bindings/python/python tests/run-playbook.sh
```

```bash
BIGIP_CONTROL_GENERATE=../bigip-control-rs/target/debug/bigip-control-generate tests/check-generated.sh
```

`ANSIBLE_PYTHON` names the Python that runs the modules, if it is not `python3`.
