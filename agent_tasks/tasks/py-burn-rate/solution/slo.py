"""SLO burn-rate helpers."""


def burn_rate(errors: int, total: int, window_minutes: float, slo: float,
              period_days: float = 30.0) -> float:
    """Error ratio in the window divided by the error budget ratio of that window."""
    if not 0 < slo < 1:
        raise ValueError("slo must be between 0 and 1")
    if window_minutes <= 0 or period_days <= 0:
        raise ValueError("window and period must be positive")
    if errors < 0 or total < 0 or errors > total:
        raise ValueError("errors must be between 0 and total")
    if total == 0:
        return 0.0
    budget = (1.0 - slo) * (window_minutes / (period_days * 1440.0))
    return (errors / total) / budget
