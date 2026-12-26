#!/usr/bin/env python3
"""Prepare a balanced regional search plan; this does not retrieve news."""

import argparse
import datetime as dt
import json


REGIONS = [
    ("North America", "English", "United States Canada Mexico", "customs tariff recall port trade", "flood wildfire supply disruption procurement goods"),
    ("Latin America and Caribbean", "Spanish/Portuguese", "América Latina Brasil México Caribe", "comercio exterior aduana puerto exportación importação", "inundación sequía suministro demanda importación"),
    ("Europe", "English", "Europe EU UK", "trade customs anti-dumping product safety port", "storm factory shutdown supply demand goods"),
    ("Middle East", "English/Arabic", "Middle East Gulf Turkey", "trade customs port freight payment import export", "flood conflict supply disruption goods"),
    ("Central and South Asia", "English", "India Pakistan Bangladesh Central Asia", "customs tariff import export port procurement", "flood drought factory supply demand goods"),
    ("East and Southeast Asia", "English/local language", "East Asia Southeast Asia ASEAN", "customs tariff recall port trade goods", "typhoon flood factory supply demand imports"),
    ("Africa", "English/French", "Africa Afrique", "customs tariff port import export trade", "flood drought procurement shelter food supply"),
    ("Oceania", "English", "Australia New Zealand Pacific", "customs biosecurity port trade goods", "cyclone flood supply demand imports"),
]


def build(day: dt.date) -> list[dict[str, str]]:
    label = day.strftime("%d %B %Y")
    iso = day.isoformat()
    rows = []
    for region, language, places, direct, indirect in REGIONS:
        for lane, terms in (("direct_trade", direct), ("indirect_signal", indirect)):
            rows.append({
                "date": iso,
                "region": region,
                "lane": lane,
                "language_hint": language,
                "query": f'"{label}" {places} {terms}',
                "status": "not_run",
            })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=dt.date.fromisoformat, help="Beijing reporting date, YYYY-MM-DD")
    args = parser.parse_args()
    print(json.dumps({"reporting_date_bj": args.date.isoformat(), "queries": build(args.date)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
