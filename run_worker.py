"""Standalone background worker process for asynchronous repository indexing."""

import argparse
import logging
import signal
import sys
import time

from app.config import settings
from app.worker.queue import RedisRqQueue, SqliteJobQueue, get_queue
from app.worker.worker_tasks import process_repository_indexing

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("worker")

_RUNNING = True


def _signal_handler(sig, frame):
    global _RUNNING
    logger.info("Shutdown signal received. Finishing active job and exiting...")
    _RUNNING = False


def run_worker(single_run: bool = False, poll_interval: float = 1.0) -> None:
    """Run the background worker loop consuming indexing jobs from the queue."""
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    queue = get_queue()

    if isinstance(queue, RedisRqQueue):
        logger.info("Starting Redis RQ worker on queue 'repo_indexer' (Connection: %s)...", settings.redis_url)
        from rq import SimpleWorker  # SimpleWorker is Windows-safe (no os.fork)

        while _RUNNING:
            try:
                worker = SimpleWorker(["repo_indexer"], connection=queue.client)
                worker.work(burst=single_run)
                if single_run or not _RUNNING:
                    break
            except Exception as rq_err:
                logger.warning("Redis RQ worker interrupted (%s). Retrying in 2s...", rq_err)
                time.sleep(2.0)
        return

    # SQLite queue loop (zero-dependency Windows and local fallback)
    logger.info("Starting SQLite transactional worker loop (poll interval: %.1fs)...", poll_interval)
    logger.info("Worker is ready. Waiting for repository indexing jobs...")

    while _RUNNING:
        try:
            job = queue.fetch_next_job(timeout=poll_interval)
            if job:
                job_id = job["job_id"]
                repo_id = job["repo_id"]
                force_reindex = job.get("force_reindex", False)
                logger.info("Acquired job %s for repository '%s'", job_id, repo_id)
                try:
                    process_repository_indexing(repo_id, force_reindex=force_reindex)
                    queue.complete_job(job_id)
                    logger.info("Successfully finished job %s for '%s'", job_id, repo_id)
                except Exception as task_err:
                    queue.fail_job(job_id, str(task_err))
                    logger.error("Job %s failed with error: %s", job_id, task_err)

                if single_run:
                    break
            else:
                if single_run:
                    logger.info("Single-run mode: No pending jobs. Exiting.")
                    break
                time.sleep(poll_interval)
        except Exception as loop_err:
            logger.error("Unexpected error in worker loop: %s", loop_err)
            time.sleep(poll_interval)

    logger.info("Worker stopped cleanly.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="RepoChat Background Indexing Worker")
    parser.add_argument("--single-run", action="store_true", help="Process pending jobs and exit.")
    parser.add_argument("--interval", type=float, default=1.0, help="Polling interval in seconds.")
    args = parser.parse_args()

    run_worker(single_run=args.single_run, poll_interval=args.interval)
