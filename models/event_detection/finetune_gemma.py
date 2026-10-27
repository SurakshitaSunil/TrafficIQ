"""
finetune_gemma.py — Model B: LoRA fine-tune of Gemma 3 270M as a traffic-relevance
classifier (yes/no), compared against the TF-IDF + LogisticRegression prototype on
identical data. Meant for a Colab GPU, like pretrain_dae.py; runs on CPU too, slowly.

DATA: data/labeled/traffic_relevance_merged.csv (label 0/1). Stratified 70/15/15
train/val/test split on the label (sklearn train_test_split(..., stratify=...)), so each
split keeps the full set's positive ratio. Model input is "title body", the same text the
prototype sees; source_type is NOT given to either model — it's only used afterwards to
break the test metrics down (twitter vs everything else), to check whether the model is
genuinely learning traffic-relevance or just recognising @blrcitytraffic's advisory
template (most positives since batch 5 are X posts).

MODEL: google/gemma-3-270m with LoRA adapters (peft) on every attention and MLP
projection; the base weights stay frozen. A freshly initialised 1-logit classification
head is trained alongside the adapters (it has no pretrained weights to freeze). How
that head is attached depends on the installed transformers — chosen at runtime and
recorded as "approach" in the metrics:
    registered_head   transformers >= 4.57 registers Gemma3TextForSequenceClassification
                      for gemma-3-270m's model_type (gemma3_text): AutoModelForSequence-
                      Classification, which pools the last non-pad token into its `score`
                      head; peft's SEQ_CLS task type keeps that head trainable.
    last_token_head   transformers 4.50–4.56 know Gemma 3 but have no sequence-
                      classification class for gemma3_text: the bare Gemma3TextModel,
                      plus our own linear head on the last non-pad token's final hidden
                      state — the same computation as the registered head.
A generative yes/no prompt-completion approach was not used: both paths above give a
direct probability, a class-weighted loss drops straight in, and nothing is wasted on
the LM's 262k-token vocabulary output.

NOTE ON VERSIONS: requirements.txt pins transformers==4.46.0, which predates Gemma 3
entirely (support arrived in 4.50.0) and can't load this model. On Colab, use Colab's
own preinstalled transformers rather than pip-installing the pin.

LOSS: BCEWithLogitsLoss with pos_weight = n_negative / n_positive, counted on the
actual training split. Early stopping on (equally weighted) validation loss, restoring
the best epoch's weights. Decision threshold 0.5, fixed in advance — not tuned on test.

google/gemma-3-270m is gated on Hugging Face: accept its licence at
https://huggingface.co/google/gemma-3-270m, then make an HF token available (HF_TOKEN).

Usage:
    python models/event_detection/finetune_gemma.py
    python models/event_detection/finetune_gemma.py --labeled-csv /path/merged.csv \\
        --out /content/drive/MyDrive/TrafficIQ/checkpoints/finetune_gemma.pt
"""

import argparse
import csv
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
from sklearn.metrics import confusion_matrix, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split

sys.path.insert(0, str(Path(__file__).resolve().parent))
from baseline_tfidf_lr import make_vectorizer_and_classifier  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CSV = ROOT / "data" / "labeled" / "traffic_relevance_merged.csv"
DEFAULT_OUT = ROOT / "models" / "event_detection" / "checkpoints" / "finetune_gemma.pt"
DEFAULT_MODEL = "google/gemma-3-270m"
MIN_TRANSFORMERS = "4.50.0"  # first release with Gemma 3
SPLIT_FRACTIONS = (0.70, 0.15, 0.15)
LORA_TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
THRESHOLD = 0.5


def parse_args():
    p = argparse.ArgumentParser(description="LoRA fine-tune Gemma 3 270M for traffic relevance; compare to TF-IDF+LR.")
    p.add_argument("--labeled-csv", type=Path, default=DEFAULT_CSV)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--epochs", type=int, default=5, help="maximum; early stopping usually ends sooner")
    p.add_argument("--patience", type=int, default=2, help="epochs without val-loss improvement before stopping")
    p.add_argument("--lr", type=float, default=2e-4)
    p.add_argument("--batch-size", type=int, default=16)
    p.add_argument("--max-length", type=int, default=256, help="tokens; X posts fit whole, long RSS bodies are cut")
    p.add_argument("--lora-r", type=int, default=16)
    p.add_argument("--lora-alpha", type=int, default=32)
    p.add_argument("--lora-dropout", type=float, default=0.05)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    p.add_argument("--no-cudnn", action="store_true",
                   help="disable cuDNN (the Colab A100 torch build had a cuDNN sublibrary mismatch for Model A)")
    return p.parse_args()


