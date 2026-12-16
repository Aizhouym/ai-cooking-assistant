"""Durable recipe jobs for the single-worker demo; payloads never leave this server."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from pathlib import Path

from fastapi import HTTPException

LOG = logging.getLogger('uvicorn.error')


class JobStore:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv('COOK_JOB_DB', Path(__file__).resolve().parent.parent / '.runtime/jobs.sqlite3'))
        self.running = {}
        self.runner = None
        self.schema = None
        self.semaphore = None

    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        con.execute('''CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, request_key TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL, stage TEXT NOT NULL, result TEXT, error TEXT, created REAL, updated REAL,
            UNIQUE(owner, request_key))''')
        con.execute('DELETE FROM jobs WHERE updated < ?', (time.time() - 7*86400,))
        con.commit()
        return con

    def start(self, runner, schema):
        self.runner, self.schema = runner, schema
        self.semaphore = asyncio.Semaphore(2)
        with self.db() as db:
            db.execute("UPDATE jobs SET status='queued', stage='Queued after server restart' WHERE status='running'")
            pending = db.execute("SELECT id FROM jobs WHERE status='queued'").fetchall()
        for row in pending:
            self.launch(row['id'])

    async def stop(self):
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.running.clear()

    def get(self, job_id, owner):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=? AND owner=?', (job_id, owner)).fetchone()
        if not row:
            raise HTTPException(404, 'This saved task was not found. It may have expired after seven days. Please generate again.')
        value = dict(row)
        return {key: value[key] for key in ('id', 'status', 'stage', 'created', 'updated')} | {
            'result': json.loads(row['result']) if row['result'] else None,
            'error': json.loads(row['error']) if row['error'] else None,
            'request_id': row['id'],
        }

    def create(self, owner, key, payload):
        with self.db() as db:
            existing = db.execute('SELECT id, payload FROM jobs WHERE owner=? AND request_key=?', (owner, key)).fetchone()
            encoded = payload.model_dump_json()
            if existing:
                if existing['payload'] != encoded:
                    raise HTTPException(409, 'This request number already belongs to different preferences. Start a new request.')
                return self.get(existing['id'], owner)
            count = db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running','queued')").fetchone()[0]
            if count >= 12:
                raise HTTPException(429, 'The kitchen is busy. Your inputs are saved; please retry in a moment.')
            job_id = uuid.uuid4().hex
            now = time.time()
            db.execute('INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       (job_id, owner, key, encoded, 'queued', 'Waiting for an available kitchen', None, None, now, now))
        self.launch(job_id)
        return self.get(job_id, owner)

    def update(self, job_id, **values):
        values['updated'] = time.time()
        with self.db() as db:
            db.execute('UPDATE jobs SET ' + ', '.join(f'{key}=?' for key in values) + ' WHERE id=?',
                       (*values.values(), job_id))

    def launch(self, job_id):
        if job_id not in self.running:
            task = asyncio.create_task(self.run(job_id))
            self.running[job_id] = task
            task.add_done_callback(lambda task: self.running.pop(job_id, None))

    async def run(self, job_id):
        async with self.semaphore:
            with self.db() as db:
                row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row or row['status'] != 'queued':
                return
            started = time.monotonic()
            self.update(job_id, status='running', stage='Checking the library and creating suitable recipes')
            try:
                # Upper bound includes the model's retry and network timeouts.
                result = await asyncio.wait_for(self.runner(self.schema.model_validate_json(row['payload'])), timeout=390)
                self.update(job_id, status='succeeded', stage='Your recipes are ready', result=result.model_dump_json())
                LOG.info('recipe_job id=%s status=succeeded elapsed_s=%.2f trace=%s', job_id, time.monotonic()-started, json.dumps(result.trace))
            except asyncio.CancelledError:
                # Explicit cancellation sets status first; shutdown leaves jobs resumable.
                with self.db() as db:
                    current = db.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
                if current and current['status'] != 'cancelled':
                    self.update(job_id, status='queued', stage='Waiting for server restart')
                raise
            except Exception as exc:
                status = exc.status_code if isinstance(exc, HTTPException) else 504 if isinstance(exc, TimeoutError) else 500
                detail = exc.detail if isinstance(exc, HTTPException) else (
                    'Recipe generation took too long. Try fewer restrictions or retry.' if status == 504 else
                    'The server could not finish this recipe. Your preferences are saved; please retry.')
                self.update(job_id, status='failed', stage='Needs your attention', error=json.dumps({'status': status, 'detail': detail, 'request_id': job_id}))
                LOG.error('recipe_job id=%s status=failed code=%s elapsed_s=%.2f', job_id, status, time.monotonic()-started)

    def cancel(self, job_id, owner):
        current = self.get(job_id, owner)
        if current['status'] in {'queued', 'running'}:
            self.update(job_id, status='cancelled', stage='Cancelled — edit your preferences and try again')
            if job_id in self.running:
                self.running[job_id].cancel()
        return self.get(job_id, owner)


def owner_key(value):
    try:
        uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, 'A valid kitchen session is required. Reload the page.') from None
    return hashlib.sha256(value.encode()).hexdigest()


jobs = JobStore()
