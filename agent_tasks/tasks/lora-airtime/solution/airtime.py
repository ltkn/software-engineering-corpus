"""LoRa time on air."""

import math


def airtime_ms(sf: int, bandwidth_khz: float, coding_rate: int, payload: int,
               preamble: int = 8, explicit_header: bool = True, crc: bool = True) -> float:
    """LoRa time on air in milliseconds (Semtech AN1200.13)."""
    if not 5 <= sf <= 12:
        raise ValueError("sf must be 5..12")
    if bandwidth_khz <= 0 or coding_rate not in (1, 2, 3, 4) or payload < 0 or preamble < 0:
        raise ValueError("bad radio or frame setting")
    tsym = (2 ** sf) / bandwidth_khz
    de = 1 if tsym > 16.0 else 0
    header = 0 if explicit_header else 1
    crc_bit = 16 if crc else 0
    num = 8 * payload - 4 * sf + 28 + crc_bit - 20 * header
    den = 4 * (sf - 2 * de)
    symbols = 8 + max(math.ceil(num / den) * coding_rate, 0)
    return (preamble + 4.25 + symbols) * tsym
