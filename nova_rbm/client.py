"""
nova_rbm — Python SDK for NOVA A1 Robot

Supports three connection modes:
  • AP Mode     → robot acts as hotspot, fixed IP 192.168.4.1
  • WiFi Mode   → robot joined your network, discovered via nova-robot.local/status
  • Scan Mode   → auto-discovers robot by scanning local subnet via WebSocket +
                  HTTP /status fallback (e.g. 192.168.29.1–254)
"""

import json
import time
import socket
import threading
import concurrent.futures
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


def _get_local_subnet() -> str:
    """
    Detect the machine's LAN IP and return the subnet prefix.

    For example, if the machine is 192.168.29.84 this returns
    '192.168.29'.  Raises RuntimeError if no suitable interface is found.
    """
    try:
        # Create a temporary UDP socket to find the outbound interface IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(2)
        # Connect to an external address (doesn't send data)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        parts = local_ip.split(".")
        if len(parts) != 4:
            raise ValueError(f"Unexpected IP format: {local_ip}")
        subnet = ".".join(parts[:3])  # e.g. '192.168.29'
        return subnet
    except Exception as e:
        raise RuntimeError(f"Cannot determine local subnet: {e}")


def _probe_websocket(ip: str, ws_timeout: float = 1.5) -> bool:
    """
    Try to open a WebSocket to ws://<ip>/ws.  Returns True if the
    handshake succeeds (robot found), False otherwise.
    """
    try:
        ws = websocket.WebSocket()
        ws.settimeout(ws_timeout)
        ws.connect(f"ws://{ip}/ws")
        ws.close()
        return True
    except Exception:
        return False


def _probe_http(ip: str, http_timeout: float = 1.5) -> bool:
    """
    Try GET http://<ip>/status and check the response is valid JSON
    containing 'device' or 'ip_address'.  Returns True if robot found.
    """
    try:
        resp = requests.get(f"http://{ip}/status", timeout=http_timeout)
        if resp.status_code == 200:
            data = resp.json()
            # The NOVA A1 /status always contains 'device' or 'ip_address'
            if "device" in data or "ip_address" in data:
                return True
    except Exception:
        pass
    return False


