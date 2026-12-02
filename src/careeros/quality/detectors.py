"""Optional: score texts with open-source AI-text detectors (local, free, no account).

Install once (CPU-only PyTorch keeps it ~1 GB):
    pip install torch --index-url https://download.pytorch.org/whl/cpu
    pip install -e ".[detectors]"
Models download from Hugging Face on first use (cached afterwards).

These are a sanity check, not a verdict: detectors disagree, older ones miss modern
models, and they also flag some human writing (2026-12-02 test: one of the candidate's
own portfolio texts scored 0.30 on one detector). See docs/research/writing-and-screening.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DETECTORS = (
    ("fakespot-ai/roberta-base-ai-text-detection-v1", "classifier"),
    ("desklib/ai-text-detector-v1.01", "desklib"),
)


@dataclass(frozen=True)
class DetectorScore:
    detector: str
    p_ai: float


def available() -> bool:
    import importlib.util

    return all(importlib.util.find_spec(m) for m in ("torch", "transformers"))


def _desklib_class() -> Any:
    from torch import nn
    from transformers import AutoConfig, AutoModel, PreTrainedModel

    class DesklibModel(PreTrainedModel):  # type: ignore[misc]
        config_class = AutoConfig

        def __init__(self, config: Any) -> None:
            super().__init__(config)
            self.model = AutoModel.from_config(config)
            self.classifier = nn.Linear(config.hidden_size, 1)
            self.init_weights()

        def forward(self, input_ids: Any, attention_mask: Any) -> Any:
            h = self.model(input_ids, attention_mask=attention_mask)[0]
            m = attention_mask.unsqueeze(-1).expand(h.size()).float()
            return self.classifier((h * m).sum(1) / m.sum(1).clamp(min=1e-9))

    return DesklibModel


class Detectors:
    """Loads the models once; ``score(text)`` returns one P(AI) per detector."""

    def __init__(self) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self._torch = torch
        self._models: list[tuple[str, str, Any, Any]] = []
        for name, kind in DETECTORS:
            tok = AutoTokenizer.from_pretrained(name)
            if kind == "desklib":
                model = _desklib_class().from_pretrained(name).eval()
            else:
                model = AutoModelForSequenceClassification.from_pretrained(name).eval()
            self._models.append((name, kind, tok, model))

    def score(self, text: str) -> list[DetectorScore]:
        torch = self._torch
        out = []
        for name, kind, tok, model in self._models:
            with torch.no_grad():
                if kind == "desklib":
                    enc = tok(text, return_tensors="pt", truncation=True, max_length=768,
                              padding="max_length")  # fmt: skip
                    p = torch.sigmoid(model(enc["input_ids"], enc["attention_mask"])).item()
                else:
                    enc = tok(text, return_tensors="pt", truncation=True, max_length=512)
                    labels = {v.lower(): k for k, v in model.config.id2label.items()}
                    ai = labels.get("ai", labels.get("chatgpt", 1))
                    p = torch.softmax(model(**enc).logits, -1)[0, ai].item()
            out.append(DetectorScore(name.split("/")[-1], round(float(p), 3)))
        return out
