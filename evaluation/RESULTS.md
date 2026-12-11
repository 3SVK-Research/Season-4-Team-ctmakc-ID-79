# Evaluation results (reproduced for the 3SVK Season 4 submission)

All numbers in `../paper.md` come from the runs below. Nothing here called a cloud or local
LLM provider: every command ran inside a Linux network namespace with no external
interface (`unshare -rn`, loopback only), Presidio and LLM-NER disabled, so only the
regex jurisdiction packs, validators, span merger and vault were exercised.

| Item | Value |
|---|---|
| Code under test | commit `6baa775` (`main` of github.com/ctmakc/redactgate at branch point), see `commit.txt` |
| Date of runs | 2026-12-02 (UTC timestamp in `commit.txt`) |
| Python | 3.12.3, x86_64, Linux |
| Optional NER extra (`presidio`, `spacy`) | not installed |
| `ENABLE_PRESIDIO` / `ENABLE_LLM_NER` | `false` / `false` |
| Network | none (network namespace, loopback only) |

## 1. Detection scorecard: `eval/harness.py`

```bash
ENABLE_PRESIDIO=false ENABLE_LLM_NER=false \
  unshare -rn sh -c "ip link set lo up && python -m eval.harness"
```

Raw output: [`eval_harness_regex_only.txt`](eval_harness_regex_only.txt). A second run produced
byte-identical output (the regex path is deterministic).

| Golden set | Rows | Recall | Precision | Answer fidelity |
|---|---:|---:|---:|---|
| ca | 9 | 73.33% | 91.67% | not measured |
| eu | 9 | 48.28% | 70.00% | not measured |
| us | 9 | 86.67% | 92.86% | not measured |
| macro mean | | 69.43% | 84.84% | not measured |

Scoring rule (from `eval/harness.py`): a labeled span is a true positive if a detected span
of the **same entity type** overlaps it; each detection can satisfy at most one label.

## 2. Supplementary metrics: `submission-3svk-s4/evaluation/extra_metrics.py`

```bash
ENABLE_PRESIDIO=false ENABLE_LLM_NER=false \
  unshare -rn sh -c "ip link set lo up && python submission-3svk-s4/evaluation/extra_metrics.py"
```

Raw output: [`extra_metrics_output.txt`](extra_metrics_output.txt). The script reuses the
harness matching rule and adds per-type recall, type-agnostic coverage, vault round-trip,
stream re-inflation and latency. It uses throwaway random keys and an in-memory store and
prints no entity values.

* Micro-averaged over all 27 rows: 89 labeled spans, 72 detections, 62 true positives:
  recall 0.6966, precision 0.8611.
* Per-type recall: 100% for SIN, SSN, EIN, ITIN, BUSINESS_NUMBER, NEQ, EMAIL, IBAN,
  CREDIT_CARD, EDRPOU, IPN, UCI; PHONE 8/10; VAT 1/4; GST_HST 0/2; IBAN_UA 0/3;
  PERSON 0/15; ORG 0/2.
* Type-agnostic coverage (the privacy-relevant view: was the value replaced at all?):
  70/89 labeled spans (0.7865) are overlapped by some detection, and in every one of those
  70 cases a single detection covers the whole labeled span. The 19 uncovered spans are
  PERSON 15, ORG 2, PHONE 2. So 70 of the 72 labeled spans that are not PERSON/ORG were
  replaced (97.2%, derived: 70/72).
* Unmatched detections: IBAN 6, BUSINESS_NUMBER 2, VAT 2. Together with the zero recall
  for IBAN_UA and GST_HST this is consistent with type confusion (a Ukrainian IBAN
  labeled as IBAN instead of IBAN_UA; a GST/HST program account labeled as
  BUSINESS_NUMBER), since the type-agnostic view shows those values were covered.
* Vault round-trip `detokenize(tokenize(x)) == x`: 27/27.
* Stream re-inflation with chunk sizes 1 to 7 characters reproduces the original text: 27/27.
* Referential-consistency probe (synthetic text with one SIN repeated and one distinct
  SIN): 3 spans mapped to 2 distinct placeholders, as expected.
* Latency on this machine (n=27, single run, first call includes loading the packs):
  detection median 0.447 ms; tokenization median 0.103 ms. p95/max are dominated by the
  first-call warm-up and are not meaningful at n=27; treat the medians as indicative only.

## 3. Unit test lane: `pytest`

```bash
unshare -rn sh -c "ip link set lo up && python -m pytest -q -p no:cacheprovider -rs"
```

Raw output: [`pytest_unit_lane.txt`](pytest_unit_lane.txt).
Result: **357 passed, 6 skipped** in 13.01 s. The 6 skips are integration tests that need a
live Postgres (`RUN_INTEGRATION=1`). The first attempt without bringing up loopback in the
namespace failed one desktop test (`test_netguard_blocks_outbound_allows_loopback`) because
loopback was down; this was an artifact of the sandbox, and the run above with loopback up
is the one reported.

## 4. Desktop rule-based NER check: `eval/desktop/heldout.py`

```bash
unshare -rn sh -c "ip link set lo up && python eval/desktop/heldout.py"
```

Raw output: [`desktop_heldout_output.txt`](desktop_heldout_output.txt) (the script also
rewrites the tracked `eval/desktop/heldout_report.json`; that file was restored with
`git checkout` and is unchanged). Result: snippet set v1 55/55 labeled values found, set v2
32/32; the v1 false-positive list is empty (the report has no false-positive field for v2). Caveat from `docs/DESKTOP.md`: set v2 was written after
the rules were tuned, scored 87.5% on PERSON/ORG/ACCOUNT when first run, and the rules were
then fixed. Both sets have therefore influenced the rules and are **not** an unbiased
held-out estimate. This check covers the desktop anonymizer's rule-based NER (`app/desktop`),
which the proxy path does not use.

## 5. What was not reproduced

* **Answer fidelity.** Requires calling an LLM provider; not run (no network, no paid API
  by design of this submission run).
* **Presidio and LLM-NER passes.** The `ner` extra is not installed in the run environment;
  PERSON/ORG detection in the proxy path depends on these passes.
* **Integration tests against Postgres** (6 skipped tests).
* **`eval/desktop/e2e.py`** (synthetic DOCX/XLSX/PDF round trip) failed to start in this
  environment: `ModuleNotFoundError: No module named 'openpyxl'` (desktop requirements not
  installed in the server venv). No numbers from it are used.
* **Numbers in the main README** ("recall 73–96% / precision 85–93%, ~77% mean
  answer-fidelity", qwen2.5 via ollama) come from commit `c87cf87` (2026-06-21) and were
  not reproduced here. Our regex-only CA and US recall (73.33%, 86.67%) and precisions
  (91.67%, 92.86%) fall inside those ranges, while the EU set (48.28% recall, 70.00%
  precision) falls below them; the configuration that produced the earlier figures is not
  recorded in the repository.
