from django.conf import settings
from django.core.cache import cache


def hit(key, limit, window_seconds):
    cache_key = f'thr:{key}'
    if cache.add(cache_key, 1, window_seconds):
        return True
    try:
        count = cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, window_seconds)
        return True
    return count <= limit


def peek_exceeded(key, limit):
    value = cache.get(f'thr:{key}')
    return bool(value and value > limit)


def reset(key):
    cache.delete(f'thr:{key}')


def client_ip(request):
    count = getattr(settings, 'TRUSTED_PROXY_COUNT', 0)
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if count > 0 and forwarded:
        parts = [part.strip() for part in forwarded.split(',') if part.strip()]
        if len(parts) >= count:
            return parts[-count]
        if parts:
            return parts[0]
    return request.META.get('REMOTE_ADDR', 'unknown')

