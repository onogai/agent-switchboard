"""Google OAuth providers use a single immutable startup configuration."""
from fastmcp.server.auth import AuthContext
from fastmcp.server.auth.providers.google import GoogleProvider


def allowed_google_account(config):
    def allowed(ctx: AuthContext) -> bool:
        if ctx.token is None:
            return False
        claims = ctx.token.claims
        return (str(claims.get("email_verified", "")).lower() == "true"
                and str(claims.get("email", "")).strip().lower() == config.allowed_email)
    return allowed


def google_provider(config, base_url: str) -> GoogleProvider:
    return GoogleProvider(
        client_id=config.client_id,
        client_secret=config.client_secret,
        base_url=base_url,
        required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
        jwt_signing_key=config.signing_key,
    )
