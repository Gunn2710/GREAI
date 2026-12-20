"""Ordinary settings (GRE_*). Secrets (database URL, API keys) are in
app/secrets_config.py; both read the same root .env."""
import json
import os
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.secrets_config import ROOT_ENV_FILE, env_file


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, env_prefix="GRE_", extra="ignore")

    # "dev": the user id comes from the X-Dev-User header (default "dev-user").
    # Anyone can claim any user, so it is for local use only and must be
    # chosen explicitly (GRE_AUTH_MODE=dev).
    # "clerk": verify the Clerk session JWT from the Authorization header.
    auth_mode: Literal["dev", "clerk"] = "clerk"
    clerk_jwks_url: str | None = None  # https://<your-clerk-domain>/.well-known/jwks.json
    clerk_issuer: str | None = None    # https://<your-clerk-domain>
    # Origins allowed to use session tokens (the token's `azp` claim), e.g.
    # ["http://localhost:5173", "https://your-app.com"]. Empty = don't check.
    clerk_authorized_parties: list[str] = []
    # Who may use the app (Clerk mode):
    # "invite": only the emails in GRE_ALLOWED_EMAILS.
    # "open":   anyone who signs up with Clerk. New people start on Free.
    # "paused": everyone who already has an account, and nobody new.
    signup: Literal["invite", "open", "paused"] = "invite"
    # Approved accounts, for "invite". Empty = any signed-in Clerk user.
    # e.g. GRE_ALLOWED_EMAILS=["you@example.com"]
    allowed_emails: list[str] = []
    # Clerk user ids that are always active admins, whatever the database says,
    # e.g. GRE_ADMIN_USER_IDS=["user_2abc"]. Ids, not emails: an email can be
    # claimed by whoever signs up with it.
    admin_user_ids: Annotated[list[str], NoDecode] = []

    # Claude. The API key is a secret: see app/secrets_config.py.
    ai_enabled: bool = True
    claude_model: str = "claude-opus-5-5"
    claude_fallbacks: bool = True  # server-side refusal fallbacks
    # Claude requests per day (UTC) on the complimentary tier: coach messages,
    # mnemonics and graded sentences. 0 turns the limit off. The other tiers'
    # limits are in app/services/tiers.py.
    ai_daily_limit: int = 60
    # Claude requests per day (UTC) for all free accounts together. 0 = no AI on Free.
    ai_free_daily_total: int = 200

    # Public address of the MCP server (app/mcp_server.py), which lets an outside
    # agent read a student's progress: https://<your-app>/api/mcp. Agents must use
    # exactly this address. Unset = the MCP server is off.
    mcp_url: str | None = None

    cors_origins: list[str] = ["http://localhost:5173"]
    default_daily_new_words: int = 10
    seed_on_startup: bool = True

    @field_validator("admin_user_ids", mode="before")
    @classmethod
    def _admin_ids(cls, value: object) -> object:
        """A JSON list, or ids separated by commas. A typo here must not stop the app for everyone."""
        if not isinstance(value, str):
            return value
        try:
            ids = json.loads(value)
        except ValueError:
            ids = value.split(",")
        return [str(i).strip(" []\"'") for i in (ids if isinstance(ids, list) else [ids]) if str(i).strip(" []\"'")]

    @field_validator("mcp_url")
    @classmethod
    def _mcp_address(cls, url: str | None) -> str | None:
        if not url:
            return None
        if not url.startswith(("https://", "http://localhost:", "http://127.0.0.1:")) or not url.endswith("/api/mcp"):
            raise ValueError("GRE_MCP_URL must look like https://<your-app>/api/mcp (http only on localhost)")
        return url

    @model_validator(mode="after")
    def _locked_down_on_vercel(self) -> "Settings":
        """A deployment is on the open internet: refuse to start unless people have to
        sign in with Clerk, and it's been decided who may (a list, or GRE_SIGNUP)."""
        if not os.environ.get("VERCEL"):
            return self
        problems = []
        if self.auth_mode != "clerk":
            problems.append("GRE_AUTH_MODE must be clerk")
        if not self.clerk_jwks_url or not self.clerk_issuer:
            problems.append("GRE_CLERK_JWKS_URL and GRE_CLERK_ISSUER must be set")
        if self.signup == "invite" and not [e for e in self.allowed_emails if e.strip()]:
            problems.append("GRE_ALLOWED_EMAILS must list the approved accounts (or set GRE_SIGNUP=open)")
        if problems:
            raise ValueError("Unsafe settings for a Vercel deployment: " + "; ".join(problems))
        # Clerk tokens name the site they were issued for; accept this
        # deployment's own Vercel URLs on top of any configured domains.
        own = [f"https://{os.environ[k]}" for k in
               ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_BRANCH_URL", "VERCEL_URL") if os.environ.get(k)]
        self.clerk_authorized_parties = list(dict.fromkeys([*self.clerk_authorized_parties, *own]))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings(_env_file=env_file())
