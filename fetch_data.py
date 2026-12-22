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
        client = ServiceNowClient()
        records = fetch_tickets(client, args.hours)
        candidates = filter_open_requests(records)
        save_json(candidates, len(records), args.hours)
        print("\nTotal fetched:", len(records))
        print("Matching open migration requests:", len(candidates))
        return 0
    except (ServiceNowError, ValueError, requests.RequestException, OSError) as error:
        # Do not print credentials, tokens or raw HTTP error bodies.
        print("ERROR:", str(error) if isinstance(error, ServiceNowError)
              else type(error).__name__)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
