"""Load protocol.py directly so tests don't need Home Assistant installed."""

import importlib.util
import pathlib
import sys

_PATH = (
    pathlib.Path(__file__).parent.parent
    / "custom_components"
    / "linknlink_local"
    / "protocol.py"
)
_spec = importlib.util.spec_from_file_location("llk_protocol", _PATH)
protocol = importlib.util.module_from_spec(_spec)
sys.modules["llk_protocol"] = protocol
_spec.loader.exec_module(protocol)

try:  # Under the HA test harness, real (loopback) UDP sockets are blocked by default.
    import pytest_socket  # noqa: F401
    import pytest

    @pytest.fixture(autouse=True)
    def _allow_udp(socket_enabled):
        yield
except ImportError:
    pass
