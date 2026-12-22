"""Rank a purchased cold list into attack tiers (A call first ... D last, OUT skip).

    python scripts/batch_attack.py LIST.xlsx [--enrich ENRICH.json] [--book MASTERLOG.json] [--out ranked.csv]

LIST: the vendor file (Big_Advanced_Cleaned_From_DNC.xlsx or a .csv), same
columns mca_history_batch imports. ENRICH: optional {business_name: {...}}
from the adapters (see batch_attack.attack_read). BOOK: optional Master Log
export ({"values": [...]}); rows whose name or phone is already in our book
go OUT (the company dialer keeps them). Writes a ranked CSV and prints tiers.
Merchant data stays local: nothing here calls an outside service.
"""

import argparse
import collections
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import batch_attack, mca_history_batch as mhb  # noqa: E402
from app.services.lead_timeline import _norm_name  # noqa: E402


def _digits(p) -> str:
    return re.sub(r"\D", "", str(p or ""))[-10:]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--enrich")
    ap.add_argument("--book")
    ap.add_argument("--out", default="ranked_attack.csv")
    a = ap.parse_args()
    raw = open(a.path, "rb").read()
    rows = mhb._rows_from_xlsx(raw) if a.path.lower().endswith((".xlsx", ".xls")) else mhb._rows_from_csv(raw)
    enrich = json.load(open(a.enrich)) if a.enrich else {}
    names, phones = set(), set()
    if a.book:
        for r in json.load(open(a.book))["values"][1:]:
            if len(r) > 4:
                names.add(_norm_name(r[4]))
            if len(r) > 5 and _digits(r[5]):
                phones.add(_digits(r[5]))
    out, seen = [], set()
    for raw_row in rows:
        row = mhb._normalize_row(raw_row)
        row["years_in_business"] = mhb._years_in_business(row.get("start_date"))
        ph = _digits(row.get("phone"))
        if ph and ph in seen:
            continue
        seen.add(ph)
        in_book = _norm_name(row.get("business_name")) in names or (ph and ph in phones)
        out.append(batch_attack.attack_read(row, enrich.get(row.get("business_name") or ""), bool(in_book)))
    order = {"A": 0, "B": 1, "C": 2, "D": 3, "OUT": 4}
    out.sort(key=lambda r: (order[r["tier"]], -r["score"]))
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tier", "score", "business_name", "state", "industry", "why_now", "plan", "reasons"])
        for r in out:
            w.writerow([r["tier"], r["score"], r["business_name"], r["state"], r["industry"],
                        r["why_now"], r["plan"], "; ".join(r["reasons"])])
    c = collections.Counter(r["tier"] for r in out)
    print(f"{len(out)} rows -> " + "  ".join(f"{t}: {c.get(t, 0)}" for t in order))
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
