# Synthetic capabilities

The library refuses a write that no device check has qualified, already at the
preview. `tools/sdk.sh fixture` builds a wheel with a synthetic capability for
each write of these tests, for the builds that the fixture devices report. With
that wheel, set `BIGIP_FIXTURE_CAPABILITY=1`. The tests then check the previews,
an iApps LX activation and a ConfigSync push that lose their reply. With the
wheel of a release, the same tests check that the library refuses the write and
sends nothing. Never install the fixture wheel for a real device.
