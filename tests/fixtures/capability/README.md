# Synthetic capabilities

Two tests lose the reply of a write and recover it: an iApps LX activation and a
ConfigSync push. The library refuses both writes, because no device check has
qualified them. `tools/sdk.sh fixture` builds a wheel with a synthetic
capability for each, for the builds that the fixture devices report. Set
`BIGIP_LX_FIXTURE_CAPABILITY=1` and `BIGIP_CONFIG_SYNC_FIXTURE_CAPABILITY=1`
with that wheel. Never install it for a real device.
