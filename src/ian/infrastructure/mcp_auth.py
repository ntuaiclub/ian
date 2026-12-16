#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Copyright (c) 2026 NTU AI Club
#
# This file is part of Ian, an open-source AI agent framework developed
# and maintained by NTU AI Club.
#
# Ian is licensed under the GNU General Public License, either version 3
# of the License, or (at your option) any later version.
#
# Ian is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Ian. If not, see <https://www.gnu.org/licenses/>.
#

from collections.abc import Generator
from contextvars import ContextVar
import time

import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ian.domain.members import Platform


_ISSUER = "ian-agent"
_AUDIENCE = "ian-mcp"
_TOKEN_LIFETIME_SECONDS = 60


class CallerIdentity(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    platform: str
    account_id: str = Field(min_length=1)
    user_name: str = ""

    @field_validator("platform")
    @classmethod
    def validate_platform(cls, value: str) -> str:
        Platform.parse(value)
        return value

    @field_validator("account_id")
    @classmethod
    def validate_account_id(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("account_id must be nonempty and have no surrounding whitespace")
        return value


current_caller: ContextVar[CallerIdentity | None] = ContextVar(
    "mcp_caller", default=None,
)


class CallerIdentityError(PermissionError):
    """The operation requires an authenticated platform caller."""


def require_caller() -> CallerIdentity:
    caller = current_caller.get()
    if caller is None:
        raise CallerIdentityError("An authenticated platform caller is required")
    return caller


def validate_mcp_secret(secret: str) -> None:
    if len(secret.encode("utf-8")) < 32 or not secret.strip():
        raise ValueError("MCP_AUTH_SECRET must contain at least 32 bytes of random secret material")


def issue_mcp_token(secret: str, caller: CallerIdentity | None) -> str:
    validate_mcp_secret(secret)

    now = int(time.time())
    return jwt.encode(
        {
            "iss": _ISSUER,
            "aud": _AUDIENCE,
            "iat": now,
            "exp": now + _TOKEN_LIFETIME_SECONDS,
            "caller": caller.model_dump() if caller is not None else None,
        },
        secret,
        algorithm="HS256",
    )


def verify_mcp_token(secret: str, token: str) -> CallerIdentity | None:
    claims = jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        issuer=_ISSUER,
        audience=_AUDIENCE,
        options={"require": ["iss", "aud", "iat", "exp"], "strict_aud": True},
    )

    issued, expires = claims["iat"], claims["exp"]
    if (
        type(issued) is not int
        or type(expires) is not int
        or not 0 < expires - issued <= _TOKEN_LIFETIME_SECONDS
        or "caller" not in claims
    ):
        raise jwt.InvalidTokenError("Invalid MCP credential claims")

    caller = claims["caller"]
    return CallerIdentity.model_validate(caller) if caller is not None else None


class McpCallerAuth(httpx.Auth):
    def __init__(self, secret: str):
        validate_mcp_secret(secret)
        self._secret = secret

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        # Discovery has no caller; the server must reject tool execution in that context.
        request.headers["Authorization"] = (
            f"Bearer {issue_mcp_token(self._secret, current_caller.get())}"
        )
        yield request
