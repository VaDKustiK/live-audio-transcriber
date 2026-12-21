from __future__ import annotations

import getpass
import logging
import re

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)


def server_name() -> str:
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser() or "user")
    return f"live-transcriber-{user}"


def send_action(action: str, timeout_ms: int = 600) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(server_name())
    if not sock.waitForConnected(300):
        return False
    sock.write((action.strip() + "\n").encode("utf-8"))
    ok = sock.waitForBytesWritten(timeout_ms)
    sock.flush()
    sock.disconnectFromServer()
    return bool(ok)


class IpcServer(QObject):
    action_received = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)

    def listen(self) -> bool:
        name = server_name()
        QLocalServer.removeServer(name)
        if not self._server.listen(name):
            log.warning("IPC listen failed: %s", self._server.errorString())
            return False
        return True

    def close(self) -> None:
        try:
            self._server.close()
        except Exception:
            pass

    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.canReadLine():
                self._read(sock)

    def _read(self, sock: QLocalSocket) -> None:
        while sock.canReadLine():
            data = bytes(sock.readLine()).decode("utf-8", "replace").strip()
            if data:
                self.action_received.emit(data)
