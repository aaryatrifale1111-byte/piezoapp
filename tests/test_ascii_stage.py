import os, re, socket, sys, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from piezo.stages import MCSAsciiStage

pos = {0: 0, 1: 0}

def serve(srv):
    conn, _ = srv.accept()
    for raw in conn.makefile("rb"):
        cmd = raw.decode().strip()
        m = re.match(r":GS(\d+)$", cmd)
        if m and int(m.group(1)) in pos:
            conn.sendall(f":S{m.group(1)},0\n".encode()); continue
        m = re.match(r":GP(\d+)$", cmd)
        if m and int(m.group(1)) in pos:
            conn.sendall(f":P{m.group(1)},{pos[int(m.group(1))]}\n".encode()); continue
        m = re.match(r":MPR(\d+),(-?\d+),(\d+)$", cmd)
        if m:
            pos[int(m.group(1))] += int(m.group(2)); conn.sendall(b":E0,0\n"); continue
        conn.sendall(b":E0,1\n")

srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
threading.Thread(target=serve, args=(srv,), daemon=True).start()
st = MCSAsciiStage(f"127.0.0.1:{srv.getsockname()[1]}")
st.connect()
assert [c["index"] for c in st.channels()] == [0, 1], st.channels()
st.move_rel_um(0, 12.5)
assert abs(st.position_um(0) - 12.5) < 1e-6
st.close()
print("ASCII stage logic OK")