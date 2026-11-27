"""Arranque: servidor local (só 127.0.0.1) + janela nativa de desktop."""
import socket
import threading
import time

import uvicorn

from app import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview
        webview.create_window("Finanças Pessoais", url, width=1200, height=800)
        webview.start()
    except Exception:
        import webbrowser
        webbrowser.open(url)
        print(f"A correr em {url} (Ctrl+C para sair)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    server.should_exit = True


if __name__ == "__main__":
    main()
