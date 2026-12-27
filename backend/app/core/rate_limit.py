from collections import defaultdict
from datetime import date, timezone
from datetime import datetime


class DailyRateLimiter:
    """Zero-DB in-memory daily limiter for IP caps and global AI safety cap."""

    def __init__(self, per_ip_limit: int = 5, global_ai_limit: int = 100) -> None:
        self.per_ip_limit = per_ip_limit
        self.global_ai_limit = global_ai_limit
        self._day: date = datetime.now(timezone.utc).date()
        self._ip_counts: dict[str, int] = defaultdict(int)
        self._ai_count: int = 0

    def _roll_day_if_needed(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._day:
            self._day = today
            self._ip_counts.clear()
            self._ai_count = 0

    def check_and_increment_ip(self, ip: str) -> bool:
        self._roll_day_if_needed()
        if self._ip_counts[ip] >= self.per_ip_limit:
            return False
        self._ip_counts[ip] += 1
        return True

    def can_use_ai(self) -> bool:
        self._roll_day_if_needed()
        return self._ai_count < self.global_ai_limit

    def record_ai_call(self) -> None:
        self._roll_day_if_needed()
        self._ai_count += 1
