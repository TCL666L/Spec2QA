"""Adapted from Agent Service Toolkit src/core/llm.py (MIT)."""

from dataclasses import dataclass
from functools import cache

from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from agentflow.settings import Settings


class TaskError(Exception):
    """A message deliberately written for display in the workbench."""


@dataclass(frozen=True)
class ModelProfile:
    provider: str
    model: str
    base_url: str
    api_key: SecretStr
    key_name: str
    timeout: int
    retries: int

    def require_key(self) -> None:
        if not self.api_key.get_secret_value().strip():
            raise TaskError(f'请在 .env 中设置 {self.key_name}，然后重启服务。')


def get_profile(settings: Settings, *, browser: bool = False) -> ModelProfile:
    provider = settings.llm_provider
    if browser and settings.browser_llm_provider != 'inherit':
        provider = settings.browser_llm_provider
    if provider == 'deepseek':
        model, url, key = settings.deepseek_model, settings.deepseek_base_url, settings.deepseek_api_key
        key_name = 'DEEPSEEK_API_KEY'
    else:
        model, url, key = settings.compatible_model, settings.compatible_base_url, settings.compatible_api_key
        key_name = 'COMPATIBLE_API_KEY'
    return ModelProfile(provider, model, str(url), key, key_name, settings.model_timeout_seconds, settings.model_max_retries)


@cache
def get_model(profile: ModelProfile, *, streaming: bool = True) -> ChatOpenAI:
    # Preserve the toolkit's cached OpenAI-compatible model factory and streaming option.
    profile.require_key()
    return ChatOpenAI(
        model=profile.model,
        streaming=streaming,
        base_url=profile.base_url,
        api_key=profile.api_key,
        timeout=profile.timeout,
        max_retries=profile.retries,
        use_responses_api=False,
        extra_body={'thinking': {'type': 'disabled'}} if profile.provider == 'deepseek' else None,
    )
