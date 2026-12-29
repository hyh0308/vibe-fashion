import base64
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask.sessions import SessionInterface, SessionMixin
from werkzeug.datastructures import CallbackDict


SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_TTL = 30 * 24 * 60 * 60


class ServerSession(CallbackDict, SessionMixin):
    def __init__(self, initial=None, sid=None, new=False):
        def changed(_):
            self.modified = True

        super().__init__(initial, changed)
        self.sid = sid or secrets.token_urlsafe(32)
        self.new = new
        self.modified = False


class SQLiteSessionInterface(SessionInterface):
    def _connect(self, app):
        directory = Path(app.config["AUTH_SESSION_DIR"])
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "browser-sessions.sqlite"
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        connection = sqlite3.connect(path, timeout=30)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS browser_sessions "
            "(id TEXT PRIMARY KEY, expires_at REAL NOT NULL, data BLOB NOT NULL)"
        )
        return connection

    def _cipher(self, app):
        secret = app.secret_key
        if isinstance(secret, str):
            secret = secret.encode("utf-8")
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"vibe-fashion-browser-session",
        ).derive(secret)
        return Fernet(base64.urlsafe_b64encode(key))

    def open_session(self, app, request):
        sid = request.cookies.get(self.get_cookie_name(app))
        if not sid or not SESSION_ID_PATTERN.fullmatch(sid):
            return ServerSession(new=True)
        with closing(self._connect(app)) as connection, connection:
            row = connection.execute(
                "SELECT expires_at, data FROM browser_sessions WHERE id = ?", (sid,)
            ).fetchone()
            if row and row[0] <= time.time():
                connection.execute("DELETE FROM browser_sessions WHERE id = ?", (sid,))
                row = None
        if not row:
            return ServerSession(new=True)
        try:
            data = app.json.loads(self._cipher(app).decrypt(row[1]))
            if not isinstance(data, dict) or data.pop("_session_id", None) != sid:
                raise ValueError("Invalid browser session")
        except (InvalidToken, ValueError, TypeError):
            app.logger.error("브라우저 세션을 검증하지 못했습니다.")
            with closing(self._connect(app)) as connection, connection:
                connection.execute("DELETE FROM browser_sessions WHERE id = ?", (sid,))
            return ServerSession(new=True)
        return ServerSession(data, sid=sid)

    def regenerate(self, app, session):
        if not session.new:
            with closing(self._connect(app)) as connection, connection:
                connection.execute(
                    "DELETE FROM browser_sessions WHERE id = ?", (session.sid,)
                )
        session.sid = secrets.token_urlsafe(32)
        session.new = True
        session.modified = True

    def save_session(self, app, session, response):
        response.vary.add("Cookie")
        name = self.get_cookie_name(app)
        cookie_options = {
            "domain": self.get_cookie_domain(app),
            "path": self.get_cookie_path(app),
            "secure": self.get_cookie_secure(app),
            "httponly": self.get_cookie_httponly(app),
            "samesite": self.get_cookie_samesite(app),
        }
        if not session:
            if not session.new:
                with closing(self._connect(app)) as connection, connection:
                    connection.execute(
                        "DELETE FROM browser_sessions WHERE id = ?", (session.sid,)
                    )
                response.delete_cookie(name, **cookie_options)
            return
        if not session.modified and not session.new:
            return
        payload = dict(session)
        payload["_session_id"] = session.sid
        data = self._cipher(app).encrypt(app.json.dumps(payload).encode("utf-8"))
        with closing(self._connect(app)) as connection, connection:
            if session.new:
                connection.execute(
                    "DELETE FROM browser_sessions WHERE expires_at <= ?", (time.time(),)
                )
                connection.execute(
                    "INSERT INTO browser_sessions (id, expires_at, data) VALUES (?, ?, ?)",
                    (session.sid, time.time() + SESSION_TTL, data),
                )
            else:
                result = connection.execute(
                    "UPDATE browser_sessions SET expires_at = ?, data = ? WHERE id = ?",
                    (time.time() + SESSION_TTL, data, session.sid),
                )
                if result.rowcount != 1:
                    response.delete_cookie(name, **cookie_options)
                    return
        response.set_cookie(name, session.sid, **cookie_options)
