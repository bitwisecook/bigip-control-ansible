# Python SDK changes to make

This list is for the change to the Python SDK after chunk 5 of the bigip-control-rs plan. It was made against bigip-control-rs `ac97e477`. The collection is not changed yet.

At that revision, the unit tests and the four playbooks pass. The collection imports none of the retired names: `transport.SSH`, `transport.TMSH`, `transport.IControlRest`, `transport.SCF`, `transport.UCS` and `transport.QKView`.

## Must change

| Where | Now | Change |
| --- | --- | --- |
| `plugins/modules/tmsh_read.py`, `read` | `tmsh.read(exchange, query)` gives a raw `Exchange` to the module function. | Give it a `TmshDriver` over `Connection.shell_over_rest(Connection.exchange(exchange))`. If chunk 5 moves the read to a method, as Go and Tcl have it, call `TmshDriver.read(query)`. |
| `tests/unit/test_host.py`, `test_a_tmsh_read_gives_the_text_and_the_objects` | Replaces `tmsh.read` with a mock, so no test makes the connected read. | Use an exchange with a shell reply. |
| `plugins/module_utils/_catalogue.py` | An earlier catalogue digest. | Generate again. |
| `plugins/modules/cli_script.py`, `gtm_rule.py`, `ltm_rule.py` | The `definition` option writes the field `definition`. The catalogue now has it as `code`. | Generate again. The name of the option does not change. |

Generate with `bigip-control-generate ansible <this folder>`. Do not edit these files. Until then `tests/check-generated.sh` fails, and so does the CI job that runs it.

## Check when chunk 5 lands

| Where | Call | Reason |
| --- | --- | --- |
| `plugins/modules/rest_read.py` | `driver.rest.request_target`, then the exchange of the collection sends the GET. | No connected SDK call. A native REST read would also check that the same member and build answered. |
| `plugins/module_utils/host.py`, `tests/fixture_driver.py`, `tests/config_sync_fixture.py`, `tests/lab/drop_driver.py` and the unit tests | `transport.Exchange`, `Request` and `Response` | The carrier of each module. The shared exchange contract must stay public. |
| `tests/fixture_driver.py`, `tests/unit/test_host.py` | `transport.fixture.FixtureDevice` and `Connection.fixture` | Tests only. |

## No change expected

These calls already use the layered API:

- `host.py`: `Adaptor.open`, `Adaptor.device`, `Adaptor.run`, `Adaptor.run_for_request`, `Connection.exchange`, `with_authority`, `with_account`, `shell_over_rest`, `Providers.journal`, `secrets`, `Device.key`, `load`, `transaction` and `restore`
- `facts.py` and `adopt.py`: `Device.load`, `claims`, `adopt` and `relinquish`
- `onboarding.py`: `provisioning`, `onboarding`, `software_install`, `extension_package`, `extension_upgrade`, `network_baseline` and `first_contact_password`
- `workload.py`: `workload`, `declared_workload`, `declared_retirement`, `iapp_creation`, `iapp_reconfiguration`, `iapp_retirement`, `iapps_lx_creation`, `iapps_lx_input_update` and `iapps_lx_lifecycle`
- `license_status.py` and `config_sync_group.py`: `Device.license_status` and `config_sync_group`
- `config_sync.py`: `Estate.preview_config_sync`, `apply_config_sync` and `config_sync_status`
- `workload_stage.py`: `Estate.transaction`, `Stage`, and the calls of the stage transaction. Its unit test also uses `Estate.status`.
