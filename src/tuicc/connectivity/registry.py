"""The WiFi and Bluetooth backends by their names in the config.

WIFI_AGENTS has the agent for each WiFi backend. Bluetooth has only one
agent, so it is not here.
"""

from tuicc.connectivity.base import WifiBackend, WifiAgent, BluetoothBackend
from tuicc.connectivity.iwd import IwdBackend
from tuicc.connectivity.iwd_agent import IwdAgent
from tuicc.connectivity.networkmanager import NetworkManagerBackend
from tuicc.connectivity.networkmanager_agent import NetworkManagerAgent
from tuicc.connectivity.bluez import BluezBackend

WIFI_BACKENDS = {
    "iwd": IwdBackend,
    "networkmanager": NetworkManagerBackend,
}

WIFI_AGENTS = {
    "iwd": IwdAgent,
    "networkmanager": NetworkManagerAgent,
}

BLUETOOTH_BACKENDS = {
    "bluez": BluezBackend,
}


def build_wifi_backend(name: str) -> WifiBackend:
    if name not in WIFI_BACKENDS:
        raise ValueError(f"Unknown wifi backend: {name!r}. Available: {list(WIFI_BACKENDS.keys())}")
    return WIFI_BACKENDS[name]()


def build_wifi_agent(name: str) -> WifiAgent:
    if name not in WIFI_AGENTS:
        raise ValueError(f"Unknown wifi backend: {name!r}. Available: {list(WIFI_AGENTS.keys())}")
    return WIFI_AGENTS[name]()


def build_bluetooth_backend(name: str) -> BluetoothBackend:
    if name not in BLUETOOTH_BACKENDS:
        raise ValueError(f"Unknown bluetooth backend: {name!r}. Available: {list(BLUETOOTH_BACKENDS.keys())}")
    return BLUETOOTH_BACKENDS[name]()
