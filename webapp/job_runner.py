"""Persistent SQLite job store and 3-stage decoupled concurrent pipeline.

Pipeline stages:
  Stage 1: Media Acquisition Pool (up to 2 concurrent workers)
  Stage 2: Serialized Local ASR Worker (persistent in-memory SenseVoice + VAD)
  Stage 3: LLM Commerce Review & Export Pool (up to 3 concurrent workers)
"""
import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor


def save_job(connect, job):
    try:
        with connect() as db:
            db.execute(
                """INSERT INTO jobs(
                    id, account_id, account_name, mode, destination, kind, status,
                    total, done, created_at, started_at, finished_at,
                    stage, stage_percent, stage_detail, current_title,
                    ids_json, saved_json, notes_json, errors_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status, total=excluded.total, done=excluded.done,
                    started_at=excluded.started_at, finished_at=excluded.finished_at,
                    stage=excluded.stage, stage_percent=excluded.stage_percent,
                    stage_detail=excluded.stage_detail, current_title=excluded.current_title,
                    saved_json=excluded.saved_json, notes_json=excluded.notes_json,
                    errors_json=excluded.errors_json""",
                (
                    job['id'], job.get('account_id', ''), job.get('account', ''),
                    job.get('mode', ''), job.get('destination', 'project'), job.get('kind', ''),
                    job.get('status', 'queued'), int(job.get('total', 0)), int(job.get('done', 0)),
                    job.get('created_at'), job.get('started_at'), job.get('finished_at'),
                    job.get('stage', ''), job.get('stage_percent'), job.get('stage_detail', ''),
                    job.get('current', ''),
                    json.dumps(job.get('ids', []), ensure_ascii=False),
                    json.dumps(job.get('saved', []), ensure_ascii=False),
                    json.dumps(job.get('notes', []), ensure_ascii=False),
                    json.dumps(job.get('errors', []), ensure_ascii=False),
                ),
            )
    except Exception:
        pass


def save_job_item(connect, jid, work_id, title, status, stage='', error=''):
    try:
        with connect() as db:
            db.execute(
                """INSERT INTO job_items(job_id, work_id, title, status, stage, error, updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(job_id, work_id) DO UPDATE SET
                    status=excluded.status, stage=excluded.stage,
                    error=excluded.error, updated_at=excluded.updated_at""",
                (jid, str(work_id), str(title or '')[:200], status, str(stage or '')[:120],
                 str(error or '')[:300], time.time()),
            )
    except Exception:
        pass


def load_jobs(connect, mark_interrupted=False, limit=100):
    loaded = {}
    try:
        with connect() as db:
            if mark_interrupted:
                db.execute(
                    """UPDATE jobs SET status='interrupted', stage='服务重启中断，可继续未完成项',
                       stage_percent=NULL, finished_at=COALESCE(finished_at, ?)
                       WHERE status IN ('queued','running')""",
                    (time.time(),),
                )
                db.execute(
                    """UPDATE job_items SET status='interrupted', updated_at=?
                       WHERE status IN ('queued','running')""",
                    (time.time(),),
                )
            rows = db.execute(
                'SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?', (limit,)
            ).fetchall()
        for r in reversed(rows):
            loaded[r['id']] = {
                'id': r['id'],
                'account_id': r['account_id'],
                'account': r['account_name'],
                'mode': r['mode'],
                'destination': r['destination'],
                'kind': r['kind'] or '',
                'status': r['status'],
                'total': r['total'],
                'done': r['done'],
                'created_at': r['created_at'],
                'started_at': r['started_at'],
                'finished_at': r['finished_at'],
                'stage': r['stage'] or '',
                'stage_percent': r['stage_percent'],
                'stage_detail': r['stage_detail'] or '',
                'current': r['current_title'] or '',
                'ids': json.loads(r['ids_json'] or '[]'),
                'saved': json.loads(r['saved_json'] or '[]'),
                'notes': json.loads(r['notes_json'] or '[]'),
                'errors': json.loads(r['errors_json'] or '[]'),
            }
    except Exception:
        pass
    return loaded


