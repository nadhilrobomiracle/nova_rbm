"""nova_rbm — Python SDK for NOVA A1 Robot"""

__version__ = "0.5.0"

from .client import (
    NovaRobot,
    discover_robot_ip,
    scan_network,
    fetch_status,
    set_robot_wifi,
    forget_robot_wifi,
    AP_IP,
    MDNS_HOST,
    SERVO_LIMITS,
)
from .ai import start_ai_assistant