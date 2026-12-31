from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Google Gemini (replaces AWS Bedrock from the video)
    google_api_key: str = ''
    gemini_chat_model: str = 'gemini-3.8-flash'
    gemini_embed_model: str = 'gemini-embedding-2'
    gemini_embed_dim: int = 1024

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

    # Data seeding (set False in production once real data is connected)
    seed_demo_orders: bool = False
    seed_default_policies: bool = False

    # Security / Auth
    admin_api_key: str = ''
    customer_auth_required: bool = True
    session_secret: str = ''

    # Store API Adapter: 'postgres' | 'shopify' | 'woocommerce' | 'custom'
    store_provider: str = 'postgres'
    store_request_timeout: float = 15.0

    # Shopify Admin API
    shopify_store_domain: str = ''       # e.g. my-store.myshopify.com
    shopify_access_token: str = ''       # Admin API access token (shpat_...)
    shopify_api_version: str = '2025-01'

    # WooCommerce REST API (v3)
    woocommerce_url: str = ''            # e.g. https://my-store.com
    woocommerce_consumer_key: str = ''
    woocommerce_consumer_secret: str = ''

    # Custom REST API
    custom_store_base_url: str = ''      # e.g. https://api.my-store.com
    custom_store_api_key: str = ''       # Sent as Authorization: Bearer <key> (or custom header)
    custom_store_auth_header: str = 'Authorization'
    custom_store_auth_prefix: str = 'Bearer '
    custom_store_orders_path: str = '/orders'
    custom_store_order_path: str = '/orders/{order_id}'
    custom_store_refund_path: str = '/orders/{order_id}/refund'

    model_config = SettingsConfigDict(env_file='.env', extra='ignore')


settings = Settings()
