"""Tells tuicc when the WM tree changes. sway and i3 both use this file,
because their events are the same. See tree_refresh.py.
"""

import threading

from i3ipc import Connection, Event

# All events that can change WMState: windows, workspaces and outputs. The
# window of tuicc is included.
SUBSCRIBED_EVENTS = (Event.WINDOW, Event.WORKSPACE, Event.OUTPUT)


def subscribe(socket_path, on_change, on_lost, connection_factory=Connection) -> bool:
    """Call on_change() for each event, from a separate thread.

    This opens a second connection, because the first one cannot wait for
    events and answer requests at the same time. on_lost() runs one time
    when the connection ends. If it cannot be opened, return False. The
    caller then reads the tree in each frame.
    """
    try:
        conn = connection_factory(socket_path=socket_path)
    except Exception:
        return False

    def handler(_conn, _event):
        on_change()

    for event in SUBSCRIBED_EVENTS:
        conn.on(event, handler)

    def run():
        try:
            conn.main()
        except Exception:
            pass
        finally:
            on_lost()

    threading.Thread(target=run, name="tuicc-wm-events", daemon=True).start()
    return True
