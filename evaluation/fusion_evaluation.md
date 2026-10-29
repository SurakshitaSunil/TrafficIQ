# End-to-end evaluation: does the fusion layer improve on the forecast alone?

Run 2026-10-29 with `python evaluation/fusion_eval.py` (numbers below are from that run;
re-running later adds newer data).

## Setup (no leakage by construction)

- **Evaluation period:** 2026-10-17 17:40 → 2026-10-29 02:40 IST: Model A's test split onward,
  never seen in training. Samples are built exactly as for Model A's own test set. Each forecast
  starts between 07:00 and 22:00 IST, and all 12 future 20-min bins it predicts were actually
  observed.
- **Size:** 4,607 forecasts × 12 horizons (20–240 min) = **55,284 forecast points on 195 route-days.**
- **Historical average:** built from pre-evaluation readings only.
- **Fusion effect sizes:** re-measured on **pre-evaluation data only**, using the method in
  `event_effect.py`:
  - an X post in the 3 h before the target: **+4.98%** (95% CI +0.35 to +8.81, 21 route-days);
  - an X post earlier the same day: **+4.61%** (CI +1.45 to +8.38, 25 route-days).

  The deployed constants (+6% / +3.5%) were measured on all 8 weeks, including this period.
  They are scored too, as an in-sample check, and give the same picture.
- **Information cut-off:** a forecast only uses posts published by the time it is issued.
- **Event detection:** route keywords plus the TF-IDF classifier, as in `/predict`. *Residual
  leak:* the classifier's 620 training labels were sampled from the whole period.
- **Route-day groups:** route × IST day of the target time.
  - *no event*;
  - *event (any source)*;
  - *event (X post)*: fusion only adjusts for X posts, so these are the only route-days where it
    can change anything.
- **Intervals:** 95% intervals are a route-day bootstrap of the MAE change (with fusion − without).
  Points from the same route-day aren't independent, so the route-day is the unit.

## Results — MAE in minutes (pre-period-calibrated fusion)

| Group | Points | Route-days | Hist. avg | + fusion | Δ (95% CI) | Model A | + fusion | Δ (95% CI) |
|---|---:|---:|---:|---:|---|---:|---:|---|
| No event | 42,593 | 151 | 2.079 | 2.079 | 0 (unchanged by design) | **1.490** | 1.490 | 0 |
| Event, any source | 12,691 | 44 | 2.310 | 2.347 | +0.037 (−0.016, +0.096) | **1.702** | 1.732 | +0.030 (+0.003, +0.066) |
| Event, X post | 2,985 | 11 | 2.122 | 2.281 | +0.159 (−0.081, +0.361) | **1.542** | 1.671 | +0.129 (+0.019, +0.245) |
| Adjustment fired | 942 | **8** | 3.387 | 3.890 | +0.503 (−0.256, +0.938) | **1.591** | 2.000 | +0.409 (+0.096, +0.692) |

Signed bias (forecast − actual):

| Group | Hist. avg | Model A |
|---|---|---|
| No event | +1.00 min (actual 4.3% below) | +0.14 (−0.4%) |
| Event, X post | +0.57 (−4.1%) | +0.27 (−2.3%) |
| Adjustment fired | −0.31 (−0.6%) | −0.10 (−0.4%) |

## Interpretation

1. **Model A beats the historical average in every group:** 1.49 vs 2.08 min MAE on non-event
   days, and 1.70 vs 2.31 on event days. That's 26–28% lower error. This is the solid
   quantitative result.
2. **Event days are harder to predict.** Both models' MAE is about 11–14% higher on route-days with
   a detected event (1.70 vs 1.49 for Model A). So detected events do mark harder conditions.
3. **The fusion adjustment does not improve accuracy on this data.**
   - *On Model A (not deployed):* it makes forecasts measurably worse where it fires, by
     +0.41 min MAE (CI +0.10 to +0.69, 8 route-days). Model A is essentially unbiased on those
     points (−0.4%): it has already absorbed the incident from live readings, so a bump is pure
     error. **This empirically supports the 2026-10-28 decision** not to apply fusion within
     Model A's horizon.
   - *On the historical average (the deployed path):* the point estimate is also worse
     (+0.50 min MAE where it fires). But the interval (−0.26 to +0.94) includes zero, from only
     **8 route-days**, so it's **inconclusive, not a demonstrated harm or benefit.** The likely
     mechanism: the whole evaluation period ran about 4% lighter than the pre-period average
     (after the festival weeks?). The event effect is visible in relative terms: fired points were
     about 3.7 points heavier than elsewhere. But adding +5% to an average that is already too high
     overshoots.
4. **Non-event days are not hurt,** but only because fusion never fires there by construction.
   That's not evidence of anything about the adjustment.

**Bottom line.** With 12 days and 8 adjusted route-days, there is no evidence that fusion's
numeric adjustment improves on the forecast alone. On Model A there is evidence it would hurt.
The project's measurable improvement is Model A over the historical-average baseline. Fusion's
demonstrated value is explanatory: it names the detected event and its typical effect next to
the forecast. The evaluation plan's hypothesis, that fusion measurably improves on Model A alone,
is **not supported by the data so far.**

**Decision (2026-10-29):** fusion is now explanation-only (`APPLY_EVENT_ADJUSTMENT = False` in
`fusion/fusion_service.py`). `/predict` names detected events and shows the source posts, but
adds 0% to the forecast on both paths.

**What would change this:** more weeks of X advisories, since 8 adjusted route-days is the
binding constraint. Also an adjustment that tracks the baseline's recent drift, rather than a
flat % on a stale average.
