"""LoRa time on air."""


def airtime_ms(sf: int, bandwidth_khz: float, coding_rate: int, payload: int,
               preamble: int = 8, explicit_header: bool = True, crc: bool = True) -> float:
    tsym = (2 ** sf) / bandwidth_khz
    return (preamble + payload * coding_rate) * tsym
