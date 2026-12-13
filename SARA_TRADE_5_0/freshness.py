"""Quote freshness: never substitute local clock for exchange timestamp."""
import time
from datetime import datetime

def age_seconds(value, now=None):
    try:
        n=float(value)
        if n>1e12: n/=1000
    except (TypeError,ValueError):
        try:
            d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            if d.tzinfo is None: return None
            n=d.timestamp()
        except ValueError: return None
    age=(time.time() if now is None else now)-n
    return age if 0<=age else None
