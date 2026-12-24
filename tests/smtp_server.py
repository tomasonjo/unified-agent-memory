"""A mail server for tests and trials: 127.0.0.1 only, and it delivers nothing.

It keeps what it is sent in ``messages`` and, with ``folder``, as files.
``mode`` makes it fail the way real servers do: ``busy`` refuses for now
(451), ``refuse`` for good (550), ``login`` refuses the password (535), and
``silent`` takes the text and closes the connection without an answer.
"""

from __future__ import annotations

import email
import email.policy
import socketserver
import threading
from pathlib import Path


class _Handler(socketserver.StreamRequestHandler):
    def say(self, text: str) -> None:
        self.wfile.write((text + "\r\n").encode())

    def handle(self) -> None:
        box = self.server.box
        self.say("220 localhost test server")
        sender, to = None, []
        while line := self.rfile.readline():
            text = line.decode("utf-8", "replace").strip()
            verb = text.split(" ")[0].upper()
            box.commands.append(verb)
            if verb == "EHLO":
                self.say("250-localhost")
                self.say("250 AUTH PLAIN")
            elif verb == "AUTH":
                self.say("535 no" if box.mode == "login" else "235 ok")
            elif verb == "MAIL":
                sender = text
                self.say("451 try later" if box.mode == "busy" else "250 ok")
            elif verb == "RCPT":
                to.append(text)
                self.say("550 no such user" if box.mode == "refuse" else "250 ok")
            elif verb == "DATA":
                self.say("354 go on")
                lines = []
                while (part := self.rfile.readline()) not in (b".\r\n", b""):
                    lines.append(part[1:] if part.startswith(b"..") else part)
                box.keep(b"".join(lines), sender, to)
                if box.mode == "silent":
                    return
                self.say("250 taken")
            elif verb == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


class MailServer:
    def __init__(self, folder: Path | None = None, port: int = 0):
        self.messages: list = []
        self.envelopes: list = []
        self.commands: list[str] = []
        self.mode = "take"
        self.folder = Path(folder) if folder else None
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", port), _Handler)
        self.server.daemon_threads = True
        self.server.box = self
        self.port = self.server.server_address[1]
        self._lock = threading.Lock()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def keep(self, raw: bytes, sender, to) -> None:
        with self._lock:
            self.messages.append(email.message_from_bytes(raw, policy=email.policy.default))
            self.envelopes.append((sender, to))
            if self.folder:
                self.folder.mkdir(parents=True, exist_ok=True)
                (self.folder / f"{len(self.messages):02}.eml").write_bytes(raw)

    def bodies(self) -> list[str]:
        return [m.get_content().replace("\r\n", "\n") for m in self.messages]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
