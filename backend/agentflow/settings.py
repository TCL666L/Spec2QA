from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', env_file_encoding='utf-8-sig', extra='ignore')

    llm_provider: Literal['deepseek', 'openai-compatible'] = 'deepseek'
    deepseek_api_key: SecretStr = SecretStr('')
    deepseek_base_url: AnyHttpUrl = AnyHttpUrl('https://api.deepseek.com')
    deepseek_model: str = 'deepseek-flash'
    compatible_api_key: SecretStr = SecretStr('')
    compatible_base_url: AnyHttpUrl = AnyHttpUrl('https://api.openai.com/v1')
    compatible_model: str = 'gpt-4.1-mini'

    browser_llm_provider: Literal['inherit', 'deepseek', 'openai-compatible'] = 'inherit'
    browser_use_vision: bool = False
    browser_allowed_domains: str = 'example.com'
    qa_form_endpoints: str = ''
    browser_executable_path: Path | None = None
    browser_max_steps: int = Field(8, ge=1, le=25)
    browser_max_failures: int = Field(2, ge=1, le=4)
    model_timeout_seconds: int = Field(35, ge=5, le=120)
    model_max_retries: int = Field(1, ge=0, le=2)
    task_timeout_seconds: int = Field(180, ge=5, le=600)
    smart_timeout_seconds: int = Field(300, ge=30, le=600)
    github_api_token: SecretStr = SecretStr('')
    tavily_api_key: SecretStr = SecretStr('')
    kb_embedding_provider: Literal['local', 'openai-compatible'] = 'local'
    kb_embedding_base_url: AnyHttpUrl = AnyHttpUrl('https://api.openai.com/v1')
    kb_embedding_model: str = 'text-embedding-3-small'
    kb_embedding_api_key: SecretStr = SecretStr('')
    kb_top_k: int = Field(8, ge=1, le=12)
    kb_min_similarity: float = Field(0.45, ge=0, le=1)
    feishu_enabled: bool = False
    feishu_app_id: SecretStr = SecretStr('')
    feishu_app_secret: SecretStr = SecretStr('')
    feishu_bot_name: str = 'Spec2QA'
    feishu_allowed_open_ids: SecretStr = SecretStr('')
    feishu_allowed_chat_ids: SecretStr = SecretStr('')
    feishu_demo_knowledge_base_id: str = ''
    feishu_max_concurrent: int = Field(1, ge=1, le=2)
    feishu_user_hourly_limit: int = Field(5, ge=1, le=200)
    feishu_hourly_limit: int = Field(20, ge=1, le=500)
    data_dir: Path = ROOT / 'data'

    @model_validator(mode='after')
    def protect_model_urls(self) -> 'Settings':
        for url in (self.deepseek_base_url, self.compatible_base_url, self.kb_embedding_base_url):
            if url.username or url.password or url.query or url.fragment:
                raise ValueError('Model base URLs must not contain credentials, queries or fragments')
        return self