def unfinished_work_ids(connect, job):
    saved = set(job.get('saved') or [])
    try:
        with connect() as db:
            rows = db.execute(
                "SELECT work_id, status FROM job_items WHERE job_id=?", (job['id'],)
            ).fetchall()
        if rows:
            done_ids = {r['work_id'] for r in rows if r['status'] == 'done'}
            return [wid for wid in job.get('ids', []) if wid not in done_ids]
    except Exception:
        pass
    return [wid for wid in job.get('ids', []) if wid not in saved]


def delete_jobs(connect, job_ids):
    """Delete persisted job and job_item records for the given job IDs."""
    ids = [str(jid) for jid in (job_ids or []) if jid]
    if not ids:
        return 0
    placeholders = ','.join('?' for _ in ids)
    with connect() as db:
        db.execute(f'DELETE FROM job_items WHERE job_id IN ({placeholders})', ids)
        cur = db.execute(f'DELETE FROM jobs WHERE id IN ({placeholders})', ids)
        return cur.rowcount or 0


def delete_completed_jobs(connect, extra_ids=None):
    """Delete all persisted jobs with status='done' (plus extra_ids) and their job_items."""
    ids = set(str(jid) for jid in (extra_ids or []) if jid)
    with connect() as db:
        rows = db.execute("SELECT id FROM jobs WHERE status='done'").fetchall()
    ids.update(r['id'] for r in rows)
    return delete_jobs(connect, list(ids))


def run_pipeline(items, cancel_event, stage1_prepare, stage2_asr, stage3_finalize,
                 on_error, on_cancelled, download_workers=2, llm_workers=3):
    """Execute items through Stage 1 (media) -> Stage 2 (ASR) -> Stage 3 (LLM/export).

    Each stage decouples IO/ASR/LLM so batch jobs overlap download, transcription, and LLM calls
    while preserving strict ordering of transcript commit before LLM review per item.
    """
    if not items:
        return

    asr_queue = queue.Queue()
    llm_queue = queue.Queue()

    def run_stage1_item(ctx):
        if cancel_event.is_set():
            on_cancelled(ctx)
            return
        try:
            res = stage1_prepare(ctx)
            if cancel_event.is_set() and not res.get('transcript_ready'):
                on_cancelled(ctx)
                return
            if res.get('needs_asr'):
                asr_queue.put((ctx, res))
            else:
                llm_queue.put((ctx, res))
        except Exception as exc:
            on_error(ctx, exc)

    def stage2_loop():
        try:
            while True:
                pkt = asr_queue.get()
                if pkt is None:
                    return
                ctx, res = pkt
                if cancel_event.is_set():
                    on_cancelled(ctx)
                    continue
                try:
                    res = stage2_asr(ctx, res)
                    llm_queue.put((ctx, res))
                except Exception as exc:
                    on_error(ctx, exc)
        finally:
            for _ in range(llm_workers):
                llm_queue.put(None)

    def stage3_loop():
        while True:
            pkt = llm_queue.get()
            if pkt is None:
                return
            ctx, res = pkt
            if cancel_event.is_set():
                on_cancelled(ctx)
                continue
            try:
                stage3_finalize(ctx, res)
            except Exception as exc:
                on_error(ctx, exc)

    # Start Stage 2 (single persistent ASR lane) and Stage 3 (concurrent LLM pool)
    asr_thread = threading.Thread(target=stage2_loop, daemon=True)
    asr_thread.start()
    llm_threads = [threading.Thread(target=stage3_loop, daemon=True) for _ in range(llm_workers)]
    for t in llm_threads:
        t.start()

    # Drive Stage 1 with bounded download concurrency
    n_dl = max(1, min(download_workers, len(items)))
    with ThreadPoolExecutor(max_workers=n_dl) as dl_pool:
        futures = [dl_pool.submit(run_stage1_item, ctx) for ctx in items]
        for fut in futures:
            fut.result()

    # Signal Stage 2 no more items will arrive; Stage 2 will then signal Stage 3
    asr_queue.put(None)
    asr_thread.join()
    for t in llm_threads:
        t.join()
