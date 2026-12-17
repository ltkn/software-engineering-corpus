"""SLO burn-rate helpers."""


def burn_rate(errors: int, total: int, window_minutes: float, slo: float,
              period_days: float = 30.0) -> float:
    return (errors / total) / (1 - slo)