# ---------------------------------------------------------------- data

def load_rows(path: Path) -> list[dict]:
    rows, skipped = [], 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            label = (r.get("label") or "").strip()
            text = f"{r.get('title') or ''} {r.get('body') or ''}".strip()  # same text as baseline_tfidf_lr.py
            if label not in ("0", "1") or not text:
                skipped += 1
                continue
            rows.append({"id": int(r["id"]), "source_type": r["source_type"], "text": text, "label": int(label)})
    if skipped:
        print(f"skipped {skipped} row(s) with no 0/1 label or empty text")
    return rows


def stratified_split(rows: list[dict], seed: int) -> dict[str, list[dict]]:
    _, val_frac, test_frac = SPLIT_FRACTIONS
    labels = [r["label"] for r in rows]
    train, rest = train_test_split(rows, test_size=val_frac + test_frac, random_state=seed, stratify=labels)
    val, test = train_test_split(rest, test_size=test_frac / (val_frac + test_frac), random_state=seed,
                                 stratify=[r["label"] for r in rest])
    return {"train": train, "val": val, "test": test}


def describe_splits(splits: dict[str, list[dict]]) -> dict:
    out = {}
    print(f"\n{'split':6} {'rows':>5} {'pos':>5} {'pos%':>6}   {'twitter rows/pos':>16}   {'other rows/pos':>14}")
    for name, rs in splits.items():
        pos = sum(r["label"] for r in rs)
        tw = [r for r in rs if r["source_type"] == "twitter"]
        ot = [r for r in rs if r["source_type"] != "twitter"]
        out[name] = {"rows": len(rs), "positive": pos, "negative": len(rs) - pos,
                     "twitter_rows": len(tw), "twitter_positive": sum(r["label"] for r in tw),
                     "other_rows": len(ot), "other_positive": sum(r["label"] for r in ot)}
        print(f"{name:6} {len(rs):5d} {pos:5d} {pos / len(rs):6.1%}   "
              f"{len(tw):>9d}/{out[name]['twitter_positive']:<6d}   {len(ot):>8d}/{out[name]['other_positive']:<5d}")
    return out


# ---------------------------------------------------------------- metrics

def binary_metrics(y_true, y_pred) -> dict:
    y_true, y_pred = list(y_true), list(y_pred)
    if not y_true:
        return {"n": 0}
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel().tolist()
    return {
        "n": len(y_true), "positives": sum(y_true),
        "precision": round(precision_score(y_true, y_pred, zero_division=0), 4),
        "recall": round(recall_score(y_true, y_pred, zero_division=0), 4),
        "f1": round(f1_score(y_true, y_pred, zero_division=0), 4),
        "accuracy": round((tp + tn) / len(y_true), 4),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }


def evaluate(rows: list[dict], preds: list[int]) -> dict:
    groups = {"all": lambda r: True,
              "twitter": lambda r: r["source_type"] == "twitter",
              "other": lambda r: r["source_type"] != "twitter"}
    return {g: binary_metrics([r["label"] for r in rows if keep(r)], [p for r, p in zip(rows, preds) if keep(r)])
            for g, keep in groups.items()}


def print_comparison(results: dict[str, dict]) -> None:
    names = list(results)
    print(f"\n=== held-out test split: {' vs '.join(names)} (threshold {THRESHOLD}) ===")
    for group in ("all", "twitter", "other"):
        first = results[names[0]][group]
        print(f"\n[{group}]  n={first['n']}, positives={first.get('positives', 0)}")
        print(f"  {'':22}" + "".join(f"{n:>18}" for n in names))
        for k in ("precision", "recall", "f1", "accuracy"):
            print(f"  {k:22}" + "".join(f"{results[n][group].get(k, float('nan')):>18.3f}" for n in names))
        print(f"  {'confusion tn/fp/fn/tp':22}" + "".join(
            f"{'/'.join(str(v) for v in results[n][group].get('confusion_matrix', {}).values()):>18}" for n in names))


