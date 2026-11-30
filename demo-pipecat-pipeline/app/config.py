import os

from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # Twilio
    TWILIO_ACCOUNT_SID: str
    TWILIO_AUTH_TOKEN: str
    TWILIO_PHONE_NUMBER: str

    # Sarvam.ai
    SARVAM_API_KEY: str
    SARVAM_LANGUAGE: str = "hi-IN"

    # Deepgram
    DEEPGRAM_API_KEY: str = ""

    # ElevenLabs
    ELEVENLABS_API_KEY: str = ""
    ELEVENLABS_PHONE_NUMBER_ID: str = ""
    ELEVENLABS_WEBHOOK_SECRET: str = ""

    # LLM
    LLM_PROVIDER: str = "openai"  # "openai" or "claude"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-5.4"
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-sonnet-4-6"

    # MongoDB
    MONGODB_URI: str = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
    MONGODB_DB_NAME: str = os.getenv("MONGODB_DB_NAME", "voice_ai")

    #LiveKit
    LIVEKIT_API_KEY: str = ""
    LIVEKIT_API_SECRET: str = ""
    LIVEKIT_URL : str = ""
    ASTERISK_IP : str = "43.204.161.211" 
    SIP_OUTBOUND_TRUNK_ID : str = "outbound-trunk"

    #AWS
    AWS_REGION : str
    AWS_ACCESS_KEY_ID : str
    AWS_SECRET_ACCESS_KEY : str
    AWS_S3_BUCKET_NAME : str

    # App
    BASE_URL: str
    PORT: int = 8000

    SYSTEM_PROMPT: str = (
        "You are a helpful AI voice assistant. Keep your responses concise, "
        "clear, and conversational. Avoid markdown or bullet points — speak naturally."
    )

    JWT_SECRET: str = "change-me-in-production-use-32-random-bytes"
    JWT_EXPIRY_HOURS: int = 8
    BYPASS_AUTH_ORIGINS: str = ""  # comma-separated origins that skip auth

    PINECONE_API_KEY : str
    PINECONE_INDEX_NAME : str = "my-knowledge-base"
    RAG_TOP_K : int = 5
    RAG_SCORE_THRESHOLD : float = 0.50
    RAG_MAX_CONTEXT_CHARS : int = 1200

    model_config = {"env_file": ".env", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
