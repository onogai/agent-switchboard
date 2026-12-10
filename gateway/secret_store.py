"""One coherent encrypted OAuth configuration in the Gateway registry."""
from dataclasses import dataclass, field
import secrets
from urllib.parse import urlsplit

from .upstream_auth import decrypt_token, encrypt_token
from .registry_errors import RegistryError


@dataclass(frozen=True)
class OAuthConfig:
    public_origin: str
    client_id: str
    allowed_email: str
    client_secret: str = field(repr=False)
    signing_key: str = field(repr=False)

    def public_settings(self):
        return {"configured": True, "public_origin": self.public_origin,
                "client_id": self.client_id, "allowed_email": self.allowed_email,
                "client_secret_configured": True}


def _text(value, label):
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise RegistryError(f"Invalid OAuth {label}")
    if value.lower() in {"...", "change_me", "replace-me"} or value.lower().startswith("replace-me."):
        raise RegistryError(f"Invalid OAuth {label}")
    return value


def _validated(origin, client_id, email, secret, signing_key):
    origin = _text(origin, "public origin").rstrip("/")
    try:
        parts = urlsplit(origin)
        port = parts.port
        local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parts.hostname or parts.username or parts.password or parts.path
                or parts.query or parts.fragment or any(c.isspace() for c in origin)
                or parts.hostname in {"example.com", "mcp.example.com"}
                or (parts.scheme != "https" and not (local and parts.scheme == "http"))):
            raise ValueError
    except ValueError:
        raise RegistryError("OAuth public origin must be an HTTPS origin (HTTP only on loopback)") from None
    client_id = _text(client_id, "client ID")
    email = _text(email, "allowed email").lower()
    if email.count("@") != 1 or any(c.isspace() for c in email) or not all(email.split("@")):
        raise RegistryError("Invalid OAuth allowed email")
    if len(_text(signing_key, "signing key")) < 32:
        raise RegistryError("Invalid OAuth signing key")
    return OAuthConfig(origin, client_id, email, _text(secret, "client secret"), signing_key)


def load_oauth(db):
    row = db.execute("SELECT public_origin,client_id,allowed_email,client_secret,signing_key "
                     "FROM oauth_config WHERE id=1").fetchone()
    if row is None:
        return None
    return _validated(row[0], row[1], row[2], decrypt_token(row[3]), decrypt_token(row[4]))


def save_oauth(db, value):
    """Caller owns the write transaction. Omitted secret retains the old secret."""
    required = {"public_origin", "client_id", "allowed_email"}
    if not required <= value.keys() or value.keys() - (required | {"client_secret"}):
        raise RegistryError("Supply the complete OAuth configuration")
    old = load_oauth(db)
    config = _validated(value["public_origin"], value["client_id"], value["allowed_email"],
                        value.get("client_secret", old.client_secret if old else None),
                        old.signing_key if old else secrets.token_urlsafe(48))
    db.execute("INSERT INTO oauth_config VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
               "public_origin=excluded.public_origin,client_id=excluded.client_id,"
               "allowed_email=excluded.allowed_email,client_secret=excluded.client_secret,"
               "signing_key=excluded.signing_key",
               (config.public_origin, config.client_id, config.allowed_email,
                encrypt_token(config.client_secret), encrypt_token(config.signing_key)))
    return old, config
