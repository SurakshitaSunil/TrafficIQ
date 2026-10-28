"""
gemma_classifier.py — inference wrapper for Model B: google/gemma-3-270m + the LoRA
adapters and classification head saved by finetune_gemma.py (checkpoints/finetune_gemma.pt).

The checkpoint holds only the trained weights (~3.8M params: LoRA adapters + the 1-logit
head); the frozen 270M base is fetched from Hugging Face (gated: accept the licence and
set HF_TOKEN once, after which it's served from the local HF cache). The model is rebuilt
with finetune_gemma.build_model from the checkpoint's own saved config, so the structure
can't drift from what was trained, and every saved tensor must land on a parameter of
the same name and shape.

Needs transformers >= 4.57 (the checkpoint uses the registered Gemma3TextForSequence-
Classification head) and peft — newer than requirements.txt's pins.

CPU COST: ~1 GB RAM in fp32 and roughly 0.15–0.5 s per text on a laptop CPU (vs
microseconds for TF-IDF), so classify in batches and cache results by item id —
raw_text_items rows never change, so a text only ever needs classifying once.

Usage:
    clf = GemmaClassifier.load()
    clf.predict_proba(["Traffic diverted near Hebbal flyover due to...", "..."])  # [0.97, ...]
    clf.predict([...])          # [True, ...] at the checkpoint's threshold (0.5)
    clf.classify("one text")    # True / False
"""

import argparse
import sys
import time
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from finetune_gemma import build_model  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
CHECKPOINT_PATH = ROOT / "models" / "event_detection" / "checkpoints" / "finetune_gemma.pt"
BATCH_SIZE = 8


class GemmaClassifier:
    def __init__(self, model, tokenizer, config: dict, meta: dict):
        self.model = model
        self.tokenizer = tokenizer
        self.max_length = config["max_length"]
        self.threshold = config["threshold"]
        self.meta = meta  # approach, created_utc, test_metrics, ... from the checkpoint

    @classmethod
    def load(cls, checkpoint_path: Path = CHECKPOINT_PATH, device: str = "cpu",
             base_model: str | None = None) -> "GemmaClassifier":
        """base_model overrides the checkpoint's Hugging Face id, e.g. with a local copy."""
        if not checkpoint_path.exists():
            raise FileNotFoundError(f"{checkpoint_path} not found — run finetune_gemma.py (Colab) and download it")
        started = time.time()
        ckpt = torch.load(checkpoint_path, weights_only=True, map_location="cpu")
        config = ckpt["config"] | ({"model": base_model} if base_model else {})
        model, tokenizer, info = build_model(argparse.Namespace(**config))
        if info["approach"] != ckpt["approach"]:
            raise RuntimeError(f"checkpoint was trained with approach '{ckpt['approach']}' but the installed "
                               f"transformers gives '{info['approach']}' — install transformers >= 4.57")

        state = ckpt["trainable_state"]
        params = dict(model.named_parameters())
        unknown = [k for k in state if k not in params]
        if unknown:
            raise RuntimeError(f"{len(unknown)} checkpoint tensor(s) have no matching parameter, e.g. {unknown[:3]}")
        model.load_state_dict(state, strict=False)  # shape mismatches raise here
        model.to(device).eval()

        meta = {k: ckpt[k] for k in ("approach", "base_model", "created_utc", "best_epoch", "test_metrics") if k in ckpt}
        print(f"[gemma_classifier] loaded {checkpoint_path.name} ({ckpt['approach']}, trained {ckpt.get('created_utc')}) "
              f"in {time.time() - started:.1f}s")
        return cls(model, tokenizer, config, meta)

    @torch.inference_mode()
    def predict_proba(self, texts: list[str]) -> list[float]:
        # length-sorted batches waste less compute on padding; results go back in input order
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        probs = [0.0] * len(texts)
        device = next(self.model.parameters()).device
        for start in range(0, len(order), BATCH_SIZE):
            idx = order[start:start + BATCH_SIZE]
            enc = self.tokenizer([texts[i] for i in idx], truncation=True, max_length=self.max_length,
                                 padding=True, return_tensors="pt")
            logits = self.model(enc["input_ids"].to(device), enc["attention_mask"].to(device))
            for i, p in zip(idx, torch.sigmoid(logits.float()).tolist()):
                probs[i] = p
        return probs

    def predict(self, texts: list[str]) -> list[bool]:
        return [p >= self.threshold for p in self.predict_proba(texts)]

    def classify(self, text: str) -> bool:
        return self.predict([text])[0]
