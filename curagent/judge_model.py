"""Small hashed linear judge. CPU-only, standard library."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from pathlib import Path

LABELS = ("supported", "partial", "unsupported")
_TOKEN = re.compile(r"[A-Za-z0-9]+")
_DIM = 1 << 16


def pack_text(entity_id: str, kind: str, name: str, claim: str, text: str) -> str:
    return (
        f"ENTITY {entity_id}\n"
        f"KIND {kind}\n"
        f"NAME {name}\n"
        f"CLAIM {claim}\n"
        f"TEXT {text}"
    )


def cue_flags(entity_id: str, name: str, text: str) -> dict[str, float]:
    lowered = text.casefold()
    name_l = name.casefold()
    entity_l = entity_id.casefold()
    return {
        "name_in_text": 1.0 if name_l and name_l in lowered else 0.0,
        "entity_in_text": 1.0 if entity_l and entity_l in lowered else 0.0,
        "bind_cue": 1.0 if re.search(r"bind|target|affinit|ligand|inhibitor|uptake|transport", lowered) else 0.0,
        "study_cue": 1.0 if re.search(r"patient|cohort|pet|spect|imaging|staging", lowered) else 0.0,
        "biomarker_cue": 1.0 if re.search(r"\bpsa\b|biomarker|serum psa", lowered) else 0.0,
        "compare_cue": 1.0 if re.search(r"versus| vs\.? |compared with|comparison", lowered) else 0.0,
    }


def featurize(entity_id: str, kind: str, name: str, claim: str, text: str, dim: int = _DIM) -> dict[int, float]:
    packed = pack_text(entity_id, kind, name, claim, text)
    feats: dict[int, float] = {}
    tokens = [tok.casefold() for tok in _TOKEN.findall(packed)]
    for tok in tokens:
        _add(feats, f"w:{tok}", dim)
    for left, right in zip(tokens, tokens[1:]):
        _add(feats, f"b:{left}_{right}", dim)
    for key, value in cue_flags(entity_id, name, text).items():
        if value:
            _add(feats, f"c:{key}", dim, value)
    _add(feats, f"k:{kind}", dim)
    return feats


def _add(feats: dict[int, float], key: str, dim: int, value: float = 1.0) -> None:
    digest = hashlib.sha1(key.encode("utf-8")).digest()
    index = int.from_bytes(digest[:4], "little") % dim
    feats[index] = feats.get(index, 0.0) + value


class JudgeModel:
    def __init__(self, dim: int = _DIM, labels: tuple[str, ...] = LABELS) -> None:
        self.dim = dim
        self.labels = labels
        self.weights = [[0.0] * dim for _ in labels]
        self.bias = [0.0] * len(labels)

    def scores(self, feats: dict[int, float]) -> list[float]:
        out = []
        for index, label_weights in enumerate(self.weights):
            total = self.bias[index]
            for key, value in feats.items():
                total += label_weights[key] * value
            out.append(total)
        return out

    def predict_proba(self, feats: dict[int, float]) -> list[float]:
        raw = self.scores(feats)
        peak = max(raw)
        exps = [math.exp(score - peak) for score in raw]
        total = sum(exps) or 1.0
        return [value / total for value in exps]

    def predict(self, entity_id: str, kind: str, name: str, claim: str, text: str) -> dict:
        feats = featurize(entity_id, kind, name, claim, text, self.dim)
        proba = self.predict_proba(feats)
        best = max(range(len(self.labels)), key=lambda i: proba[i])
        verdict = self.labels[best]
        flags = cue_flags(entity_id, name, text)
        role_ok = verdict != "unsupported" and flags["name_in_text"] == 1.0
        relation_ok = True if kind == "disease" else flags["bind_cue"] == 1.0 or verdict == "supported"
        return {
            "verdict": verdict,
            "relation_ok": relation_ok,
            "role_ok": role_ok,
            "reason": f"linear judge p={proba[best]:.2f}",
            "proba": {label: proba[i] for i, label in enumerate(self.labels)},
        }

    def fit(
        self,
        rows: list[dict],
        epochs: int = 8,
        lr: float = 0.15,
        seed: int = 0,
    ) -> list[float]:
        rng = random.Random(seed)
        counts = {label: 0 for label in self.labels}
        for row in rows:
            counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
        total = max(1, len(rows))
        class_weight = {
            label: total / (len(self.labels) * max(1, counts[label])) for label in self.labels
        }
        history = []
        order = list(range(len(rows)))
        for _ in range(epochs):
            rng.shuffle(order)
            loss = 0.0
            for index in order:
                row = rows[index]
                feats = featurize(
                    row["entity_id"], row["kind"], row["name"], row["claim"], row["text"], self.dim
                )
                proba = self.predict_proba(feats)
                target = self.labels.index(row["verdict"])
                weight = class_weight[row["verdict"]]
                loss -= weight * math.log(max(proba[target], 1e-12))
                for label_i, label in enumerate(self.labels):
                    grad = (proba[label_i] - (1.0 if label_i == target else 0.0)) * weight
                    self.bias[label_i] -= lr * grad
                    for key, value in feats.items():
                        self.weights[label_i][key] -= lr * grad * value
            history.append(loss / total)
        return history

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "dim": self.dim,
            "labels": list(self.labels),
            "bias": self.bias,
            "weights": self.weights,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "JudgeModel":
        payload = json.loads(path.read_text(encoding="utf-8"))
        model = cls(dim=int(payload["dim"]), labels=tuple(payload["labels"]))
        model.bias = list(payload["bias"])
        model.weights = [list(row) for row in payload["weights"]]
        return model
