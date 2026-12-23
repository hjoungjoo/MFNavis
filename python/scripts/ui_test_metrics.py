"""Live diagnostics for the nox UI sweep, including fixture setup and teardown."""

import resource
import sys
import time

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item):
    # Emit the test ID before setup so a runner shutdown leaves a useful log.
    print(f"\n[ui] start {item.name}", flush=True)
    start = time.monotonic()
    cpu = time.process_time()
    yield
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    mib = peak / (1024**2 if sys.platform == "darwin" else 1024)
    print(
        f" [ui] wall={time.monotonic() - start:.3f}s "
        f"cpu={time.process_time() - cpu:.3f}s peak_rss={mib:.1f}MiB",
        flush=True,
    )
