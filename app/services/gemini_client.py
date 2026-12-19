"""Build Google Gemini client from .env settings (no terminal exports needed)."""
from google import genai
from app.config import settings


def gemini_client():
    if not settings.google_api_key:
        raise ValueError("Set GOOGLE_API_KEY in .env")
    return genai.Client(api_key=settings.google_api_key)