"""
nova_rbm — Python SDK for NOVA A1 Robot

Supports two connection modes:
  • AP Mode   → robot acts as hotspot, fixed IP 192.168.4.1
  • WiFi Mode → robot joined your network, discovered via nova-robot.local/status
"""

import json
import time
import threading
import requests
import websocket


# ──────────────────────────────────────────────
# Constants matching the ESP32 firmware defaults
# ──────────────────────────────────────────────
AP_IP = "192.168.4.1"
MDNS_HOST = "nova-robot.local"

SERVO_LIMITS = {
    1: {"min": 50,  "max": 75,  "default": 75},
    2: {"min": 90,  "max": 145, "default": 90},
    3: {"min": 35,  "max": 150, "default": 85},
    4: {"min": 20,  "max": 80,  "default": 80},
    5: {"min": 110, "max": 135, "default": 110},
}

VALID_DIRECTIONS = ("forward", "backward", "left", "right", "stop")


# ──────────────────────────────────────────────
# Helper: discover the robot IP from mDNS /status
# ──────────────────────────────────────────────
def discover_robot_ip(timeout: float = 5.0) -> str:
    """
    Query http://nova-robot.local/status and return the robot's
    reported ip_address.  Raises ConnectionError on failure.
    """
    url = f"http://{MDNS_HOST}/status"
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        ip = data.get("ip_address", "")
        if not ip:
            raise ValueError("ip_address field missing in /status response")
        return ip
    except requests.exceptions.ConnectionError:
        raise ConnectionError(
            f"Cannot reach {url} — is the robot on the same WiFi network?"
        )
    except Exception as e:
        raise ConnectionError(f"Discovery failed: {e}")


def fetch_status(ip: str, timeout: float = 5.0) -> dict:
    """Fetch the full /status JSON from a robot at the given IP."""
    url = f"http://{ip}/status"
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        raise ConnectionError(f"Failed to fetch status from {url}: {e}")


