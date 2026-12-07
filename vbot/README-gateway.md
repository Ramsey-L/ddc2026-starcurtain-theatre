# VBot command gateway

Authenticated HTTP/JSON task service for VBOT foot_quadruped V1.7.0-6.
Generated from the official application template; runtime code is in health_monitor/.
The default CLI prints a preview. --execute starts the device server.

Build/test inside the existing official dev container:

```bash
bazel build //:main
bazel test //:gateway_test
python3 -m unittest test_sdk
bazel run //:main
```

Package with the matching V1.7 reference tools/package_app.py and pinned SDK assets.
Verify the complete package before deployment. On the robot, extract application.tar.gz,
create a dedicated venv and install its four wheels offline. Run as vbot with
ZENOH_SESSION_CONFIG_URI=/opt/vita/aorta/edu/edu_session.json5 and PYTHONPATH unset.

```bash
.venv/bin/python -m health_monitor.main --execute --host 0.0.0.0 --port 9000
```

State and private token: /userdata/vbot/command-server-state/.
Protocol and board handoff: INTEGRATION.zh-CN.md.
The service persists request IDs/results, bounds its queue and serializes shared actuator resources.
Telemetry uses latest-value slots while execution reports remain bounded and correlated by request ID.
Unknown outcomes halt subsequent real tasks for operator review; direct operations are never retried automatically.
Cancelling a task skips pending nodes and cancels active RCP goals; a submitted direct posture operation is observed to its bounded result.

Recorded startup commands belong to deployment metadata; boot autostart is managed separately.
