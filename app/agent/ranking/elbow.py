"""Adaptive table-score cutoff from ElbowHop (arXiv:2611.20979, equations 2-5)."""

import math


def _bend(scores: list[float], width: int) -> int:
    left = width // 2
    padded = [scores[0]] * left + scores + [scores[-1]] * (width - 1 - left)
    running = sum(padded[:width])
    smoothed = [running / width]
    for i in range(1, len(scores)):
        running += padded[i + width - 1] - padded[i - 1]
        smoothed.append(running / width)
    slope = (smoothed[-1] - smoothed[0]) / (len(scores) - 1)
    # All chord distances have the same denominator; max keeps the earliest tie.
    return max(range(len(scores)), key=lambda i: abs(smoothed[0] + slope * i - smoothed[i]))


def elbow_threshold(scores: list[float], alpha: float) -> float:
    if not scores or not all(map(math.isfinite, scores)):
        raise ValueError("expected finite, nonempty table scores")
    if not math.isfinite(alpha) or alpha <= 0:
        raise ValueError("alpha must be finite and positive")
    scores = sorted(scores, reverse=True)
    if scores[0] == scores[-1]:
        return scores[0]
    width = max(3, len(scores).bit_length() - 1)
    bend = (_bend(scores, width) + _bend(scores, 2 * width - 1)) // 2
    index = int(min(len(scores) - 1, max(1, alpha * bend)))
    pivot = scores[index]
    return max(scores[-1], min(scores[0], pivot - (scores[0] - pivot) * (alpha - 1)))
