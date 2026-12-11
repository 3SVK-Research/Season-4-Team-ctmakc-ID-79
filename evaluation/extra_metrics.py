"""Supplementary offline metrics for the 3SVK Season 4 submission.

Runs entirely in-process (regex-only detection, InMemoryTokenStore, random throwaway keys)
and never contacts a network or an LLM provider. It reuses the scoring rule of
``eval/harness.py`` (type match + positional overlap, greedy one-to-one) and adds:

  1. per-entity-type recall over the bundled golden sets (counts only, no values);
  2. vault round-trip integrity: detokenize(tokenize(text)) == text for every golden row;
  3. referential consistency: repeated values in one session map to one placeholder;
  4. stream re-inflation equivalence under adversarial chunking (1..7-char chunks);
  5. wall-clock latency of the regex detection + tokenization path on this machine.

Security: prints only entity types, counts, booleans and timings. No raw values.

Usage (from the repository root)::

    python submission-3svk-s4/evaluation/extra_metrics.py
"""

from __future__ import annotations

import asyncio
import os
import platform
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.redaction.detect import Detector  # noqa: E402
from app.redaction.placeholders import PLACEHOLDER_RE  # noqa: E402
from app.redaction.store import InMemoryTokenStore  # noqa: E402
from app.redaction.vault import Vault  # noqa: E402
from eval.harness import DEFAULT_PACK_CODES, _bundled_sets, load_golden  # noqa: E402


def _match(labeled, detected):
    """Same rule as eval.harness._score_detection, but returns per-label hit flags."""
    used: set[int] = set()
    hits = []
    for lab in labeled:
        hit = False
        for i, det in enumerate(detected):
            if i in used or det.entity_type != lab["type"]:
                continue
            if lab["start"] < det.end and det.start < lab["end"]:
                used.add(i)
                hit = True
                break
        hits.append(hit)
    return hits, used


async def main() -> None:
    detector = Detector()
    vault = Vault(InMemoryTokenStore(), master_key=os.urandom(32), fingerprint_key=os.urandom(32))
    store = vault._store  # noqa: SLF001

    per_type_lab: Counter[str] = Counter()
    per_type_hit: Counter[str] = Counter()
    fp_types: Counter[str] = Counter()
    rows_total = roundtrip_ok = stream_ok = 0
    lat_detect: list[float] = []
    lat_tokenize: list[float] = []
    total_lab = total_hit = total_det = 0
    agnostic_overlap = agnostic_full = 0
    miss_by_type: Counter[str] = Counter()

    for name in _bundled_sets():
        for row in load_golden(name):
            rows_total += 1
            text = row["text"]
            t0 = time.perf_counter()
            res = await detector.detect(text, pack_codes=DEFAULT_PACK_CODES)
            t1 = time.perf_counter()
            spans = res.spans
            hits, used = _match(row.get("entities", []), spans)
            for lab, hit in zip(row.get("entities", []), hits, strict=True):
                per_type_lab[lab["type"]] += 1
                per_type_hit[lab["type"]] += int(hit)
            for i, det in enumerate(spans):
                if i not in used:
                    fp_types[det.entity_type] += 1
            for lab in row.get("entities", []):
                ov = [d for d in spans if lab["start"] < d.end and d.start < lab["end"]]
                agnostic_overlap += int(bool(ov))
                full = any(d.start <= lab["start"] and d.end >= lab["end"] for d in ov)
                agnostic_full += int(full)
                if not ov:
                    miss_by_type[lab["type"]] += 1
            total_lab += len(hits)
            total_hit += sum(hits)
            total_det += len(spans)

            sid = await store.create_session()
            t2 = time.perf_counter()
            red = await vault.tokenize(text, spans, session_id=sid)
            t3 = time.perf_counter()
            lat_detect.append((t1 - t0) * 1000)
            lat_tokenize.append((t3 - t2) * 1000)
            if await vault.detokenize(red, session_id=sid) == text:
                roundtrip_ok += 1
            # Stream equivalence: every chunk size 1..7 must reproduce detokenize(red).
            ok = True
            for size in range(1, 8):
                sd = vault.stream_detokenizer(sid)
                out = []
                for k in range(0, len(red), size):
                    out.append(await sd.push(red[k : k + size]))
                out.append(await sd.flush())
                if "".join(out) != text:
                    ok = False
            stream_ok += int(ok)

    # Referential consistency probe on synthetic values (no golden values reused).
    sid = await store.create_session()
    probe = "Client 100 000 009 called; re-check 100 000 009 and 100 000 017."
    res = await detector.detect(probe, pack_codes=DEFAULT_PACK_CODES)
    red = await vault.tokenize(probe, res.spans, session_id=sid)
    phs = PLACEHOLDER_RE.findall(red)

    print("RedactGate supplementary metrics (regex-only, in-memory vault, no network)")
    print(f"python {platform.python_version()} on {platform.machine()}")
    print(f"golden rows: {rows_total}")
    print(f"micro-averaged: labeled={total_lab} detected={total_det} tp={total_hit} "
          f"recall={total_hit / total_lab:.4f} precision={total_hit / total_det:.4f}")
    print("-" * 52)
    print(f"{'entity_type':<20}{'labeled':>9}{'found':>8}{'recall':>10}")
    for t in sorted(per_type_lab):
        n, h = per_type_lab[t], per_type_hit[t]
        print(f"{t:<20}{n:>9}{h:>8}{h / n:>10.2%}")
    print("-" * 52)
    print("type-agnostic coverage (value masked even if labeled with another type):")
    print(f"  labeled spans overlapped by any detection: {agnostic_overlap}/{total_lab} "
          f"= {agnostic_overlap / total_lab:.4f}")
    print(f"  labeled spans fully covered by one detection: {agnostic_full}/{total_lab} "
          f"= {agnostic_full / total_lab:.4f}")
    print("  labeled spans with no overlapping detection, by type:")
    for t, c in sorted(miss_by_type.items()):
        print(f"    {t:<16}{c:>4}")
    print("-" * 52)
    print("unmatched detections by type (false positives or type mismatches):")
    for t, c in sorted(fp_types.items()):
        print(f"  {t:<18}{c:>4}")
    print("-" * 52)
    print(f"vault round-trip exact (detokenize(tokenize(x)) == x): {roundtrip_ok}/{rows_total}")
    print(f"stream re-inflation exact for chunk sizes 1..7:       {stream_ok}/{rows_total}")
    print(f"referential probe: {len(res.spans)} spans -> {len(set(phs))} distinct placeholders "
          f"(expected 3 spans -> 2 distinct)")
    print("-" * 52)
    for label, xs in (("detect", lat_detect), ("tokenize", lat_tokenize)):
        xs_sorted = sorted(xs)
        p95 = xs_sorted[max(0, int(round(0.95 * len(xs_sorted))) - 1)]
        print(f"latency {label:<9} ms: median={statistics.median(xs):.3f} "
              f"p95={p95:.3f} max={max(xs):.3f} (n={len(xs)}, first call includes pack load)")


if __name__ == "__main__":
    asyncio.run(main())
