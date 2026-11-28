"""Dev-only check of the GPIO input + LED against gpiozero's mock pins.

Run on any machine (no Pi hardware needed):

    uv run --extra pi python -m huckdeck.dev_mocktest

Simulates button presses by driving the mock pins low and asserts the
dispatcher receives the right events; exercises every StatusLed state.
"""

from __future__ import annotations

import asyncio
import os
import signal
from datetime import datetime
from pathlib import Path

os.environ["GPIOZERO_PIN_FACTORY"] = "mock"

from gpiozero import Device  # noqa: E402
from gpiozero.pins.mock import MockFactory, MockPWMPin  # noqa: E402

Device.pin_factory = MockFactory(pin_class=MockPWMPin)

from .dispatcher import Dispatcher  # noqa: E402
from .feedback.led import StatusLed  # noqa: E402
from .inputs import gpio  # noqa: E402

GPIO_BUTTONS = {"5": "pee", "6": "poo", "13": "both", "19": "bottle", "26": "sleep_toggle", "16": "nursing_toggle"}


class FakeClient:
    """Stands in for HuckClient; `active` plays the server-side timer state."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.active = {"sleep": False, "nursing": False}

    async def session_active(self, kind: str) -> bool:
        return self.active[kind]

    async def log_diaper(self, mode: str, pressed_at: datetime) -> None:
        self.calls.append(f"diaper:{mode}")

    async def log_bottle(self, pressed_at: datetime, amount: float | None = None) -> None:
        self.calls.append("bottle" if amount is None else f"bottle:{amount:g}")
        self.bottle_at = pressed_at

    async def start_sleep(self) -> None:
        self.calls.append("sleep_start")
        self.active["sleep"] = True

    async def complete_sleep(self) -> None:
        self.calls.append("sleep_stop")
        self.active["sleep"] = False

    async def start_nursing(self) -> None:
        self.calls.append("nursing_start")
        self.active["nursing"] = True

    async def complete_nursing(self) -> None:
        self.calls.append("nursing_stop")
        self.active["nursing"] = False


async def test_bottle_adjust(client: FakeClient, state: Path) -> None:
    """The bottle button opens an amount to adjust; sleep/nursing step it down/up."""
    events: list[tuple[str, str]] = []
    dispatcher = Dispatcher(
        client=client, state_path=state, debounce_seconds=2.0, on_event=lambda s, a, d: events.append((s, d)),
        bottle_amount=3.5, bottle_units="oz", bottle_step=0.5, adjust_seconds=0.3,
    )
    consumer = asyncio.create_task(dispatcher.run())
    sessions_before = (dispatcher.sleep_active, dispatcher.nursing_active)

    def reset() -> None:
        client.calls.clear()
        events.clear()
        dispatcher._last_press.clear()

    # one press and nothing else: the default, logged when the window closes,
    # stamped with the time of the press
    reset()
    before = datetime.now()
    dispatcher.press("bottle")
    after = datetime.now()
    assert client.calls == [] and events == [("adjusting", "3.5 oz")], (client.calls, events)
    await asyncio.sleep(0.5)
    await dispatcher.wait_idle()
    assert client.calls == ["bottle:3.5"], client.calls
    assert before <= client.bottle_at <= after
    assert [s for s, _ in events] == ["adjusting", "sending", "success"], events

    # nursing adds, sleep takes off; neither starts a session, and repeated
    # presses aren't debounced; a second bottle press logs straight away
    reset()
    dispatcher.press("bottle")
    for name in ("nursing_toggle", "nursing_toggle", "nursing_toggle", "sleep_toggle"):
        dispatcher.press(name)
    assert [d for _, d in events] == ["3.5 oz", "4 oz", "4.5 oz", "5 oz", "4.5 oz"], events
    dispatcher.press("bottle")
    await dispatcher.wait_idle()
    assert client.calls == ["bottle:4.5"], client.calls
    assert (dispatcher.sleep_active, dispatcher.nursing_active) == sessions_before
    # a stray tap right after it logs is ignored rather than starting anything
    dispatcher.press("nursing_toggle")
    dispatcher.press("bottle")
    await asyncio.sleep(0.5)
    await dispatcher.wait_idle()
    assert client.calls == ["bottle:4.5"], client.calls
    assert (dispatcher.sleep_active, dispatcher.nursing_active) == sessions_before

    # it never goes below one step
    reset()
    dispatcher.press("bottle")
    for _ in range(10):
        dispatcher.press("sleep_toggle")
    assert events[-1] == ("adjusting", "0.5 oz"), events[-1]
    # a diaper press logs the bottle as it stands, then the diaper
    dispatcher.press("pee")
    await dispatcher.wait_idle()
    assert client.calls == ["bottle:0.5", "diaper:pee"], client.calls
    consumer.cancel()


def press_pin(bcm: int) -> None:
    pin = Device.pin_factory.pin(bcm)
    pin.drive_low()
    pin.drive_high()


async def main() -> None:
    state = Path("/tmp/huckdeck-mocktest-state.json")
    state.unlink(missing_ok=True)

    led = StatusLed(17, 27, 22)
    client = FakeClient()
    statuses: list[str] = []

    def on_event(status: str, action: str, detail: str) -> None:
        statuses.append(status)
        led.on_event(status, action, detail)
        led.set_sessions(dispatcher.sleep_active, dispatcher.nursing_active)

    dispatcher = Dispatcher(client=client, state_path=state, debounce_seconds=0.0, on_event=on_event)
    consumer = asyncio.create_task(dispatcher.run())
    input_task = asyncio.create_task(gpio.run(dispatcher, GPIO_BUTTONS))
    await asyncio.sleep(0.2)  # let gpio.run() register buttons

    for bcm in (5, 6, 13, 19, 26, 16):
        press_pin(bcm)
        await asyncio.sleep(0.15)  # > bounce_time so gpiozero registers each edge
    await dispatcher.wait_idle()

    expected = ["diaper:pee", "diaper:poo", "diaper:both", "bottle", "sleep_start", "nursing_start"]
    assert client.calls == expected, f"calls mismatch: {client.calls}"
    assert dispatcher.sleep_active and dispatcher.nursing_active
    assert statuses.count("sending") == 6 and statuses.count("success") == 6, statuses

    press_pin(26)  # sleep toggle -> stop
    await asyncio.sleep(0.15)
    await dispatcher.wait_idle()
    assert client.calls[-1] == "sleep_stop" and not dispatcher.sleep_active

    # Sleep started from the app, and the push never reached us: the press
    # must still stop it rather than start a second one.
    client.active["sleep"] = True
    press_pin(26)
    await asyncio.sleep(0.15)
    await dispatcher.wait_idle()
    assert client.calls[-1] == "sleep_stop" and not dispatcher.sleep_active, client.calls

    # Nursing stopped from the app (pushed): LED state follows with no press...
    assert dispatcher.nursing_active
    client.active["nursing"] = False
    dispatcher.sync_remote("nursing", False)
    assert not dispatcher.nursing_active and statuses[-1] == "remote", statuses
    # ...and started again from the app: the next press stops it.
    client.active["nursing"] = True
    dispatcher.sync_remote("nursing", True)
    assert dispatcher.nursing_active
    press_pin(16)
    await asyncio.sleep(0.15)
    await dispatcher.wait_idle()
    assert client.calls[-1] == "nursing_stop" and not dispatcher.nursing_active, client.calls

    # Retry blink survives the set_sessions() that follows every event...
    on_event("retrying", "pee", "simulated retry")
    await asyncio.sleep(0.05)
    assert led._led._blink_thread is not None, "retry blink clobbered by set_sessions"
    assert led._led.color == (1, 0, 0), led._led.color
    # ...and is cleared by the final outcome
    on_event("failed", "pee", "simulated loss")
    await asyncio.sleep(0.1)
    assert led._led._blink_thread is None and led._led.color == (1, 0, 0)
    assert not led._retrying

    await test_bottle_adjust(client, state)

    os.kill(os.getpid(), signal.SIGTERM)  # gpio.run exits like a systemd stop
    await input_task
    consumer.cancel()
    led.close()
    state.unlink(missing_ok=True)
    print("mock GPIO test OK — 6 buttons, toggles, remote sync, LED states, bottle adjust all good")


if __name__ == "__main__":
    asyncio.run(main())
