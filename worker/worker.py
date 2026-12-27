
import logging
import os
import signal
import threading
import uuid

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from banking.database import SessionLocal
from banking.models import Transaction, TransactionStatus
from banking.services.config import get_setting
from banking.services.transactions import mark_transfer_failed, process_transfer

logger = logging.getLogger("payment-worker")

MAX_ATTEMPTS = int(os.getenv("WORKER_MAX_ATTEMPTS", "3"))
MAX_BACKOFF = 30.0


class PaymentWorker:
    def __init__(
        self,
        session_factory=SessionLocal,
        batch_size=None,
        max_attempts=MAX_ATTEMPTS,
    ):
        self.session_factory = session_factory

        # An explicit batch_size is useful for tests and manual overrides.
        # Otherwise, use the versioned configuration setting.
        self.batch_size = batch_size

        self.max_attempts = max_attempts
        self._attempts: dict[uuid.UUID, int] = {}
        self._stop = threading.Event()

    def stop(self, *_):
        self._stop.set()

    def _get_batch_size(self) -> int:
        if self.batch_size is not None:
            return self.batch_size

        return get_setting("worker_batch_size", self.session_factory)

    def _get_poll_interval(self) -> float:
        return float(
            get_setting(
                "worker_poll_interval_seconds",
                self.session_factory,
            )
        )

    def fetch_pending_ids(self) -> list[uuid.UUID]:
        """Oldest pending transfers first. Includes health-check test transfers."""
        batch_size = self._get_batch_size()

        with self.session_factory() as db:
            query = (
                select(Transaction.id)
                .where(Transaction.status == TransactionStatus.PENDING.value)
                .order_by(Transaction.created_at, Transaction.id)
                .limit(batch_size)
            )
            return list(db.execute(query).scalars())

    def handle(self, transaction_id: uuid.UUID) -> bool:
        """Process one transfer. Returns True if it was processed."""
        try:
            with self.session_factory() as db:
                txn = process_transfer(db, transaction_id)
                status = txn.status if txn else None

        except OperationalError:
            raise  # Database trouble is temporary and not this transfer's fault.

        except Exception:
            attempts = self._attempts.get(transaction_id, 0) + 1
            self._attempts[transaction_id] = attempts

            logger.exception(
                "Transfer %s failed to process (attempt %d of %d)",
                transaction_id,
                attempts,
                self.max_attempts,
            )

            if attempts >= self.max_attempts:
                with self.session_factory() as db:
                    mark_transfer_failed(
                        db,
                        transaction_id,
                        "Processing error",
                    )

                self._attempts.pop(transaction_id, None)
                logger.error(
                    "Transfer %s marked failed after repeated errors",
                    transaction_id,
                )

            return False

        self._attempts.pop(transaction_id, None)

        logger.info(
            "Transfer %s processed: %s",
            transaction_id,
            status,
        )
        return True

    def run_once(self) -> int:
        """Process one batch of pending transfers. Returns how many were processed."""
        processed = 0

        for transaction_id in self.fetch_pending_ids():
            if self._stop.is_set():
                break

            if self.handle(transaction_id):
                processed += 1

        return processed

    def run_forever(self) -> None:
        logger.info("Payment worker started")
        backoff = 0.0

        while not self._stop.is_set():
            try:
                processed = self.run_once()
                backoff = 0.0

                if processed == 0:
                    # Read the latest setting each time the worker becomes idle.
                    self._stop.wait(self._get_poll_interval())

            except OperationalError:
                backoff = min(backoff * 2 or 1.0, MAX_BACKOFF)

                logger.warning(
                    "Database unavailable, retrying in %.0f seconds",
                    backoff,
                )

                self._stop.wait(backoff)

        logger.info("Payment worker stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    worker = PaymentWorker()

    signal.signal(signal.SIGINT, worker.stop)
    signal.signal(signal.SIGTERM, worker.stop)

    worker.run_forever()


if __name__ == "__main__":
    main()
