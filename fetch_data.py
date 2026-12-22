            "state": (row.get("state"), OPEN_STATE),
            "assignment_group": (
                row.get("assignment_group.name") or row.get("assignment_group"),
                ASSIGNMENT_GROUP,
            ),
            "cat_item": (
                row.get("cat_item.name") or row.get("cat_item"),
                CATALOG_ITEM,
            ),
            "short_description": (row.get("short_description"), SHORT_DESCRIPTION),
        }

        missing = [name for name, (value, _) in checks.items()
                   if not display_value(value)]
        if missing:
            raise ServiceNowError(
                f"{display_value(row.get('number'))}: missing readable field(s): "
                + ", ".join(missing)
            )

        if all(same(value, expected) for value, expected in checks.values()):
            candidates.append(row)
        else:
            print("Skipping nonmatching request:", display_value(row.get("number")))

    return candidates


def save_json(records, fetched_count, hours):
    """Atomically replace a read-only candidate snapshot after successful retrieval."""
    payload = {
        "table": TABLE,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
        "encoded_query": build_query(hours),
        "lookback_hours": hours,
        "total_fetched": fetched_count,
        "total_records": len(records),
        "results": records,
    }
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = OUTPUT_FILE.with_suffix(".tmp")
    temp_file.write_text(json.dumps(payload, indent=4, ensure_ascii=False),
                         encoding="utf-8")
    temp_file.replace(OUTPUT_FILE)
    print("JSON saved:", OUTPUT_FILE)


def main():
    parser = argparse.ArgumentParser(description="Fetch QA Spotfire migration requests.")
    parser.add_argument("--hours", type=int, default=24, help="Update lookback window")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be positive")

    client = None
    try:
