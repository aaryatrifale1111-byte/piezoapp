"""
Checks that SpacecraftTracker is sending data. Prints every message it receives.
Usage:  python listener.py            (or listener.exe)   [port, default 5005]
Close it (Ctrl+C) before starting PiezoControl - only one program can listen on a port.
"""
import socket
import sys

port = int(sys.argv[1]) if len(sys.argv) > 1 else 5005
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.bind(("127.0.0.1", port))
except OSError as e:
    print(f"Cannot listen on port {port}: {e}\nIs PiezoControl already running? Close it first.")
    input("Press Enter to exit")
    sys.exit(1)
print(f"Listening on 127.0.0.1:{port} ... start tracking in SpacecraftTracker "
      "with 'Send tracking data to piezo app' ticked. Ctrl+C to quit.\n")
try:
    while True:
        print(s.recvfrom(65535)[0].decode(errors="replace"))
except KeyboardInterrupt:
    pass