# ---------------------------------------------------------------- TF-IDF + LR

def run_tfidf(splits) -> tuple[dict, list[int]]:
    vectorizer, clf = make_vectorizer_and_classifier()
    clf.fit(vectorizer.fit_transform([r["text"] for r in splits["train"]]), [r["label"] for r in splits["train"]])
    preds = clf.predict(vectorizer.transform([r["text"] for r in splits["test"]])).tolist()
    return evaluate(splits["test"], preds), preds


# ---------------------------------------------------------------- Gemma + LoRA

class LastTokenClassifier(torch.nn.Module):
    """last_token_head: bare (LoRA-wrapped) Gemma3TextModel + linear head on the final
    hidden state of each sequence's last non-pad token (right padding)."""

    def __init__(self, backbone, hidden_size: int):
        super().__init__()
        self.backbone = backbone
        self.score = torch.nn.Linear(hidden_size, 1)

    def forward(self, input_ids, attention_mask):
        hidden = self.backbone(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state
        last = attention_mask.sum(dim=1) - 1
        pooled = hidden[torch.arange(hidden.size(0), device=hidden.device), last]
        return self.score(pooled.float()).squeeze(-1)


class RegisteredHeadClassifier(torch.nn.Module):
    def __init__(self, peft_model):
        super().__init__()
        self.model = peft_model

    def forward(self, input_ids, attention_mask):
        return self.model(input_ids=input_ids, attention_mask=attention_mask).logits.float().squeeze(-1)


def check_pretrained_loaded(loading_info: dict, allowed_prefixes: tuple[str, ...]) -> None:
    """Fail loudly if any backbone weight wasn't found in the checkpoint — transformers only
    warns, and then trains on randomly initialised layers."""
    missing = [k for k in loading_info.get("missing_keys", []) if not k.startswith(allowed_prefixes)]
    if missing:
        sys.exit(f"{len(missing)} pretrained weight(s) were not loaded from the checkpoint "
                 f"(e.g. {missing[:3]}) — refusing to fine-tune a randomly initialised model")


def build_model(args):
    import transformers
    from packaging.version import Version
    from peft import LoraConfig, TaskType, get_peft_model
    from transformers import AutoConfig, AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer

    if Version(transformers.__version__) < Version(MIN_TRANSFORMERS):
        sys.exit(f"transformers {transformers.__version__} has no Gemma 3 support (needs >= {MIN_TRANSFORMERS}). "
                 "requirements.txt's 4.46.0 pin predates it — on Colab, use the preinstalled transformers.")
    try:
        config = AutoConfig.from_pretrained(args.model)
    except OSError as e:
        sys.exit(f"couldn't load {args.model}: {e}\n-> it's gated: accept the licence on its Hugging Face page "
                 "and set HF_TOKEN.")
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    tokenizer.padding_side = "right"  # both heads pool the last non-pad token

    try:
        from transformers.models.auto.modeling_auto import MODEL_FOR_SEQUENCE_CLASSIFICATION_MAPPING_NAMES as SEQ_CLS
    except ImportError:
        SEQ_CLS = {}
    load_kw = {"attn_implementation": "eager"}  # Gemma 3's recommended attention for training
    lora_kw = dict(r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=args.lora_dropout,
                   target_modules=LORA_TARGETS, bias="none")

    if config.model_type in SEQ_CLS:
        approach = "registered_head"
        base, loading = AutoModelForSequenceClassification.from_pretrained(
            args.model, num_labels=1, output_loading_info=True, **load_kw)
        check_pretrained_loaded(loading, allowed_prefixes=("score.",))
        base = base.float()
        base.config.pad_token_id = tokenizer.pad_token_id
        # SEQ_CLS: peft freezes the base and keeps the new `score` head trainable (modules_to_save)
        model = RegisteredHeadClassifier(get_peft_model(base, LoraConfig(task_type=TaskType.SEQ_CLS, **lora_kw)))
        why = (f"transformers {transformers.__version__} registers "
               f"{SEQ_CLS[config.model_type]} for model_type '{config.model_type}'")
    else:
        approach = "last_token_head"
        # Load as the causal LM the checkpoint was saved as, then keep only its backbone:
        # AutoModel on 4.5x doesn't remap the checkpoint's "model." key prefix and silently
        # random-initialises every layer.
        lm, loading = AutoModelForCausalLM.from_pretrained(args.model, output_loading_info=True, **load_kw)
        check_pretrained_loaded(loading, allowed_prefixes=("lm_head.",))  # lm_head is tied to the embeddings
        base = lm.float().get_decoder()
        model = LastTokenClassifier(get_peft_model(base, LoraConfig(**lora_kw)), base.config.hidden_size)
        why = (f"transformers {transformers.__version__} has no sequence-classification class for "
               f"model_type '{config.model_type}' (added in 4.57.0) — linear head on the last token's hidden state")

    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    print(f"\napproach: {approach} — {why}")
    print(f"trainable params: {trainable:,} of {total:,} ({trainable / total:.2%}) — LoRA adapters + head")
    info = {"approach": approach, "approach_reason": why, "transformers_version": transformers.__version__,
            "model_type": config.model_type, "trainable_params": trainable, "total_params": total}
    try:
        import peft
        info["peft_version"] = peft.__version__
    except Exception:
        pass
    return model, tokenizer, info


def batches(rows, tokenizer, args, shuffle: bool, rng: random.Random):
    order = list(range(len(rows)))
    if shuffle:
        rng.shuffle(order)
    for i in range(0, len(order), args.batch_size):
        chunk = [rows[j] for j in order[i:i + args.batch_size]]
        enc = tokenizer([r["text"] for r in chunk], truncation=True, max_length=args.max_length,
                        padding=True, return_tensors="pt")
        yield enc["input_ids"], enc["attention_mask"], torch.tensor([r["label"] for r in chunk], dtype=torch.float)


def autocast(dev):
    if dev.type == "cuda" and torch.cuda.is_bf16_supported():
        return torch.autocast("cuda", dtype=torch.bfloat16)  # never fp16: Gemma 3 overflows in it
    return torch.autocast(dev.type, enabled=False)


@torch.no_grad()
def predict_proba(model, rows, tokenizer, args, dev) -> list[float]:
    model.eval()
    probs = []
    for ids, mask, _ in batches(rows, tokenizer, args, shuffle=False, rng=random.Random(0)):
        with autocast(dev):
            logits = model(ids.to(dev), mask.to(dev))
        probs += torch.sigmoid(logits.float()).cpu().tolist()
    return probs


@torch.no_grad()
def mean_loss(model, rows, tokenizer, args, dev, criterion) -> float:
    model.eval()
    total = 0.0
    for ids, mask, y in batches(rows, tokenizer, args, shuffle=False, rng=random.Random(0)):
        with autocast(dev):
            logits = model(ids.to(dev), mask.to(dev))
        total += criterion(logits.float(), y.to(dev)).item() * len(y)
    return total / len(rows)


def train_gemma(model, tokenizer, splits, args, dev):
    from transformers import get_linear_schedule_with_warmup

    n_pos = sum(r["label"] for r in splits["train"])
    n_neg = len(splits["train"]) - n_pos
    pos_weight = n_neg / n_pos
    print(f"class-weighted loss: pos_weight = {n_neg} negative / {n_pos} positive (train split) = {pos_weight:.3f}")
    criterion = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor(pos_weight, device=dev))

    params = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.01)
    steps = args.epochs * -(-len(splits["train"]) // args.batch_size)
    scheduler = get_linear_schedule_with_warmup(optimizer, int(0.1 * steps), steps)
    rng = random.Random(args.seed)

    best = {"val_loss": float("inf"), "epoch": 0, "state": None}
    history, bad_epochs = [], 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        t0, train_loss = time.time(), 0.0
        for ids, mask, y in batches(splits["train"], tokenizer, args, shuffle=True, rng=rng):
            with autocast(dev):
                logits = model(ids.to(dev), mask.to(dev))
            loss = criterion(logits.float(), y.to(dev))
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1.0)
            optimizer.step()
            scheduler.step()
            train_loss += loss.item() * len(y)
        train_loss /= len(splits["train"])
        val_loss = mean_loss(model, splits["val"], tokenizer, args, dev, criterion)
        improved = val_loss < best["val_loss"]
        history.append({"epoch": epoch, "train_loss": round(train_loss, 5), "val_loss": round(val_loss, 5),
                        "seconds": round(time.time() - t0, 1)})
        print(f"epoch {epoch}/{args.epochs}  train {train_loss:.4f}  val {val_loss:.4f}  "
              f"({time.time() - t0:.0f}s){'  *best' if improved else ''}")
        if improved:
            best = {"val_loss": val_loss, "epoch": epoch,
                    "state": {n: p.detach().cpu().clone() for n, p in model.named_parameters() if p.requires_grad}}
            bad_epochs = 0
        else:
            bad_epochs += 1
            if bad_epochs >= args.patience:
                print(f"early stop: no val-loss improvement for {args.patience} epoch(s)")
                break

    missing_or_unexpected = model.load_state_dict(best["state"], strict=False)
    assert not missing_or_unexpected.unexpected_keys, missing_or_unexpected.unexpected_keys
    print(f"restored best epoch {best['epoch']} (val loss {best['val_loss']:.4f})")
    return best, history, {"n_positive": n_pos, "n_negative": n_neg, "pos_weight": round(pos_weight, 4)}


