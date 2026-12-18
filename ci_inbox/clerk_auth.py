"""Clerk authentication for the local web app. No browser-supplied identity grants access."""
from base64 import urlsafe_b64decode
from functools import lru_cache
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ci_inbox.auth import Session
from ci_inbox.monitor import HANDLE


class Unavailable(Exception):
    pass


def configured(*, optional=False):
    from dotenv import load_dotenv
    load_dotenv(".env.local")
    load_dotenv(".env")
    pk = os.getenv("CLERK_PUBLISHABLE_KEY")
    secret = os.getenv("CLERK_SECRET_KEY")
    if optional and not (pk and secret):
        return None
    if not pk or not secret:
        raise ValueError("Configure the Clerk development keys before serving, or use inbox.py demo.")
    return ClerkAuth(pk, secret)


class ClerkAuth:
    def __init__(self, publishable, secret):
        import jwt

        if not re.fullmatch(r"pk_(test|live)_[A-Za-z0-9_-]+", publishable):
            raise ValueError("Invalid Clerk publishable key.")
        domain = urlsafe_b64decode(publishable.split("_", 2)[2] + "===").decode()
        if not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+[$]", domain):
            raise ValueError("Invalid Clerk domain.")
        self.publishable = publishable
        self.issuer = "https://" + domain[:-1]
        self.secret = secret
        self.keys = jwt.PyJWKClient(self.issuer + "/.well-known/jwks.json", timeout=8)

    @property
    def scripts(self):
        return (
            f'<script defer crossorigin="anonymous" src="{self.issuer}/npm/@clerk/ui@1/dist/ui.browser.js"></script>'
            f'<script defer crossorigin="anonymous" data-clerk-publishable-key="{self.publishable}" '
            f'src="{self.issuer}/npm/@clerk/clerk-js@6/dist/clerk.browser.js"></script>'
            '<script defer src="/clerk.js"></script>'
        ).encode()

    @property
    def policy(self):
        return (
            f"; script-src 'self' {self.issuer} https://challenges.cloudflare.com https://*.protect.clerk.com"
            f"; connect-src 'self' {self.issuer} https://*.protect.clerk.com:* https://clerk-telemetry.com"
            f"; img-src 'self' data: https://img.clerk.com {self.issuer} https://avatars.githubusercontent.com"
            "; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:"
            "; frame-src 'self' https://challenges.cloudflare.com https://*.protect.clerk.com"
        )

    @lru_cache(maxsize=256)
    def github_account(self, subject, minute):
        """Resolve GitHub through the Clerk Backend API, caching for at most one minute."""
        req = Request("https://api.clerk.com/v1/users/" + subject,
                      headers={"Authorization": "Bearer " + self.secret,
                               "User-Agent": "CI-Failure-Inbox/1.0", "Accept": "application/json"})
        try:
            with urlopen(req, timeout=7) as response:
                user = json.load(response)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise Unavailable("Could not verify the linked account with Clerk.") from exc
        except (OSError, ValueError) as exc:
            raise Unavailable("Could not reach Clerk. Retry shortly.") from exc
        if user.get("id") != subject or user.get("banned") or user.get("locked"):
            return None
        for account in user.get("external_accounts", []):
            if (account.get("provider") == "oauth_github" and
                    (account.get("verification") or {}).get("status") == "verified" and
                    HANDLE.fullmatch(account.get("username") or "")):
                return account["username"]
        return ""

    def verify(self, headers, origin, *, fresh=False):
        import jwt

        auth = headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) > 16384:
            return None
        token = auth[7:]
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not header.get("kid"):
                return None
            key = self.keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=self.issuer,
                                leeway=3, options={"require": ["exp", "iat", "nbf", "sub", "sid", "azp"]})
        except jwt.exceptions.PyJWKClientConnectionError as exc:
            raise Unavailable("Clerk signing keys are temporarily unavailable.") from exc
        except (jwt.PyJWTError, TypeError, ValueError):
            return None
        subject = claims["sub"]
        if (claims.get("azp") != origin or claims.get("sts") == "pending"
                or not re.fullmatch(r"user_[A-Za-z0-9]+", subject)
                or not isinstance(claims["sid"], str) or not claims["sid"].startswith("sess_")):
            return None
        handle = self.github_account(subject, time.monotonic_ns() if fresh else int(time.time() / 60))
        if handle is None:
            return None
        return Session(handle, False, claims["exp"], subject)
