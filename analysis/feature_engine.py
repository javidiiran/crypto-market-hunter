"""Deterministic, dependency-light features computed from closed OHLCV bars."""
from __future__ import annotations

from math import sqrt


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def _rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    gains, losses = [], []
    for a, b in zip(closes[-period-1:-1], closes[-period:]):
        change = b - a
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _atr(bars: list[dict], period: int = 14) -> float | None:
    if len(bars) <= period:
        return None
    trs = []
    for prev, cur in zip(bars[-period-1:-1], bars[-period:]):
        high, low, prev_close = cur["high"], cur["low"], prev["close"]
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    return sum(trs) / len(trs) if trs else None


def build_features(bars: list[dict]) -> dict | None:
    if len(bars) < 35:
        return None
    closes = [b["close"] for b in bars]
    volumes = [b["volume"] for b in bars]
    current = bars[-1]
    close = closes[-1]
    if close <= 0:
        return None

    def ret(n: int) -> float | None:
        if len(closes) <= n or closes[-n-1] == 0:
            return None
        return (close / closes[-n-1] - 1.0) * 100.0

    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd_line = [a-b for a,b in zip(ema12, ema26)]
    signal_line = _ema(macd_line, 9)
    macd_hist = macd_line[-1] - signal_line[-1]
    sample_volumes = volumes[-21:-1]
    avg_volume = sum(sample_volumes) / len(sample_volumes) if sample_volumes else 0.0
    variance = (sum((v-avg_volume)**2 for v in sample_volumes) / len(sample_volumes)) if sample_volumes else 0.0
    volume_std = sqrt(variance)
    last20 = closes[-20:]
    mean20 = sum(last20) / len(last20)
    std20 = sqrt(sum((v-mean20)**2 for v in last20) / len(last20))
    atr = _atr(bars)
    return {
        "close": close,
        "return_5m_pct": ret(1),
        "return_15m_pct": ret(3),
        "return_30m_pct": ret(6),
        "return_1h_pct": ret(12),
        "volume": current["volume"],
        "volume_ratio_20": (current["volume"] / avg_volume) if avg_volume > 0 else None,
        "volume_zscore_20": ((current["volume"]-avg_volume)/volume_std) if volume_std > 0 else None,
        "rsi_14": _rsi(closes, 14),
        "atr_14": atr,
        "atr_pct": (atr/close*100.0) if atr is not None else None,
        "ema12": ema12[-1],
        "ema26": ema26[-1],
        "macd": macd_line[-1],
        "macd_signal": signal_line[-1],
        "macd_histogram": macd_hist,
        "bollinger_width_pct": ((4.0*std20/mean20)*100.0) if mean20 else None,
        "candle_range_pct": ((current["high"]-current["low"])/close*100.0),
        "body_pct": ((current["close"]-current["open"])/current["open"]*100.0) if current["open"] else None,
    }
