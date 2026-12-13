"""Short-lived local sessions for the sample workspace."""
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
import secrets
import threading
import time

from ci_inbox.monitor import HANDLE


@dataclass(frozen=True)
class Session:
    handle: str
    sample: bool
    expires: float
    subject: str = ""


class DemoSessions:
    lifetime = 12 * 3600

    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()

    def login(self, handle, sample):
        if not isinstance(handle, str) or not HANDLE.fullmatch(handle):
            raise ValueError("Enter a GitHub handle using letters, digits and hyphens.")
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value.expires > now}
            self.sessions[token] = Session(handle, sample, now + self.lifetime)
        return self.cookie(token, self.lifetime)

    @staticmethod
    def cookie(token, age):
        return f"ci_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"

    @staticmethod
    def token(headers):
        cookies = SimpleCookie()
        try:
            cookies.load(headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookies["ci_session"].value if "ci_session" in cookies else ""

    def resolve(self, headers):
        with self.lock:
            session = self.sessions.get(self.token(headers))
        if session and session.expires > time.time():
            return session
        return None

    def logout(self, headers):
        with self.lock:
            self.sessions.pop(self.token(headers), None)
        return self.cookie("", 0)
