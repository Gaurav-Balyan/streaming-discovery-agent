import os

# Phase 7c: the a2a SDK traces dozens of its own internals per request (event queues, dispatchers). Our spans say
# what happened; theirs would bury them. Read by the SDK at import, so it is set here, before any a2a import.
# Set OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=true to see them anyway.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