def set_robot_wifi(ip: str, ssid: str, password: str, timeout: float = 10.0) -> str:
    """
    Tell the robot to save WiFi credentials and reboot into station mode.

    Parameters
    ----------
    ip : str
        Current robot IP (usually 192.168.4.1 in AP mode).
    ssid : str
        WiFi network name to join.
    password : str
        WiFi password.
    timeout : float
        HTTP request timeout.

    Returns
    -------
    str
        Response text from the robot (e.g. 'Saved. Rebooting...').

    Notes
    -----
    After this call the robot reboots. The WebSocket will disconnect.
    Reconnect via WiFi mode once the robot joins your network.
    """
    if not ssid or not ssid.strip():
        raise ValueError("SSID cannot be empty")
    url = f"http://{ip}/savewifi"
    try:
        resp = requests.get(
            url,
            params={"ssid": ssid.strip(), "pass": password},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.text
    except requests.exceptions.ConnectionError:
        # Robot may reboot before sending full response — that's normal
        return "Sent (robot is rebooting)"
    except Exception as e:
        raise ConnectionError(f"Failed to set WiFi on {ip}: {e}")


def forget_robot_wifi(ip: str, timeout: float = 10.0) -> str:
    """
    Tell the robot to forget saved WiFi and reboot back into AP mode.

    Parameters
    ----------
    ip : str
        Current robot IP.
    timeout : float
        HTTP request timeout.

    Returns
    -------
    str
        Response text (e.g. 'Cleared. Rebooting...').
    """
    url = f"http://{ip}/forgetwifi"
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.text
    except requests.exceptions.ConnectionError:
        return "Sent (robot is rebooting)"
    except Exception as e:
        raise ConnectionError(f"Failed to forget WiFi on {ip}: {e}")


# ──────────────────────────────────────────────
# Main Robot Class
# ──────────────────────────────────────────────
class NovaRobot:
    """
    Control a NOVA A1 robot over WebSocket.

    Parameters
    ----------
    mode : str
        ``"ap"`` — connect directly to the robot's own hotspot (192.168.4.1).
        ``"wifi"`` — discover the robot via mDNS (nova-robot.local/status).
    ip : str or None
        Override the robot IP manually (skips discovery).
    auto_reconnect : bool
        Re-establish the WebSocket if it drops.
    discovery_timeout : float
        Seconds to wait for mDNS /status during WiFi-mode discovery.

    Usage
    -----
    >>> from nova_rbm import NovaRobot
    >>> bot = NovaRobot(mode="wifi")
    >>> bot.connect()
    >>> print(bot.status())
    >>> bot.forward()
    >>> bot.stop()
    >>> bot.disconnect()
    """

    def __init__(
        self,
        mode: str = "wifi",
        ip: str = None,
        auto_reconnect: bool = True,
        discovery_timeout: float = 5.0,
    ):
        mode = mode.lower().strip()
        if mode not in ("ap", "wifi"):
            raise ValueError("mode must be 'ap' or 'wifi'")

        self._mode = mode
        self._auto_reconnect = auto_reconnect
        self._discovery_timeout = discovery_timeout

        # Determine robot IP
        if ip:
            self._ip = ip
        elif mode == "ap":
            self._ip = AP_IP
        else:
            # WiFi mode — discover via mDNS
            self._ip = None  # resolved on connect()

        self._ws = None
        self._connected = False
        self._listener_thread = None

    # ────────── properties ──────────

    @property
    def ip(self) -> str:
        """Currently resolved robot IP address."""
        return self._ip or "(not resolved)"

    @property
    def mode(self) -> str:
        """Connection mode: 'ap' or 'wifi'."""
        return self._mode

    @property
    def connected(self) -> bool:
        """Whether the WebSocket is currently open."""
        return self._connected

    # ════════════════════════════════
    # CONNECTION
    # ════════════════════════════════
    def connect(self):
        """Open the WebSocket connection to the robot."""
        # Resolve IP if in WiFi mode and not yet resolved
        if self._ip is None:
            self._ip = discover_robot_ip(timeout=self._discovery_timeout)

        ws_url = f"ws://{self._ip}/ws"
        try:
            self._ws = websocket.WebSocket()
            self._ws.settimeout(10)
            self._ws.connect(ws_url)
            self._connected = True

            self._listener_thread = threading.Thread(
                target=self._listen, daemon=True
            )
            self._listener_thread.start()

        except Exception as e:
            raise ConnectionError(
                f"WebSocket connection to {ws_url} failed: {e}"
            )

    def disconnect(self):
        """Close the WebSocket cleanly."""
        self._connected = False
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass

    def reconnect(self):
        """Drop and re-establish the WebSocket."""
        self.disconnect()
        time.sleep(1)
        # Re-discover in WiFi mode in case the IP changed
        if self._mode == "wifi":
            try:
                self._ip = discover_robot_ip(timeout=self._discovery_timeout)
            except ConnectionError:
                pass  # keep last known IP
        self.connect()

    # ════════════════════════════════
    # STATUS
    # ════════════════════════════════
    def status(self, timeout: float = 5.0) -> dict:
        """
        Fetch the robot's current status via HTTP ``/status``.

        Returns a dict with keys:
          status, device, wifi_mode, connected_ssid, ip_address,
          rssi_dbm, uptime_s, ws_clients,
          motor  → {state, speed},
          led    → {r, g, b},
          servos → {s1, s2, s3, s4, s5}
        """
        if not self._ip:
            raise RuntimeError("Robot IP unknown — call connect() first")
        return fetch_status(self._ip, timeout=timeout)

    def servo_angles(self, timeout: float = 5.0) -> dict:
        """Return current servo positions  {1: angle, 2: angle, …, 5: angle}."""
        s = self.status(timeout)
        servos = s.get("servos", {})
        return {
            1: servos.get("s1"),
            2: servos.get("s2"),
            3: servos.get("s3"),
            4: servos.get("s4"),
            5: servos.get("s5"),
        }

    def motor_state(self, timeout: float = 5.0) -> dict:
        """Return motor status  {state: str, speed: int}."""
        return self.status(timeout).get("motor", {})

    def led_color(self, timeout: float = 5.0) -> dict:
        """Return current LED colour  {r, g, b}."""
        return self.status(timeout).get("led", {})

    def wifi_info(self, timeout: float = 5.0) -> dict:
        """Return connection info  {wifi_mode, connected_ssid, ip_address, rssi_dbm}."""
        s = self.status(timeout)
        return {
            "wifi_mode": s.get("wifi_mode"),
            "connected_ssid": s.get("connected_ssid"),
            "ip_address": s.get("ip_address"),
            "rssi_dbm": s.get("rssi_dbm"),
        }

    def is_ap_mode(self, timeout: float = 5.0) -> bool:
        """Check if the robot is currently in Access Point mode."""
        try:
            info = self.wifi_info(timeout)
            return info.get("wifi_mode") == "access_point"
        except Exception:
            return False

    # ════════════════════════════════
    # WIFI PROVISIONING
    # ════════════════════════════════
    def set_wifi(self, ssid: str, password: str, timeout: float = 10.0) -> str:
        """
        Save WiFi credentials on the robot and reboot into station mode.

        After calling this the robot reboots — the current WebSocket will
        drop.  Switch your computer to the same WiFi network, then
        reconnect with ``mode='wifi'``.

        Parameters
        ----------
        ssid : str
            WiFi network name.
        password : str
            WiFi password.

        Returns
        -------
        str
            Response from robot.
        """
        if not self._ip:
            raise RuntimeError("Robot IP unknown — call connect() first")
        self.disconnect()
        result = set_robot_wifi(self._ip, ssid, password, timeout)
        return result

    def forget_wifi(self, timeout: float = 10.0) -> str:
        """
        Clear saved WiFi on the robot and reboot back to AP mode.

        After rebooting the robot creates the ``NOVA_A1`` hotspot again.
        Connect to it, then use ``mode='ap'``.

        Returns
        -------
        str
            Response from robot.
        """
        if not self._ip:
            raise RuntimeError("Robot IP unknown — call connect() first")
        self.disconnect()
        result = forget_robot_wifi(self._ip, timeout)
        return result

    # ════════════════════════════════
    # INTERNAL LISTENER
    # ════════════════════════════════
    def _listen(self):
        """Background thread: handle ping/pong keep-alive."""
        while self._connected:
            try:
                msg = self._ws.recv()
                if msg == "ping":
                    self._send({"cmd": "pong"})
            except Exception:
                self._connected = False
                if self._auto_reconnect:
                    time.sleep(1)
                    try:
                        self.reconnect()
                    except Exception:
                        pass

    # ════════════════════════════════
    # CORE SEND
    # ════════════════════════════════
    def _send(self, data: dict):
        if not self._connected:
            raise RuntimeError("Robot not connected — call connect() first")
        try:
            self._ws.send(json.dumps(data))
        except Exception:
            self._connected = False
            if self._auto_reconnect:
                self.reconnect()

    # ════════════════════════════════
    # MOVEMENT
    # ════════════════════════════════
    def move(self, direction: str):
        """Send a movement command: forward, backward, left, right, stop."""
        direction = direction.lower().strip()
        if direction not in VALID_DIRECTIONS:
            raise ValueError(
                f"Invalid direction '{direction}'. Must be one of {VALID_DIRECTIONS}"
            )
        self._send({"cmd": direction})

    def forward(self):
        """Drive forward (until stop() is called)."""
        self.move("forward")

    def backward(self):
        """Drive backward."""
        self.move("backward")

    def left(self):
        """Spin left."""
        self.move("left")

    def right(self):
        """Spin right."""
        self.move("right")

    def stop(self):
        """Stop all wheel motors."""
        self.move("stop")

    def set_speed(self, speed: int):
        """Set motor speed (0-255)."""
        if not (0 <= speed <= 255):
            raise ValueError("Speed must be 0–255")
        self._send({"cmd": "speed", "v": speed})

    # ════════════════════════════════
    # SERVO CONTROL
    # ════════════════════════════════
    def set_servo(self, servo: int, angle: int):
        """
        Move a servo to the given angle.

        Servo limits (from firmware):
          S1: 50–75    S2: 90–145    S3: 35–150
          S4: 20–80    S5: 110–135
        """
        if servo not in SERVO_LIMITS:
            raise ValueError(f"Servo must be 1–5, got {servo}")
        lo = SERVO_LIMITS[servo]["min"]
        hi = SERVO_LIMITS[servo]["max"]
        if not (lo <= angle <= hi):
            raise ValueError(
                f"Servo {servo} angle must be {lo}–{hi}, got {angle}"
            )
        self._send({"cmd": "servo", "s": servo, "v": angle})

    def set_all_servos(self, angles: dict):
        """
        Set multiple servos at once.

        Parameters
        ----------
        angles : dict
            Mapping of servo number → angle, e.g. ``{1: 60, 3: 100}``.
        """
        for servo, angle in angles.items():
            self.set_servo(int(servo), int(angle))

    def reset_servos(self):
        """Reset all servos to their firmware default positions."""
        for servo, info in SERVO_LIMITS.items():
            self.set_servo(servo, info["default"])

    @staticmethod
    def get_servo_limits() -> dict:
        """Return the min/max/default for all five servos."""
        return dict(SERVO_LIMITS)

    # ════════════════════════════════
    # LED CONTROL
    # ════════════════════════════════
    def set_rgb(self, r: int, g: int, b: int):
        """Set the NeoPixel LED strips to an RGB colour (0-255 each)."""
        if not all(0 <= x <= 255 for x in (r, g, b)):
            raise ValueError("RGB values must be 0–255")
        self._send({"cmd": "rgb", "r": r, "g": g, "b": b})

    def set_color(self, color: str):
        """
        Set LEDs using a colour name.

        Supported: red, green, blue, white, off, cyan, magenta, yellow,
                   orange, purple, pink.
        """
        colors = {
            "red":     (255, 0,   0),
            "green":   (0,   255, 0),
            "blue":    (0,   0,   255),
            "white":   (255, 255, 255),
            "off":     (0,   0,   0),
            "cyan":    (0,   255, 255),
            "magenta": (255, 0,   255),
            "yellow":  (255, 255, 0),
            "orange":  (255, 128, 0),
            "purple":  (128, 0,   255),
            "pink":    (255, 105, 180),
        }
        color = color.lower().strip()
        if color not in colors:
            raise ValueError(
                f"Unknown colour '{color}'. Available: {', '.join(colors)}"
            )
        self.set_rgb(*colors[color])

    # ════════════════════════════════
    # CONTEXT MANAGER
    # ════════════════════════════════
    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        self.disconnect()

    def __repr__(self):
        state = "connected" if self._connected else "disconnected"
        return f"<NovaRobot mode={self._mode} ip={self.ip} {state}>"