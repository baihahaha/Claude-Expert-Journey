"""Creates the internal data of the fictional bank: credit limits, loans, internal ratings. Everything here is invented.

The companies are real, but Harbour Crest Bank doesn't exist and none of these loans, limits or ratings do. Every record id
starts with FICTIONAL, and each tool answer repeats this. The numbers come from a fixed random seed, not from the companies.

    python make_bank_data.py
"""
import csv
import datetime as dt
import random
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
OUT = HERE / "data/internal/tables"
LOAN_TYPES = ["Term loan", "Revolving credit facility", "Trade finance", "Equipment loan"]


def main(seed: int = 2026) -> None:
    rnd = random.Random(seed)
    columns = {t: list(m["columns"]) for t, m in yaml.safe_load((HERE / "metadata/neon.yaml").read_text())["tables"].items() if m["data"] == "internal"}
    today = yaml.safe_load((HERE / "ontology.yaml").read_text())["reference_date"]
    rows: dict[str, list[dict]] = {t: [] for t in columns}
    for company in yaml.safe_load((HERE / "report_pages.yaml").read_text())["reports"]:
        loans = []
        for _ in range(rnd.randint(1, 3)):
            n, days = len(rows["loan"]) + 1, 365 * rnd.choice([1, 2, 3, 5])          # usual terms of company loans
            start = today - dt.timedelta(rnd.randint(30, days - 20))                  # still open today
            loans.append({"loan_id": f"L{n:03}", "company_id": company, "loan_type": rnd.choice(LOAN_TYPES), "amount": rnd.randrange(50, 650, 10),
                          "currency": "HKD", "start_date": start,
                          "due_date": start + dt.timedelta(days), "record_id": f"FICTIONAL-LOAN-{n:03}"})
            rows["loan"].append(loans[-1])
        used = sum(x["amount"] for x in loans)
        k = len(rows["credit_limit"]) + 1
        rows["credit_limit"].append({"company_id": company, "amount": -(-int(used * rnd.uniform(1.1, 1.8)) // 100) * 100, "currency": "HKD",
                                     "valid_until": today + dt.timedelta(rnd.randint(60, 360)), "record_id": f"FICTIONAL-LIMIT-{k:03}"})
        rating = rnd.randint(2, 4)
        for days in (rnd.randint(400, 500), rnd.randint(30, 120)):
            rows["internal_rating"].append({"company_id": company, "rating_date": today - dt.timedelta(days), "rating": rating,
                                            "record_id": f"FICTIONAL-RATING-{len(rows['internal_rating']) + 1:03}"})
            rating = max(1, min(5, rating + rnd.choice([-1, 0, 1])))
    OUT.mkdir(parents=True, exist_ok=True)
    for t, cols in columns.items():
        with (OUT / f"{t}.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, cols, lineterminator="\n")
            w.writeheader()
            w.writerows(rows[t])
        print(f"{t}: {len(rows[t])} fictional rows")


if __name__ == "__main__":
    main()
