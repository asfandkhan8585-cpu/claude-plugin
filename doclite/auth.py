"""OAuth resource server: DocLite only checks bearer tokens; sign-in itself lives at an external OIDC provider."""
import asyncio

import jwt
from mcp.server.auth.provider import AccessToken


class JwtVerifier:
    def __init__(self, issuer: str, audience: str, jwks_url: str):
        self.issuer, self.audience = issuer, audience
        self.jwks = jwt.PyJWKClient(jwks_url)  # caches keys

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            key = await asyncio.to_thread(self.jwks.get_signing_key_from_jwt, token)
            c = jwt.decode(
                token, key.key, algorithms=["RS256", "ES256"], audience=self.audience, issuer=self.issuer,
                options={"require": ["exp", "sub"]},
            )
        except Exception:  # bad signature, expired, wrong audience/issuer, JWKS unreachable: all mean "no access"
            return None
        scopes = c.get("scope", "").split() if isinstance(c.get("scope"), str) else c.get("scp", [])
        return AccessToken(
            token=token, client_id=str(c.get("client_id") or c.get("azp") or ""), scopes=scopes,
            expires_at=c["exp"], resource=self.audience, subject=c["sub"], claims=c,
        )
