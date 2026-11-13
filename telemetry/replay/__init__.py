"""UDP replay and automated-test package.

The frozen types, file format and safety checks live in
``telemetry.replay.contract``. Recorders, assertion plugins, the harness and
the CLI import that module and do not change it.
"""
