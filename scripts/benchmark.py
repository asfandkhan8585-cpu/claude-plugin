"""Convert every file in ./testset; print speed and tokens vs the raw-PDF estimate.

Usage: python scripts/benchmark.py [folder] [--mode auto|no_ocr|fast|balanced]
"""
import argparse
import sys
import time
from pathlib import Path

import tiktoken

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from doclite.convert import _converter, convert_file  # noqa: E402

RAW_TOKENS_PER_PAGE = 3000  # PRD: upper end of Anthropic's 1,500-3,000 text tokens/page, image tokens excluded
# shortcut: cl100k approximates Claude's tokenizer; switch to Anthropic's count_tokens API for milestone 5.
ENC = tiktoken.get_encoding("cl100k_base")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?", default="testset")
    ap.add_argument("--mode", default="auto", help="auto | no_ocr | fast | balanced")
    a = ap.parse_args()
    files = sorted(p for p in Path(a.folder).iterdir() if p.is_file())
    if not files:
        sys.exit(f"No files in {a.folder}/")
    for m in ((a.mode,) if a.mode != "auto" else ("no_ocr", "fast")):
        _converter(m)  # load models outside the timings

    tot_pages = tot_secs = tot_md = tot_raw = 0
    print(f"{'file':40} {'pages':>5} {'secs':>7} {'pg/s':>6} {'md tok':>8} {'raw est':>8} {'saved':>6} sections")
    for f in files:
        t = time.perf_counter()
        try:
            doc = convert_file(str(f), a.mode)
        except Exception as e:  # keep going: the success rate is itself a metric
            print(f"{f.name[:40]:40} FAILED: {type(e).__name__}: {e}")
            continue
        secs = time.perf_counter() - t
        md = len(ENC.encode(doc.markdown))
        raw = doc.pages * RAW_TOKENS_PER_PAGE
        tot_pages, tot_secs, tot_md, tot_raw = tot_pages + doc.pages, tot_secs + secs, tot_md + md, tot_raw + raw
        print(f"{f.name[:40]:40} {doc.pages:5} {secs:7.2f} {doc.pages / secs:6.1f} {md:8} {raw:8} "
              f"{1 - md / raw:6.0%} {len(doc.sections)}")
    if tot_secs:
        print(f"\nTOTAL {tot_pages} pages in {tot_secs:.1f}s = {tot_pages / tot_secs:.1f} pages/s; "
              f"{tot_md} Markdown tokens vs {tot_raw} raw estimate ({1 - tot_md / tot_raw:.0%} fewer)")


if __name__ == "__main__":
    main()
