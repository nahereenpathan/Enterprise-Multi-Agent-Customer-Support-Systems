from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Google Gemini (replaces AWS Bedrock from the video)
    google_api_key: str = ''
    gemini_chat_model: str = 'gemini-3.8-flash'
    gemini_embed_model: str = 'gemini-embedding-2'
    gemini_embed_dim: int = 768

    # Pinecone
    pinecone_api_key: str = ''
    pinecone_index: str = 'enterprise-multi-agent'
    pinecone_cloud: str = 'aws'
    pinecone_region: str = 'us-east-1'

    # PostgreSQL
    database_url: str = ''

    # Rius observability
    rius_api_key: str = ''
    rius_service_name: str = 'enterprise-multi-agent'
    rius_capture_content: bool = False

    # NeMo Guardrails
    enable_nemo: bool = True

    model_config = SettingsConfigDict(env_file='.env', extra='ignore')


settings = Settings()