def scan_network(
    subnet: str = None,
    start: int = 1,
    end: int = 254,
    ws_timeout: float = 1.5,
    http_timeout: float = 1.5,
    max_workers: int = 64,
    on_progress=None,
) -> str:
    """
    Scan the local subnet for a NOVA A1 robot.

    Discovery strategy (both run in parallel per host):
      1. **Primary**   — WebSocket probe: try ``ws://<ip>/ws``.
      2. **Secondary** — HTTP probe:      try ``GET http://<ip>/status``.

    The first IP that responds positively on *either* method is returned.

    Parameters
    ----------
    subnet : str or None
        Subnet prefix to scan, e.g. ``'192.168.29'``.  When *None*
        the machine's own LAN IP is used to determine the subnet
        automatically.
    start : int
        First host octet to try (default 1).
    end : int
        Last host octet to try, inclusive (default 254).
    ws_timeout : float
        Per-host WebSocket connection timeout in seconds.
    http_timeout : float
        Per-host HTTP request timeout in seconds.
    max_workers : int
        Thread-pool size — higher = faster scan but more CPU/RAM.
    on_progress : callable or None
        Optional callback ``fn(scanned, total, current_ip)`` called
        after each host is probed (useful for progress bars).

    Returns
    -------
    str
        The discovered robot IP address.

    Raises
    ------
    ConnectionError
        If no robot is found across the entire range.

    Examples
    --------
    >>> from nova_rbm import scan_network
    >>> ip = scan_network()          # auto-detect subnet
    >>> print(ip)                    # '192.168.29.47'

    >>> ip = scan_network(subnet='192.168.1', start=1, end=254)
    """
    if subnet is None:
        subnet = _get_local_subnet()

    candidates = [f"{subnet}.{i}" for i in range(start, end + 1)]
    total = len(candidates)
    found_ip = None
    lock = threading.Lock()
    scanned_count = [0]  # mutable counter shared across threads

    def probe(ip):
        nonlocal found_ip
        # Short-circuit if already found
        with lock:
            if found_ip is not None:
                return

        # Run WebSocket (primary) and HTTP (secondary) probes concurrently
        ws_result = [False]
        http_result = [False]

        def do_ws():
            ws_result[0] = _probe_websocket(ip, ws_timeout)

        def do_http():
            http_result[0] = _probe_http(ip, http_timeout)

        t_ws   = threading.Thread(target=do_ws,   daemon=True)
        t_http = threading.Thread(target=do_http, daemon=True)
        t_ws.start()
        t_http.start()
        t_ws.join()
        t_http.join()

        with lock:
            scanned_count[0] += 1
            current = scanned_count[0]

        if on_progress:
            try:
                on_progress(current, total, ip)
            except Exception:
                pass

        if ws_result[0] or http_result[0]:
            with lock:
                if found_ip is None:  # first to find wins
                    found_ip = ip

    # Use a thread pool to scan hosts in parallel
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(probe, ip): ip for ip in candidates}
        for future in concurrent.futures.as_completed(futures):
            # Stop submitting new work once we have a result
            with lock:
                if found_ip is not None:
                    # Cancel remaining futures that haven't started
                    for f in futures:
                        f.cancel()
                    break

    if found_ip:
        return found_ip

    raise ConnectionError(
        f"No NOVA A1 robot found on subnet {subnet}.{start}–{end}. "
        "Make sure the robot is powered on and connected to the same network."
    )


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
        ``"ap"``   — connect directly to the robot's own hotspot (192.168.4.1).
        ``"wifi"`` — discover the robot via mDNS (nova-robot.local/status).
        ``"scan"`` — auto-discover by scanning the local subnet over WebSocket
                     (primary) and HTTP /status (secondary fallback).
    ip : str or None
        Override the robot IP manually (skips all discovery).
    auto_reconnect : bool
        Re-establish the WebSocket if it drops.
    discovery_timeout : float
        Seconds to wait for mDNS /status during WiFi-mode discovery.
    scan_subnet : str or None
        Subnet prefix for scan mode, e.g. ``'192.168.29'``.  When *None*
        the subnet is detected automatically from the machine's LAN IP.
    scan_start : int
        First host octet to scan (default 1).
    scan_end : int
        Last host octet to scan, inclusive (default 254).
    scan_workers : int
        Parallel threads used during subnet scan (default 64).
    scan_ws_timeout : float
        Per-host WebSocket probe timeout in seconds (default 1.5).
    scan_http_timeout : float
        Per-host HTTP probe timeout in seconds (default 1.5).
    on_scan_progress : callable or None
        Optional callback ``fn(scanned, total, current_ip)`` for scan progress.

    Usage
    -----
    >>> from nova_rbm import NovaRobot
    >>> # mDNS discovery
    >>> bot = NovaRobot(mode="wifi")
    >>> bot.connect()
    >>>
    >>> # Subnet scan (auto-detects subnet from your PC's IP)
    >>> bot = NovaRobot(mode="scan")
    >>> bot.connect()
    >>>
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
        # Scan-mode parameters
        scan_subnet: str = None,
        scan_start: int = 1,
        scan_end: int = 254,
        scan_workers: int = 64,
        scan_ws_timeout: float = 1.5,
        scan_http_timeout: float = 1.5,
        on_scan_progress=None,
    ):
        mode = mode.lower().strip()
        if mode not in ("ap", "wifi", "scan"):
            raise ValueError("mode must be 'ap', 'wifi', or 'scan'")

        self._mode = mode
        self._auto_reconnect = auto_reconnect
        self._discovery_timeout = discovery_timeout

        # Scan-mode settings
        self._scan_subnet       = scan_subnet
        self._scan_start        = scan_start
        self._scan_end          = scan_end
        self._scan_workers      = scan_workers
        self._scan_ws_timeout   = scan_ws_timeout
        self._scan_http_timeout = scan_http_timeout
        self._on_scan_progress  = on_scan_progress

        # Determine robot IP
        if ip:
            self._ip = ip
        elif mode == "ap":
            self._ip = AP_IP
        else:
            # WiFi / scan mode — discover on connect()
            self._ip = None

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
        """
        Open the WebSocket connection to the robot.

        If ``mode='wifi'`` and mDNS discovery fails, automatically falls back
        to a subnet scan so the robot is still found reliably.

        If ``mode='scan'``, always uses the subnet scan.
        """
        # ── Resolve IP ──────────────────────────────────────────────────────
        if self._ip is None:
            if self._mode == "wifi":
                # Primary: mDNS.  Secondary: subnet scan.
                try:
                    self._ip = discover_robot_ip(timeout=self._discovery_timeout)
                except ConnectionError:
                    print(
                        "[nova_rbm] mDNS discovery failed — "
                        "falling back to subnet scan…"
                    )
                    self._ip = scan_network(
                        subnet=self._scan_subnet,
                        start=self._scan_start,
                        end=self._scan_end,
                        ws_timeout=self._scan_ws_timeout,
                        http_timeout=self._scan_http_timeout,
                        max_workers=self._scan_workers,
                        on_progress=self._on_scan_progress,
                    )
            elif self._mode == "scan":
                self._ip = scan_network(
                    subnet=self._scan_subnet,
                    start=self._scan_start,
                    end=self._scan_end,
                    ws_timeout=self._scan_ws_timeout,
                    http_timeout=self._scan_http_timeout,
                    max_workers=self._scan_workers,
                    on_progress=self._on_scan_progress,
                )

        # ── Open WebSocket ──────────────────────────────────────────────────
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
        """
        Drop and re-establish the WebSocket.

        Re-runs discovery (mDNS → scan fallback, or full scan) in case the
        robot's IP changed after a reboot.
        """
        self.disconnect()
        time.sleep(1)
        # Clear the cached IP so connect() re-runs discovery
        if self._mode in ("wifi", "scan"):
            self._ip = None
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