from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


@dataclass(slots=True)
class AppConfig:
    project_root: Path
    imap_host: str
    imap_port: int
    imap_username_env_var: str
    imap_password_env_var: str
    sent_folder: str
    drafts_folder: str
    inbox_folder: str
    cooldown_days_exact_email: int
    cooldown_days_same_domain: int
    cooldown_days_same_org: int
    default_from_name: str
    default_from_email_env_var: str
    llm_models: list[str]
    draft_output_dir: Path
    log_file: Path
    discovery_user_agent: str
    discovery_timeout_seconds: int
    discovery_max_pages_per_keyword: int
    discovery_search_result_pages: int
    discovery_follow_link_limit: int
    discovery_allowed_domains: list[str]
    discovery_blocked_domains: list[str]
    discovery_keywords_default: list[str]
    discovery_allowed_subcategories: set[str]
    discovery_require_email: bool
    discovery_require_recent_influencers: bool
    discovery_influencer_recent_days: int
    plus_address_domains: set[str]
    same_domain_review_excluded_domains: set[str]
    scoring_rules: dict[str, Any]
    discovery_use_llm_relevance: bool = False
    llm_models_discovery: list[str] = field(default_factory=lambda: ["gemini:gemini-3.1-flash-lite", "gemini:gemini-2.5-flash-lite", "gemini:gemini-2.5-flash"])
    llm_models_reply_classification: list[str] = field(default_factory=lambda: ["groq:llama-3.1-8b-instant", "gemini:gemini-2.5-flash-lite", "gemini:gemini-2.5-flash"])
    discovery_llm_daily_budget_requests: int = 25
    discovery_target_active_orgs: int = 75
    discovery_high_water_active_orgs: int = 90
    discovery_max_active_emails_per_org: int = 3

    @property
    def data_dir(self) -> Path:
        return self.project_root / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "outreach_engine.db"

    @property
    def default_from_email(self) -> str:
        return require_env(self.default_from_email_env_var)

    @property
    def imap_username(self) -> str:
        return require_env(self.imap_username_env_var)

    @property
    def imap_password(self) -> str:
        return require_env(self.imap_password_env_var)


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _resolve_env_placeholders(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        return os.getenv(value[2:-1], "")
    if isinstance(value, list):
        return [_resolve_env_placeholders(item) for item in value]
    if isinstance(value, dict):
        return {key: _resolve_env_placeholders(item) for key, item in value.items()}
    return value


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    config_file = Path(config_path).resolve()
    project_root = config_file.parent
    load_dotenv(project_root / ".env")

    raw = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    raw = _resolve_env_placeholders(raw)

    imap_host = str(raw.get("imap_host") or os.getenv("IMAP_HOST", "")).strip()
    imap_port = int(raw.get("imap_port") or os.getenv("IMAP_PORT", 993))

    return AppConfig(
        project_root=project_root,
        imap_host=imap_host,
        imap_port=imap_port,
        imap_username_env_var=raw["imap_username_env_var"],
        imap_password_env_var=raw["imap_password_env_var"],
        sent_folder=raw["sent_folder"],
        drafts_folder=raw["drafts_folder"],
        inbox_folder=raw.get("inbox_folder", "INBOX"),
        cooldown_days_exact_email=int(raw["cooldown_days_exact_email"]),
        cooldown_days_same_domain=int(raw["cooldown_days_same_domain"]),
        cooldown_days_same_org=int(raw["cooldown_days_same_org"]),
        default_from_name=raw["default_from_name"],
        default_from_email_env_var=raw["default_from_email_env_var"],
        llm_models=list(raw.get("llm_models", ["gemini:gemini-2.5-flash-lite", "gemini:gemini-2.5-flash", "groq:openai/gpt-oss-20b"])),
        llm_models_reply_classification=list(
            raw.get("llm_models_reply_classification", ["groq:llama-3.1-8b-instant", "gemini:gemini-2.5-flash-lite", "gemini:gemini-2.5-flash"])
        ),
        draft_output_dir=(project_root / raw["draft_output_dir"]).resolve(),
        log_file=(project_root / raw["log_file"]).resolve(),
        discovery_user_agent=raw["discovery_user_agent"],
        discovery_timeout_seconds=int(raw["discovery_timeout_seconds"]),
        discovery_max_pages_per_keyword=int(raw["discovery_max_pages_per_keyword"]),
        discovery_search_result_pages=int(raw.get("discovery_search_result_pages", 1)),
        discovery_follow_link_limit=int(raw.get("discovery_follow_link_limit", 3)),
        discovery_allowed_domains=[item.lower() for item in raw.get("discovery_allowed_domains", [])],
        discovery_blocked_domains=[item.lower() for item in raw.get("discovery_blocked_domains", [])],
        discovery_keywords_default=list(raw.get("discovery_keywords_default", [])),
        discovery_allowed_subcategories={
            item.lower() for item in raw.get("discovery_allowed_subcategories", [])
        },
        discovery_require_email=bool(raw.get("discovery_require_email", True)),
        discovery_require_recent_influencers=bool(raw.get("discovery_require_recent_influencers", True)),
        discovery_influencer_recent_days=int(raw.get("discovery_influencer_recent_days", 183)),
        plus_address_domains={item.lower() for item in raw.get("plus_address_domains", [])},
        same_domain_review_excluded_domains={
            item.lower() for item in raw.get("same_domain_review_excluded_domains", [])
        },
        scoring_rules=raw["scoring_rules"],
        discovery_use_llm_relevance=bool(raw.get("discovery_use_llm_relevance", False)),
        llm_models_discovery=list(raw.get("llm_models_discovery", ["gemini:gemini-3.1-flash-lite", "gemini:gemini-2.5-flash-lite", "gemini:gemini-2.5-flash"])),
        discovery_llm_daily_budget_requests=int(raw.get("discovery_llm_daily_budget_requests", 25)),
        discovery_target_active_orgs=int(raw.get("discovery_target_active_orgs", 75)),
        discovery_high_water_active_orgs=int(raw.get("discovery_high_water_active_orgs", 90)),
        discovery_max_active_emails_per_org=int(raw.get("discovery_max_active_emails_per_org", 3)),
    )
