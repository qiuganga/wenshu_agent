from collections.abc import Iterable

from app.agent.ranking.normalization import safe_similarity_score


class RecallFusion:
    """Accumulate per-keyword entity ranks across embedding and search batch boundaries."""

    def __init__(self) -> None:
        self.peaks: dict[str, float] = {}
        self._votes: dict[str, float] = {}
        self._lists = 0

    def add(self, hits: Iterable[tuple[str, float]]) -> None:
        seen: set[str] = set()
        for name, raw_score in hits:
            score = safe_similarity_score(raw_score)
            self.peaks[name] = max(self.peaks.get(name, 0.0), score)
            if not name or not score or name in seen:
                continue
            # Several columns from a wide table must not buy it multiple votes.
            seen.add(name)
            rank = len(seen)
            self._votes[name] = self._votes.get(name, 0.0) + 1 / (2 + rank)
        if seen:
            self._lists += 1

    def consensus(self) -> dict[str, float]:
        if self._lists < 2:
            return {}
        # Normalize RRF by the best possible score (first place in every list).
        return {name: min(1.0, votes * 3 / self._lists) for name, votes in self._votes.items()}


def blend_scores(peaks: dict[str, float], consensus: dict[str, float], weight: float) -> dict[str, float]:
    if not consensus or not weight:
        return peaks
    return {
        name: (1 - weight) * safe_similarity_score(peak) + weight * safe_similarity_score(consensus.get(name, peak))
        for name, peak in peaks.items()
    }
