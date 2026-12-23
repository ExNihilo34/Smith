"""The old AnomalyFlagger benchmark, kept so nothing from version 1.0.0 of that project is lost.

It scores the original detector against a small labelled sample file. It has
nothing to do with watching the fleet; it only proves the maths still works.
"""

from __future__ import annotations

import csv
from pathlib import Path

from smith import core

SAMPLE = Path(__file__).resolve().parent / "data" / "sample_labelled.csv"


def load(path: Path = SAMPLE) -> tuple[list[float], list[int]]:
    values: list[float] = []
    labels: list[int] = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            values.append(float(row["value"]))
            labels.append(int(row["is_anomaly"]))
    return values, labels


def score(values: list[float], labels: list[int], window: int = 5, threshold: float = 3.0) -> dict:
    flagged = set(core.flag_anomalies(values, window=window, threshold=threshold))
    truth = {i for i, label in enumerate(labels) if label}
    hit = len(flagged & truth)
    precision = hit / len(flagged) if flagged else 0.0
    recall = hit / len(truth) if truth else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"rows": len(values), "labelled": len(truth), "flagged": len(flagged), "correct": hit,
            "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4)}


def run(path: Path | None = None, window: int = 5, threshold: float = 3.0) -> dict:
    values, labels = load(path or SAMPLE)
    return score(values, labels, window, threshold)
