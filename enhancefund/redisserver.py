import os

import redis
from dotenv import load_dotenv

load_dotenv()

# Credentials come from .env (REDIS_HOST, REDIS_PORT, REDIS_USERNAME, REDIS_PASSWORD) - never hardcode them.
r = redis.Redis(
    host=os.getenv('REDIS_HOST', 'localhost'),
    port=int(os.getenv('REDIS_PORT', '6379')),
    decode_responses=True,
    username=os.getenv('REDIS_USERNAME') or None,
    password=os.getenv('REDIS_PASSWORD') or None,
)

def set_cache_value(key, value, timeout=60*15):
    """
    Set a value in the Redis cache.

    :param key: The key to set in the cache.
    :param value: The value to set in the cache.
    :param timeout: The time (in seconds) to keep the value in the cache (default is 15 minutes).
    """
    # Using the Redis client to set the value with an expiration
    r.setex(key, timeout, value)

def get_value_view(request):
    value = r.get(request)  # Use the Redis client to get the value directly

    if value:
        return {'key': request, 'value': value}
    return None

