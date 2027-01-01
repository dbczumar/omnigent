"""Child-run probe for test_pytest_reads_key_from_fd_under_default_capture.

The file name does not match ``test_*.py``, so directory collection never runs it.
The parent test names it explicitly, in a fresh pytest process that receives the key on fd 3.
"""

from __future__ import annotations

import pytest

from tests.e2e.omni_v2._key_relay import ModelKey

PROBE_KEY = "sk-probe-" + "y" * 24
PROBE_NODE_ID = f"{__file__}::test_fd_key_probe"


def test_fd_key_probe(request: pytest.FixtureRequest, _live_key: ModelKey | None) -> None:
    assert request.config.getoption("capture") == "fd"
    assert _live_key is not None
    assert _live_key.reveal() == PROBE_KEY