# ---------------------------------------------------------------- main

def save(args, state, meta) -> Path:
    meta["created_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "trainable_state": state,  # LoRA adapter + classification head weights only (base stays google/gemma-3-270m)
        "config": vars(args) | {k: str(getattr(args, k)) for k in ("labeled_csv", "out")}
                  | {"lora_target_modules": LORA_TARGETS, "threshold": THRESHOLD},
        **meta,
    }, args.out)
    metrics_path = args.out.with_suffix(".metrics.json")
    metrics_path.write_text(json.dumps(meta, indent=2))
    return metrics_path


def main():
    args = parse_args()
    started = time.time()
    if args.no_cudnn:
        torch.backends.cudnn.enabled = False
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    dev = torch.device(args.device)

    if not args.labeled_csv.exists():
        sys.exit(f"{args.labeled_csv} not found")
    rows = load_rows(args.labeled_csv)
    n_pos = sum(r["label"] for r in rows)
    print(f"{args.labeled_csv.name}: {len(rows)} labeled rows, {n_pos} positive ({n_pos / len(rows):.1%})")
    splits = stratified_split(rows, args.seed)
    split_info = describe_splits(splits)

    tfidf_metrics, tfidf_preds = run_tfidf(splits)
    print(f"\nTF-IDF+LR (prototype config) trained on the train split: test F1 {tfidf_metrics['all']['f1']:.3f}")

    model, tokenizer, model_info = build_model(args)
    model.to(dev)
    print(f"device: {dev}" + (f" ({torch.cuda.get_device_name(dev)})" if dev.type == "cuda" else ""))
    best, history, loss_info = train_gemma(model, tokenizer, splits, args, dev)

    probs = predict_proba(model, splits["test"], tokenizer, args, dev)
    gemma_preds = [int(p >= THRESHOLD) for p in probs]
    gemma_metrics = evaluate(splits["test"], gemma_preds)
    print_comparison({"gemma3_270m_lora": gemma_metrics, "tfidf_lr": tfidf_metrics})

    meta = {
        "base_model": args.model,
        **model_info,
        "torch_version": str(torch.__version__),  # TorchVersion object would break weights_only loading
        "dataset": {"csv": args.labeled_csv.name, "rows": len(rows), "positive": n_pos,
                    "split_fractions": list(SPLIT_FRACTIONS), "split_seed": args.seed, "splits": split_info,
                    "split_ids": {k: [r["id"] for r in v] for k, v in splits.items()}},
        "loss": loss_info,
        "best_epoch": best["epoch"], "best_val_loss": round(best["val_loss"], 5), "history": history,
        "threshold": THRESHOLD,
        "test_metrics": {"gemma3_270m_lora": gemma_metrics, "tfidf_lr": tfidf_metrics},
        "test_predictions": [{"id": r["id"], "source_type": r["source_type"], "label": r["label"],
                              "gemma_prob": round(p, 4), "tfidf_pred": t}
                             for r, p, t in zip(splits["test"], probs, tfidf_preds)],
        "train_minutes": round((time.time() - started) / 60, 1),
    }
    metrics_path = save(args, best["state"], meta)
    print(f"\nsaved {args.out} and {metrics_path.name} ({meta['train_minutes']} min total)")


if __name__ == "__main__":
    main()
