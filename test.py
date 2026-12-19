from app.config import settings

print(settings.google_api_key[:6] + "...")

from app.db import init

init()
print("Tables created")