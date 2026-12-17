import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from testbench_defect_service.exceptions import SyncHookError, handle_sync_hook_error
from testbench_defect_service.models.defects import Protocol, ProtocolCode


@pytest.mark.unit
class TestSyncHookErrorResponse:
    """TestBench's connector skips the sync on any non-2xx answer to `sync/before`."""

    @staticmethod
    def _failed_hook() -> SyncHookError:
        protocol = Protocol()
        protocol.add_general_error(
            protocol_code=ProtocolCode.PUBLISH_ERROR,
            message="Presync hook 'export.bat' failed with return code 1.",
        )
        return SyncHookError("Presync hook 'export.bat' failed with return code 1.", protocol)

    def test_a_failed_hook_answers_424_with_its_protocol(self) -> None:
        error_handler = MagicMock()
        request = SimpleNamespace(app=SimpleNamespace(error_handler=error_handler))
        exception = self._failed_hook()

        response = asyncio.run(handle_sync_hook_error(request, exception))  # type: ignore[arg-type]

        assert response.status == 424
        body = json.loads(response.body)
        assert body["status"] == 424
        assert "return code 1" in body["message"]
        assert body["protocol"]["generalErrors"][0]["message"] == exception.message
        error_handler.log.assert_called_once_with(request, exception)

    def test_the_error_is_a_424_even_without_the_handler(self) -> None:
        assert self._failed_hook().status_code == 424
