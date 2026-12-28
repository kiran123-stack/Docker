import time
from collections import defaultdict, deque
from datetime import date, datetime, timezone


class DailyRateLimiter:
    """Zero-DB in-memory limiter guarding every cost-bearing operation.

    Tracks per-IP daily/minute extraction caps, per-IP daily AI caps,
    global daily extractions, global AI calls/day, global AI RPM, and
    global daily AI token budget. Resets daily counters at UTC midnight.
    """

    def __init__(
        self,
        per_ip_limit: int = 5,
        global_ai_limit: int = 100,
        *,
        per_ip_per_minute: int = 3,
        global_daily_extraction_limit: int = 250,
        ai_per_ip_limit: int = 3,
        global_ai_rpm_limit: int = 8,
        global_ai_token_limit: int = 150_000,
    ) -> None:
        self.per_ip_limit = per_ip_limit
        self.per_ip_per_minute = per_ip_per_minute
        self.global_daily_extraction_limit = global_daily_extraction_limit
        self.ai_per_ip_limit = ai_per_ip_limit
        self.global_ai_limit = global_ai_limit
        self.global_ai_rpm_limit = global_ai_rpm_limit
        self.global_ai_token_limit = global_ai_token_limit

        self._day: date = datetime.now(timezone.utc).date()
        self._ip_counts: dict[str, int] = defaultdict(int)
        self._ip_ai_counts: dict[str, int] = defaultdict(int)
        self._total_extractions: int = 0
        self._ai_count: int = 0
        self._ai_tokens: int = 0

        # Rolling 60-second monotonic windows
        self._ip_minute_times: dict[str, deque[float]] = defaultdict(deque)
        self._ai_minute_times: deque[float] = deque()

    def _roll_day_if_needed(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._day:
            self._day = today
            self._ip_counts.clear()
            self._ip_ai_counts.clear()
            self._total_extractions = 0
            self._ai_count = 0
            self._ai_tokens = 0

    def _prune_window(self, q: deque[float], now: float) -> None:
        cutoff = now - 60.0
        while q and q[0] <= cutoff:
            q.popleft()

    def check_and_increment_extraction(self, ip: str) -> tuple[bool, str | None]:
        """Check global daily, per-IP daily, and per-IP minute extraction limits."""
        self._roll_day_if_needed()
        now = time.monotonic()

        if self._total_extractions >= self.global_daily_extraction_limit:
            return (
                False,
                "Daily global extraction capacity reached. Please try again tomorrow.",
            )

        if self._ip_counts[ip] >= self.per_ip_limit:
            return (
                False,
                "Daily free extraction limit reached for your IP. Please try again tomorrow.",
            )

        ip_q = self._ip_minute_times[ip]
        self._prune_window(ip_q, now)
        if len(ip_q) >= self.per_ip_per_minute:
            return (
                False,
                "Too many requests per minute. Please wait a minute and try again.",
            )

        self._total_extractions += 1
        self._ip_counts[ip] += 1
        ip_q.append(now)
        return True, None

    def check_and_increment_ip(self, ip: str) -> bool:
        """Backward-compatible helper for callers expecting a bool."""
        allowed, _ = self.check_and_increment_extraction(ip)
        return allowed

    def can_use_ai(self, ip: str | None = None) -> tuple[bool, str | None]:
        """Check all AI cost caps: global daily calls, tokens, RPM, and per-IP daily."""
        self._roll_day_if_needed()
        now = time.monotonic()
        self._prune_window(self._ai_minute_times, now)

        if self._ai_count >= self.global_ai_limit:
            return False, "ai_global_daily_cap"
        if self._ai_tokens >= self.global_ai_token_limit:
            return False, "ai_global_token_cap"
        if len(self._ai_minute_times) >= self.global_ai_rpm_limit:
            return False, "ai_global_rpm_cap"
        if ip is not None and self._ip_ai_counts[ip] >= self.ai_per_ip_limit:
            return False, "ai_ip_daily_cap"
        return True, None

    def record_ai_call(self, ip: str | None = None) -> None:
        self._roll_day_if_needed()
        now = time.monotonic()
        self._prune_window(self._ai_minute_times, now)
        self._ai_count += 1
        self._ai_minute_times.append(now)
        if ip is not None:
            self._ip_ai_counts[ip] += 1

    def record_ai_tokens(self, tokens: int) -> None:
        self._roll_day_if_needed()
        if tokens > 0:
            self._ai_tokens += tokens

    def snapshot(self) -> dict[str, int]:
        """PII-free aggregate counters (no IPs stored in output)."""
        self._roll_day_if_needed()
        return {
            "total_extractions_today": self._total_extractions,
            "ai_calls_today": self._ai_count,
            "ai_tokens_today": self._ai_tokens,
        }
