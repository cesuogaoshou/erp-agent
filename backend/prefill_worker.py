import argparse
import logging
import signal
from threading import Event

from sqlalchemy.exc import OperationalError

from backend.prefill_jobs import run_once
from backend.storage import database, database_url


def main():
    parser = argparse.ArgumentParser(description="Run the durable model prefill worker.")
    parser.add_argument("--once", action="store_true", help="Attempt to process one task and exit.")
    args = parser.parse_args()
    engine = database(database_url())
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    try:
        if args.once:
            run_once(engine)
            return
        while not stopping.is_set():
            try:
                if run_once(engine):
                    continue
            except OperationalError:
                logging.getLogger(__name__).warning("Prefill jobs database operation failed; retrying.")
            stopping.wait(1)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
