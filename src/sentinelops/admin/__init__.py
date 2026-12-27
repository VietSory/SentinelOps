"""Admin service configuration modules.

Keep package initialization free of HTTP framework imports so standalone
modules (such as registry, telemetry, and evaluation) do not pull in FastAPI.
"""
