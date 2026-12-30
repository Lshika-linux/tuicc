"""The contracts for the WiFi and Bluetooth backends. The two are independent,
and no backend imports a different one.
"""

from abc import ABC, abstractmethod

from tuicc.connectivity.model import WifiNetwork, BluetoothDevice, AdapterInfo, ConnectionDiagnostics, BluetoothAdapterInfo


class WifiBackend(ABC):
    @abstractmethod
    def get_networks(self) -> list[WifiNetwork]:
        raise NotImplementedError

    @abstractmethod
    def connect(self, ssid: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def disconnect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def scan(self) -> None:
        """Start a search for networks. This does not wait. The results are in
        get_networks() after the search.
        """
        raise NotImplementedError

    @abstractmethod
    def is_scanning(self) -> bool:
        """True while the adapter searches. This is a separate poll, because
        scan() ends immediately.
        """
        raise NotImplementedError

    @abstractmethod
    def forget(self, ssid: str) -> None:
        """Delete the saved password of a network. If this fails, raise an
        error.
        """
        raise NotImplementedError

    @abstractmethod
    def connect_hidden(self, ssid: str) -> None:
        """Connect to a network that does not send its name. The user types the
        name. If a password is necessary, the agent asks for it, the same as
        in connect().
        """
        raise NotImplementedError

    @abstractmethod
    def get_adapter_info(self) -> AdapterInfo | None:
        """The WiFi adapter, or None if there is none. If the adapter cannot be
        read, raise an error.
        """
        raise NotImplementedError

    @abstractmethod
    def set_powered(self, powered: bool) -> None:
        """Turns the wifi radio on/off. Raises on failure, same
        convention as every other action method here."""
        raise NotImplementedError

    @abstractmethod
    def get_connection_diagnostics(self) -> ConnectionDiagnostics | None:
        """Data about the current connection, or None if there is none. See
        ConnectionDiagnostics.
        """
        raise NotImplementedError


class WifiAgent(ABC):
    """The contract for the agent of a WiFi backend. The agent receives the
    question for a password.

    There is one agent for each WiFi backend, see registry.py. main.py does
    not know which one it uses. BluezAgent is different, because its answer
    is yes or no. Each agent has the attribute `mailbox`, see AgentMailbox.
    """
    @abstractmethod
    def start(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def get_error(self):
        raise NotImplementedError

    @abstractmethod
    def reply_passphrase(self, passphrase: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def cancel_current(self) -> None:
        raise NotImplementedError


class BluetoothBackend(ABC):
    @abstractmethod
    def get_devices(self) -> list[BluetoothDevice]:
        raise NotImplementedError

    @abstractmethod
    def connect(self, device_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def disconnect(self, device_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def start_discovery(self) -> None:
        """Fire-and-forget: ask the backend to start scanning for
        nearby devices. New devices show up via the next
        get_devices() call, once discovered."""
        raise NotImplementedError

    @abstractmethod
    def stop_discovery(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def is_discovering(self) -> bool:
        """True while the adapter searches. This is a separate poll, because
        start_discovery() ends immediately.
        """
        raise NotImplementedError

    @abstractmethod
    def get_adapter_info(self) -> BluetoothAdapterInfo | None:
        """The Bluetooth adapter, or None if there is none."""
        raise NotImplementedError

    @abstractmethod
    def set_powered(self, powered: bool) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_pairable(self, pairable: bool) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_trusted(self, device_id: str, trusted: bool) -> None:
        """Whether the device may connect by itself from now on. Doesn't
        connect or disconnect anything."""
        raise NotImplementedError
