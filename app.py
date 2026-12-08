"""Start the IChemC local demo: python app.py -> http://localhost:4179 (loopback only)."""
import socket
import sys

from ichemc import create_app

HOST, PORT = "127.0.0.1", 4179


def port_free():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((HOST, PORT))
            return True
        except OSError:
            return False


if __name__ == "__main__":
    if not port_free():
        sys.exit(f"Port {PORT} is already in use. Stop the other program or process using it and run again; this app will not change ports or stop other processes.")
    app = create_app()
    print(f"IChemC local demo (fictional data) at http://localhost:{PORT}  - Ctrl+C to stop")
    # threaded=False keeps backup/restore isolation simple; debug and reloader are off on purpose.
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=False)
else:
    app = None
