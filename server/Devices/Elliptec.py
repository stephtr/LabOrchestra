import elliptec
import threading
import time
from typing import Callable, Any

state = {"channels": [], "connected": False}

argv: Any
is_running: bool
send_status_update: Callable[[], None]

controller: elliptec.Controller = None
motors = []
# serialises serial-port access between the polling loop in main() and actions (set_position, connect, disconnect, ...)
device_lock = threading.RLock()


def set_position(channel, position):
    with device_lock:
        if controller is None:
            raise Exception("Elliptec is disconnected")
        if channel < 0 or channel >= len(motors):
            raise Exception("Invalid channel number")
        channel_state = state["channels"][channel]
        channel_state["targetPosition"] = position
    send_status_update()

    with device_lock:
        if controller is None:
            raise Exception("Elliptec is disconnected")
        motor = motors[channel]
        if channel_state["type"] == "linear":
            for _ in range(1):
                try:
                    motor.set_distance(channel_state["targetPosition"])
                    # channel_state["actualPosition"] = motor.get_distance()
                    break
                except:
                    pass
        elif channel_state["type"] == "rotation":
            for _ in range(1):
                try:
                    motor.set_angle(channel_state["targetPosition"])
                    # channel_state["actualPosition"] = motor.get_angle()
                    break
                except:
                    pass
        elif channel_state["type"] == "slider":
            for _ in range(1):
                try:
                    motor.set_slot(channel_state["targetPosition"])
                    # channel_state["actualPosition"] = motor.get_slot()
                    break
                except:
                    pass
        else:
            raise Exception("Invalid channel type")
    send_status_update()


def update_positions():
    with device_lock:
        if controller is None:
            return
        for i, motor in enumerate(motors):
            channel_state = state["channels"][i]
            if channel_state["type"] == "linear":
                try:
                    channel_state["actualPosition"] = motor.get_distance()
                except:
                    pass
            elif channel_state["type"] == "rotation":
                try:
                    channel_state["actualPosition"] = motor.get_angle()
                except:
                    pass
            elif channel_state["type"] == "slider":
                try:
                    channel_state["actualPosition"] = motor.get_slot()
                except:
                    pass
            else:
                raise Exception("Invalid channel type")
    send_status_update()


def on_save_snapshot():
    return [channel["actualPosition"] for channel in state["channels"]]


def _close_port(c):
    try:
        port = getattr(c, "s", None)
        if port is not None and port.is_open:
            port.close()
    except Exception as e:
        print(f"Elliptec: closing port failed ({e})")


def _open():
    """Opens the serial port, creates all motors and rebuilds state["channels"]."""
    global controller, motors
    new_controller = elliptec.Controller(argv.port, debug=False)
    port = getattr(new_controller, "s", None)
    if port is None or not port.is_open:
        raise Exception(f"Elliptec: could not open port {argv.port}")
    try:
        new_motors = []
        channels = []
        for ch in argv.channels:
            if ch.type == "linear":
                motor = elliptec.Linear(new_controller, ch.address, False)
                position = motor.get_distance()
            elif ch.type == "rotation":
                motor = elliptec.Rotator(new_controller, ch.address, False)
                position = motor.get_angle()
            elif ch.type == "slider":
                motor = elliptec.Slider(new_controller, ch.address, False)
                position = motor.get_slot()
            else:
                raise Exception("Invalid channel type")
            new_motors.append(motor)
            channels.append({"type": ch.type, "actualPosition": position, "targetPosition": position})
    except Exception:
        _close_port(new_controller)  # otherwise the COM port stays blocked for the next attempt
        raise
    controller = new_controller
    motors = new_motors
    state["channels"] = channels
    state["connected"] = True


def _close():
    global controller, motors
    if controller is not None:
        _close_port(controller)
    controller = None
    motors = []
    state["connected"] = False


def connect():
    """Action: opens the serial port (does nothing if already connected)."""
    with device_lock:
        if controller is None:
            _open()
    send_status_update()
    print("Elliptec: connected")


def disconnect():
    """Action: closes the serial port, e.g. to use the Thorlabs software. Last positions stay visible."""
    with device_lock:
        _close()
    send_status_update()
    print("Elliptec: disconnected")


def reconnect():
    """Action: disconnect + connect in one step."""
    with device_lock:
        _close()
        _open()
    send_status_update()
    print("Elliptec: reconnected")


if not hasattr(argv, "port"):
    raise Exception("Missing 'port' in Elliptec device parameters")
if not hasattr(argv, "channels"):
    raise Exception("Missing 'channels' in Elliptec device parameters")

# If the port is busy or the motors are off when the server starts, the device still loads
# (disconnected, positions 0) so it can be connected later from the UI.
try:
    _open()
except Exception as e:
    print(f"Elliptec: could not connect at startup ({e}). Use Connect in the UI.")
    state["channels"] = [
        {"type": ch.type, "actualPosition": 0, "targetPosition": 0} for ch in argv.channels
    ]


def main():
    while is_running:
        update_positions()
        for _ in range(40):  # 20 s, but react to is_running = False within 0.5 s
            if not is_running:
                break
            time.sleep(0.5)
    with device_lock:
        _close()
