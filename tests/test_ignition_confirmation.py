"""Test ignition confirmation against Home Assistant with no network access."""

import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from custom_components.niu import switch
from custom_components.niu.api import NiuConnectionError, NiuRateLimitError
from custom_components.niu.coordinator import NiuDataCoordinator


class IgnitionConfirmationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.motor = {"isAccOn": True}
        self.coordinator = SimpleNamespace(
            region="cn",
            sn="mock-vehicle",
            async_set_ignition=AsyncMock(),
            async_refresh_motor=AsyncMock(return_value=True),
            get_motor_data=self.motor.get,
        )
        self.entity = switch.NiuIgnitionSwitch(self.coordinator, "mock-vehicle", 0)
        self.entity.hass = SimpleNamespace(
            async_create_task=lambda coro, name: asyncio.create_task(coro, name=name)
        )
        self.now = 100
        self.sleep = AsyncMock(side_effect=self.advance_clock)
        self.enterContext(
            patch.object(
                switch,
                "asyncio",
                SimpleNamespace(
                    get_running_loop=lambda: SimpleNamespace(time=lambda: self.now),
                    sleep=self.sleep,
                    gather=asyncio.gather,
                ),
            )
        )

    async def advance_clock(self, delay):
        self.now += delay

    def test_state_types(self):
        for value, expected in (
            (True, True), (False, False), (1, True), (0, False),
            ("1", True), ("0", False), (None, None), ("false", None),
            ("true", None), (2, None), (0.0, None), ([], None),
        ):
            with self.subTest(value=value):
                self.motor["isAccOn"] = value
                self.assertIs(self.entity.is_on, expected)
        del self.motor["isAccOn"]
        self.assertIsNone(self.entity.is_on)

    async def test_delayed_confirmation_and_service_return(self):
        samples = iter((1, 1, False))

        async def refresh(_sn):
            self.motor["isAccOn"] = next(samples)
            return True

        self.coordinator.async_refresh_motor.side_effect = refresh
        await self.entity.async_turn_off()
        self.coordinator.async_refresh_motor.assert_not_awaited()
        self.assertIs(self.entity.is_on, True)
        await self.entity._confirmation_task
        self.assertIs(self.entity.is_on, False)
        self.assertEqual(self.coordinator.async_refresh_motor.await_count, 3)
        self.assertEqual([call.args[0] for call in self.sleep.await_args_list], [2, 3, 5])

    async def test_timeout_preserves_reported_state(self):
        await self.entity.async_turn_off()
        await self.entity._confirmation_task
        self.assertEqual(self.coordinator.async_refresh_motor.await_count, 6)
        self.assertEqual(self.now, 160)
        self.assertIs(self.entity.is_on, True)

    async def test_failed_read_cannot_confirm_using_cached_state(self):
        self.coordinator.async_refresh_motor.side_effect = [NiuConnectionError(), True]
        await self.entity.async_turn_on()
        await self.entity._confirmation_task
        self.assertEqual(self.coordinator.async_refresh_motor.await_count, 2)

    async def test_rate_limit_stops_confirmation(self):
        self.coordinator.async_refresh_motor.side_effect = NiuRateLimitError()
        await self.entity.async_turn_off()
        await self.entity._confirmation_task
        self.coordinator.async_refresh_motor.assert_awaited_once_with("mock-vehicle")
        self.assertIs(self.entity.is_on, True)

    async def test_new_command_cancels_sleeping_confirmation(self):
        polling = asyncio.Event()

        async def wait(delay):
            polling.set()
            await asyncio.Future()

        self.sleep.side_effect = wait
        await self.entity.async_turn_off()
        previous = self.entity._confirmation_task
        await polling.wait()
        self.sleep.side_effect = self.advance_clock
        await self.entity.async_turn_on()
        await self.entity._confirmation_task
        self.assertTrue(previous.cancelled())
        self.coordinator.async_refresh_motor.assert_awaited_once_with("mock-vehicle")
        self.assertEqual(
            [call.args[-1] for call in self.coordinator.async_set_ignition.await_args_list],
            [False, True],
        )

    async def test_overlapping_commands_only_confirm_latest(self):
        first_started = asyncio.Event()
        first_completed = asyncio.Event()

        async def send(_sn, target):
            if not target:
                first_started.set()
            await first_completed.wait()

        self.coordinator.async_set_ignition.side_effect = send
        first = asyncio.create_task(self.entity.async_turn_off())
        await first_started.wait()
        second = asyncio.create_task(self.entity.async_turn_on())
        await asyncio.sleep(0)
        first_completed.set()
        await asyncio.gather(first, second)
        await self.entity._confirmation_task
        self.coordinator.async_refresh_motor.assert_awaited_once_with("mock-vehicle")

    async def test_unload_cancels_confirmation(self):
        await self.entity.async_turn_off()
        task = self.entity._confirmation_task
        with patch.object(switch.CoordinatorEntity, "async_will_remove_from_hass", AsyncMock()):
            await self.entity.async_will_remove_from_hass()
        self.assertTrue(task.cancelled())
        self.coordinator.async_refresh_motor.assert_not_awaited()


class MotorRefreshTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.job = asyncio.get_running_loop().create_future()
        self.coordinator = NiuDataCoordinator.__new__(NiuDataCoordinator)
        self.coordinator._api_lock = asyncio.Lock()
        self.coordinator.sn = "mock-vehicle"
        self.coordinator.token = "mock-token"
        self.coordinator.api = SimpleNamespace(get_motor_info=Mock())
        self.coordinator.hass = SimpleNamespace(async_add_executor_job=Mock(return_value=self.job))
        self.old_motor = {"data": {"isAccOn": True}}
        self.battery = {"data": {}}
        self.coordinator._data_moto = self.old_motor
        self.coordinator.data = {"motor": self.old_motor, "battery": self.battery}
        self.coordinator.last_update_success = False
        self.listener = Mock()
        self.coordinator._listeners = {1: (self.listener, None)}

    async def test_motor_refresh_publishes_only_motor_and_keeps_refresh_status(self):
        new_motor = {"data": {"isAccOn": False}}
        self.job.set_result(new_motor)
        self.assertTrue(await self.coordinator.async_refresh_motor("mock-vehicle"))
        self.assertIs(self.coordinator.get_motor_data("isAccOn"), False)
        self.assertIs(self.coordinator.data["motor"], new_motor)
        self.assertIs(self.coordinator.data["battery"], self.battery)
        self.assertFalse(self.coordinator.last_update_success)
        self.coordinator.hass.async_add_executor_job.assert_called_once_with(
            self.coordinator.api.get_motor_info, "mock-vehicle", "mock-token"
        )
        self.listener.assert_called_once_with()

    async def test_cancelled_read_holds_lock_until_executor_finishes(self):
        refresh = asyncio.create_task(self.coordinator.async_refresh_motor("mock-vehicle"))
        await asyncio.sleep(0)
        refresh.cancel()
        await asyncio.sleep(0)
        self.assertTrue(self.coordinator._api_lock.locked())
        self.job.set_result({"data": {"isAccOn": False}})
        with self.assertRaises(asyncio.CancelledError):
            await refresh
        self.assertFalse(self.coordinator._api_lock.locked())
        self.assertIs(self.coordinator.data["motor"], self.old_motor)
        self.listener.assert_not_called()

    async def test_vehicle_mismatch_skips_read(self):
        self.assertFalse(await self.coordinator.async_refresh_motor("other-vehicle"))
        self.coordinator.hass.async_add_executor_job.assert_not_called()
