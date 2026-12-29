#!/usr/bin/env python3
"""An X11 window for the mock apps: all of them on i3, on sway those that
need something foot can't do.

    xwindow.py NAME [--seconds N] [--fixed WxH] [--minimum WxH] [--dialog]
                    [--activate-after N]
    xwindow.py --serve SOCKET        an app that is already running
    xwindow.py --ask SOCKET NAME     its second launch: the running one
                                     opens the window, this one exits
"""

import argparse
import os
import select
import socket
import time

from Xlib import X, Xatom, Xutil, display
from Xlib.protocol.event import ClientMessage


class App:
    def __init__(self):
        self.display = display.Display()
        self.windows = {}
        self.delete = self.atom("WM_DELETE_WINDOW")

    def atom(self, name):
        return self.display.intern_atom(name)

    def open(self, name, fixed=None, minimum=None, dialog=False):
        screen = self.display.screen()
        width, height = fixed or minimum or (600, 400)
        window = screen.root.create_window(0, 0, width, height, 0, screen.root_depth, background_pixel=screen.white_pixel)
        window.set_wm_class(name, name)
        window.set_wm_name(name)
        window.set_wm_protocols([self.delete])
        window.change_property(self.atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [os.getpid()])
        if fixed or minimum:
            flags = Xutil.PMinSize | (Xutil.PMaxSize if fixed else 0)
            window.set_wm_normal_hints(flags=flags, min_width=width, min_height=height, max_width=width, max_height=height)
        if dialog:
            window.change_property(self.atom("_NET_WM_WINDOW_TYPE"), Xatom.ATOM, 32, [self.atom("_NET_WM_WINDOW_TYPE_DIALOG")])
        window.map()
        self.display.flush()
        self.windows[window.id] = window

    def ask_for_focus(self):
        root = self.display.screen().root
        for window in self.windows.values():
            message = ClientMessage(window=window, client_type=self.atom("_NET_ACTIVE_WINDOW"), data=(32, [1, X.CurrentTime, 0, 0, 0]))
            root.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.display.flush()

    def close_asked_ones(self):
        while self.display.pending_events():
            event = self.display.next_event()
            if event.type == X.ClientMessage and event.data[1][0] == self.delete:
                self.windows.pop(event.window.id).destroy()
                self.display.flush()


def size(text):
    width, height = text.split("x")
    return int(width), int(height)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--fixed", type=size)
    parser.add_argument("--minimum", type=size)
    parser.add_argument("--dialog", action="store_true")
    parser.add_argument("--activate-after", type=float)
    parser.add_argument("--serve")
    parser.add_argument("--ask")
    args = parser.parse_args()

    if args.ask:
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(args.ask)
            client.sendall(args.name.encode())
        return

    app = App()
    server = None
    if args.serve:
        server = socket.socket(socket.AF_UNIX)
        server.bind(args.serve)
        server.listen()
    else:
        app.open(args.name, args.fixed, args.minimum, args.dialog)

    started = time.monotonic()
    while server is not None or app.windows:
        ready, _, _ = select.select([app.display, *([server] if server else [])], [], [], 0.05)
        app.close_asked_ones()
        if server in ready:
            client, _ = server.accept()
            with client:
                app.open(client.recv(200).decode())
        running = time.monotonic() - started
        if args.activate_after is not None and running > args.activate_after:
            args.activate_after = None
            app.ask_for_focus()
        if args.seconds is not None and running > args.seconds:
            return


if __name__ == "__main__":
    main()
