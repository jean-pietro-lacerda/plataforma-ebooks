from pathlib import Path

from pydantic import HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str | None = None
    migrations_database_url: str | None = None

    gutendex_base_url: HttpUrl = HttpUrl("https://gutendex.com")

    cors_origins: str = ""
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""

    news_upload_dir: str = "/workspace/storage/uploads"

    jwt_secret_key: str | None = None
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30

    model_config = SettingsConfigDict(
        env_file=(Path("/workspace/.env"), Path(__file__).resolve().parents[3] / ".env"),
        env_file_encoding="utf-8-sig",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore"
    )


    @field_validator("gutendex_base_url")
    @classmethod
    def validate_gutendex_base_url(cls, url: HttpUrl) -> HttpUrl:
        if any(part is not None for part in (url.username, url.password, url.query, url.fragment)):
            raise ValueError("Use a URL base do Gutendex sem credenciais, query ou fragmento")
        return url


settings = Settings()