"""Change subscription shared by the sway and i3 providers: both speak
the same i3 IPC event protocol through i3ipc, so the listener is written
once. Used by Provider.subscribe_changes(); see tree_refresh.py for why
tuicc listens instead of re-reading the tree every frame.
"""

import threading

from i3ipc import Connection, Event

# Everything that can change what WMState reports: windows opening,
# closing, moving, being renamed or (re)focused (including tuicc's own
# window coming back from the scratchpad), workspaces appearing or
# switching, outputs being plugged in.
SUBSCRIBED_EVENTS = (Event.WINDOW, Event.WORKSPACE, Event.OUTPUT)


def subscribe(socket_path, on_change, on_lost, connection_factory=Connection) -> bool:
    """Opens a SECOND connection (an i3ipc connection that is running
    its event loop can't also serve the main thread's requests) and
    calls on_change() from a daemon thread for every subscribed event.
    on_lost() runs once when that loop ends for any reason. False if
    the connection can't be opened, so the caller keeps polling.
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
