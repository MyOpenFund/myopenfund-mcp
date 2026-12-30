import os

# First statement, before any import that could load the ONNX runtime (qdrant_client loads it through
# fastembed): the tests never send the runtime's usage events nor leave its device id under $HOME.
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")

import pytest


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True, scope="session")
def _data_home(tmp_path_factory):
    """A server creates its backtest folder at start: not in the home of whoever runs the tests."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))
        yield
