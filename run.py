"""Εκκίνηση του Antilalos."""

import os
import socket
import sys
import threading
import time
import webbrowser

HOST = os.environ.get("ANTILALOS_HOST", "127.0.0.1")
PORT = int(os.environ.get("ANTILALOS_PORT", "7870"))


def port_free(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return False          # κάτι ακούει ήδη εκεί
    except OSError:
        return True


def open_browser():
    url = f"http://127.0.0.1:{PORT}"
    for _ in range(120):
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
                break
        except OSError:
            time.sleep(0.5)
    webbrowser.open(url)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if not port_free(PORT):
        print(f"\n  Το Antilalos τρέχει ήδη (θύρα {PORT}). Ανοίγω τον browser…")
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        sys.exit(0)
    from app import paths  # noqa: F401  (στήνει το περιβάλλον πριν το uvicorn)
    from app.settings import load

    print(f"\n  Antilalos: http://127.0.0.1:{PORT}\n  (κλείσε αυτό το παράθυρο για να σταματήσει)\n")
    if HOST == "127.0.0.1" and load().get("open_browser", True) and "--no-browser" not in sys.argv:
        threading.Thread(target=open_browser, daemon=True).start()
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="warning", ws_max_size=16 << 20)
