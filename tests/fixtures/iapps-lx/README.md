# Synthetic iApps LX activation capability

Build the Python package with `BIGIP_PRIVATE_CATALOGUE` set to this directory.
Run the Ansible fixture suite with that package selected by `BIGIP_CONTROL_PYTHON`
and `BIGIP_LX_FIXTURE_CAPABILITY=1`. The capability uses the synthetic build
`0.0.987` reported by the fixture exchange.
