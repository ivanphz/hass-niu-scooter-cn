"""Exercise the seat release through a mocked HTTP request."""

from asyncio import Lock
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from homeassistant.exceptions import HomeAssistantError

from custom_components.niu.api import NiuAPI, NiuAuthError
from custom_components.niu.button import NiuCushionButton
from custom_components.niu.coordinator import NiuDataCoordinator


class CushionButtonTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = NiuAPI("mock-user", "mock-password", region="cn")
        self.addCleanup(self.api.close)
        self.api._request = Mock(return_value={})

        async def run_job(func, *args):
            self.assertTrue(self.coordinator._api_lock.locked())
            return func(*args)

        self.coordinator = object.__new__(NiuDataCoordinator)
        self.coordinator.hass = SimpleNamespace(async_add_executor_job=run_job)
        self.coordinator.api = self.api
        self.coordinator.region = "cn"
        self.coordinator.sn = "mock-sn"
        self.coordinator.token = "mock-token"
        self.coordinator._ensure_session = AsyncMock()
        self.button = NiuCushionButton(self.coordinator, "mock-sn", 0)
        self.coordinator._api_lock = Lock()

    async def test_press(self):
        await self.button.async_press()
        self.assertEqual(self.button.unique_id, "mock-sn_cushion_lock")
        self.coordinator._ensure_session.assert_awaited_once()
        self.api._request.assert_called_once_with(
            "POST",
            self.api.api_base_url + "/v5/cmd/creat",
            token="mock-token",
            ua=self.api._ua_full,
            json={"sn": "mock-sn", "type": "cushion_lock_on"},
            allow_redirects=False,
        )

    async def test_mismatched_vehicle(self):
        self.coordinator.sn = "another-sn"
        with self.assertRaises(HomeAssistantError):
            await self.button.async_press()
        self.api._request.assert_not_called()

    async def test_auth_failure(self):
        self.api._request.side_effect = NiuAuthError("mock auth failure")
        with self.assertRaises(HomeAssistantError):
            await self.button.async_press()
        self.assertIsNone(self.coordinator.token)

    async def test_ignition_commands(self):
        for state, command in ((True, "acc_on"), (False, "acc_off")):
            await self.coordinator.async_set_ignition("mock-sn", state)
            self.assertEqual(self.api._request.call_args.kwargs["json"]["type"], command)
