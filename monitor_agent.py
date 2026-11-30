
import time
import json
import hashlib
import logging

from datetime import datetime

from config import CHECK_INTERVAL_SECONDS
from excel_manager import ExcelManager


# ==========================================
# MODULE 3: MIGRATION MONITOR AGENT
# ==========================================

class MigrationMonitor:

    def __init__(self, excel_manager=None, on_request=None):

        self.excel_manager = excel_manager or ExcelManager()

        # Optional callback for the next module
        self.on_request = on_request

        # Stores the last observed state of each request
        self.request_history = {}

        self.running = False

        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)s | %(message)s"
        )

        self.logger = logging.getLogger("MigrationMonitor")

    # --------------------------------------
    # 1. Generate request fingerprint
    # --------------------------------------

    def generate_fingerprint(self, request):

        request_data = {
            "Migration_ID": request.get("Migration_ID"),
            "Report_Name": request.get("Report_Name"),
            "Source_Path": request.get("Source_Path"),
            "Migration_Type": request.get("Migration_Type"),
            "Destination_Path": request.get("Destination_Path")
        }

        request_json = json.dumps(
            request_data,
            sort_keys=True,
            default=str
        )

        fingerprint = hashlib.sha256(
            request_json.encode("utf-8")
        ).hexdigest()

        return fingerprint

    # --------------------------------------
    # 2. Identify new or updated requests
    # --------------------------------------

    def detect_changes(self, requests):

        eligible_requests = []

        for request in requests:

            migration_id = str(
                request.get("Migration_ID") or ""
            ).strip()

            status = str(
                request.get("Status") or ""
            ).strip().lower()

            if not migration_id:
                self.logger.warning(
                    "Ignoring row with missing Migration_ID."
                )
                continue

            # Only Pending requests are eligible
            if status != "pending":
                self.request_history[migration_id] = {
                    "status": status,
                    "fingerprint": self.generate_fingerprint(request)
                }
                continue

            current_fingerprint = self.generate_fingerprint(
                request
            )

            previous_state = self.request_history.get(
                migration_id
            )

            # New request
            if previous_state is None:

                self.logger.info(
                    f"New migration request detected: {migration_id}"
                )

                eligible_requests.append(request)

            # Existing request: check for changes
            elif (
                previous_state["status"] != "pending"
                or previous_state["fingerprint"] != current_fingerprint
            ):

                self.logger.info(
                    f"Updated migration request detected: {migration_id}"
                )

                eligible_requests.append(request)

            else:

                # No changes
                continue

            # Remember the current request state
            self.request_history[migration_id] = {
                "status": "pending",
                "fingerprint": current_fingerprint
            }

        return eligible_requests

    # --------------------------------------
    # 3. Process detected requests
    # --------------------------------------

    def process_requests(self, requests):

        for request in requests:

            migration_id = request.get("Migration_ID")

            self.logger.info(
                f"Submitting request for processing: {migration_id}"
            )

            try:

                if self.on_request:

                    self.on_request(request)

                else:

                    self.logger.info(
                        f"Request detected and ready for Module 4: "
                        f"{migration_id}"
                    )

            except Exception as error:

                self.logger.exception(
                    f"Callback failed for {migration_id}: {error}"
                )

    # --------------------------------------
    # 4. Execute one monitoring cycle
    # --------------------------------------

    def scan_once(self):

        self.logger.info("Checking Excel migration tracker...")

        try:

            requests = self.excel_manager.get_all_requests()

            # Check duplicate migration IDs
            self.excel_manager.validate_unique_ids(requests)

            # Detect new and updated requests
            changed_requests = self.detect_changes(requests)

            if changed_requests:

                self.logger.info(
                    f"{len(changed_requests)} eligible request(s) found."
                )

                self.process_requests(changed_requests)

            else:

                self.logger.info(
                    "No new or updated pending requests found."
                )

        except PermissionError:

            self.logger.warning(
                "Excel file is locked. Close Excel and retry."
            )

        except Exception as error:

            self.logger.exception(
                f"Monitoring cycle failed: {error}"
            )

    # --------------------------------------
    # 5. Start continuous monitoring
    # --------------------------------------

    def start(self):

        self.running = True

        self.logger.info(
            "Migration Monitor Agent started."
        )

        self.logger.info(
            f"Checking Excel every {CHECK_INTERVAL_SECONDS} seconds."
        )

        try:

            while self.running:

                self.scan_once()

                time.sleep(CHECK_INTERVAL_SECONDS)

        except KeyboardInterrupt:

            self.logger.info(
                "Monitoring stopped by user."
            )

        finally:

            self.running = False

            self.logger.info(
                "Migration Monitor Agent stopped."
            )

    # --------------------------------------
    # 6. Stop monitoring
    # --------------------------------------

    def stop(self):

        self.running = False


# ==========================================
# MODULE TEST
# ==========================================

if __name__ == "__main__":

    monitor = MigrationMonitor()

    monitor.start()
