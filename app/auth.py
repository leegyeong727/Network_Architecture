"""인증(누구인가) · 인가(무엇을 할 수 있나) — CONTRACT.md 1절.

- 로그인: POST /auth/login → JWT(HS256) 발급. 비밀번호는 메모리에도 평문으로 두지 않고 PBKDF2 해시로만 비교한다.
- REST: Authorization: Bearer <JWT>. 토큰 없음 · 위조 · 만료 → 401, 역할 부족 → 403.
- SSE: 브라우저 EventSource 는 헤더를 못 붙이므로 ?token=<JWT> 쿼리로만 인증한다 (api.py 의 /events).
"""
import hashlib
import hmac
import os
import time
import uuid
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ALGORITHM = "HS256"
PBKDF2_ROUNDS = 120_000
ROLES = ("viewer", "manager")


@dataclass(frozen=True)
class Principal:
    username: str
    role: str


class AuthService:
    def __init__(self, settings):
        self._secret = settings.jwt_secret
        self.ttl_s = settings.token_ttl_s
        self._users: dict[str, tuple[bytes, bytes, str]] = {}      # username → (salt, hash, role)
        for user, pw, role in ((settings.viewer_user, settings.viewer_pw, "viewer"),
                               (settings.manager_user, settings.manager_pw, "manager")):
            if pw:
                salt = os.urandom(16)
                self._users[user] = (salt, self._hash(pw, salt), role)
        # 없는 아이디도 같은 시간만큼 계산해서, 응답 시간으로 아이디 존재 여부가 드러나지 않게 한다
        self._dummy = (os.urandom(16), b"\0" * 32)

    @staticmethod
    def _hash(password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)

    def authenticate(self, username: str, password: str) -> Principal | None:
        """맞으면 Principal, 틀리면 None. (CPU 를 쓰므로 호출하는 쪽에서 스레드로 돌린다)"""
        rec = self._users.get(username)
        salt, digest = (rec[0], rec[1]) if rec else self._dummy
        ok = hmac.compare_digest(self._hash(password, salt), digest)
        return Principal(username, rec[2]) if rec and ok else None

    def issue(self, p: Principal) -> str:
        now = int(time.time())
        claims = {"sub": p.username, "role": p.role, "iat": now, "exp": now + self.ttl_s, "jti": uuid.uuid4().hex}
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM)

    def verify(self, token: str | None) -> Principal | None:
        """서명 · 만료 · 필수 클레임을 확인한다. 하나라도 틀리면 None (→ 401)."""
        if not token:
            return None
        try:
            c = jwt.decode(token, self._secret, algorithms=[ALGORITHM],
                           options={"require": ["sub", "role", "iat", "exp"]})
        except jwt.PyJWTError:
            return None
        rec = self._users.get(c.get("sub"))
        if rec is None or c.get("role") != rec[2]:
            return None                       # 계정이 없어졌거나 역할이 바뀐 토큰
        return Principal(c["sub"], c["role"])


# ── FastAPI 의존성 ─────────────────────────────────────────────
# auto_error=False: 헤더가 없을 때 FastAPI 기본 동작(403)이 아니라 계약대로 401 을 직접 돌려주기 위해서다.
_bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


async def current_user(request: Request,
                       creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None:
        raise _unauthorized("인증 토큰이 없습니다 (Authorization: Bearer <token>)")
    p = request.app.state.auth.verify(creds.credentials)
    if p is None:
        raise _unauthorized("토큰이 유효하지 않거나 만료되었습니다")
    return p


async def manager_only(user: Principal = Depends(current_user)) -> Principal:
    if user.role != "manager":
        raise HTTPException(status_code=403, detail="manager 권한이 필요합니다")
    return user
