import io
import json
from unittest.mock import patch

import pytest

from headroom_pii.healthcheck import main


class Response(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


@pytest.mark.parametrize("native_ready,pii_ready", [(True, True), (False, True), (True, False)])
def test_healthcheck_requires_native_and_pii_readiness(native_ready, pii_ready):
    responses = [Response({"ready": native_ready}), Response({"pii_installed": pii_ready})]
    with patch("urllib.request.urlopen", side_effect=responses) as open_request:
        if native_ready and pii_ready:
            main()
        else:
            with pytest.raises(SystemExit) as exit_info:
                main()
            assert exit_info.value.code == 1
    paths = [call.args[0].selector for call in open_request.call_args_list]
    assert paths == (["/readyz", "/pii/ready"] if native_ready else ["/readyz"])


def test_healthcheck_handles_unavailable_dependency():
    with patch("urllib.request.urlopen", side_effect=OSError("unavailable")):
        with pytest.raises(SystemExit) as exit_info:
            main()
    assert exit_info.value.code == 1
