"""Hosted mode: audits waiting and running. One per person, a few at a time for the whole server.

A job can be stopped at any moment (the person cancels or signs out, or it takes too long). Every call to Azure asks the
job for its token first, so a stopped job can't make another call, and its half-made report is thrown away.
"""

import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from azure_client import ARM, AzureError
from collect_details import DATABRICKS_RESOURCE
from repo_scan import AZURE_DEVOPS_RESOURCE


class Stopped(Exception):
    """Not an AzureError on purpose: collectors carry on after those, and a stopped audit must not."""


class SignedOut(AzureError):
    """The sign-in an Azure call needs is over."""


class Busy(Exception):
    """This person already has an audit, or the queue is full. The message is shown to them."""


class Job:
    def __init__(self, minutes):
        self.state, self.step, self.message = 'queued', None, None
        self.created, self.started, self.finished = time.time(), None, None
        self._minutes, self._stop = minutes, threading.Event()

    def check(self):
        if self._stop.is_set():
            raise Stopped('The audit was stopped.')
        if self.started and time.time() - self.started > self._minutes * 60:
            raise Stopped(f'The audit was stopped: it took longer than {self._minutes} minutes.')

    def progress(self, text):
        self.check()
        self.step = text

    def sleep(self, seconds):
        """Wait between retries, but not once the job is stopped."""
        self._stop.wait(seconds)
        self.check()

    def stop(self):
        self._stop.set()

    @property
    def active(self):
        return self.state in ('queued', 'running')


class JobTokens:
    """A person's tokens, for one job: Azure's management API and Azure DevOps, Databricks if they connected it, and only
    while the job runs."""

    def __init__(self, tokens, job, databricks=False):
        self._tokens, self._job, self._databricks = tokens, job, databricks

    def token(self, resource=ARM):
        self._job.check()
        if resource == DATABRICKS_RESOURCE and not self._databricks:
            raise AzureError('Not looked inside. Use Connect Databricks under New audit.')
        if resource not in (ARM, AZURE_DEVOPS_RESOURCE, DATABRICKS_RESOURCE):
            raise AzureError('Hosted audits only read Azure, Azure DevOps and Databricks')
        try:
            return self._tokens.token(resource)
        except SignedOut as e:  # stop the whole audit: carrying on would make a report with parts missing
            self._job.stop()
            raise Stopped(f'The audit was stopped. {e}') from None


class AuditQueue:
    def __init__(self, running=2, waiting=20, minutes=30):
        self._pool = ThreadPoolExecutor(running, thread_name_prefix='audit')
        self._limit, self._minutes = running + waiting, minutes
        self._jobs, self._lock = {}, threading.Lock()

    def submit(self, person, work):
        """Run work(job) when it's this job's turn. Its return value is ignored; what it raises ends the job."""
        with self._lock:
            mine = self._jobs.get(person.key)
            if mine and mine.active:
                raise Busy('You already have an audit running. Start another when it finishes.')
            if sum(j.active for j in self._jobs.values()) >= self._limit:
                raise Busy('Many audits are waiting. Try again in a few minutes.')
            job = self._jobs[person.key] = Job(self._minutes)
            self._pool.submit(self._run, job, work)
            return job

    @staticmethod
    def _run(job, work):
        state = 'failed'
        try:
            job.check()
            job.state, job.started = 'running', time.time()
            work(job)
            state = 'finished'
        except (Stopped, AzureError) as e:
            job.message = str(e)
        except Exception as e:  # the server's log gets where it failed, not the message: it may name someone's resources
            job.message = 'The audit failed because of a problem in AppTrace.'
            at = traceback.extract_tb(e.__traceback__)[-1]
            print(f'Audit failed: {type(e).__name__} at {at.filename.rsplit("/", 1)[-1]}:{at.lineno}', file=sys.stderr)
        finally:
            job.finished, job.state = time.time(), state

    def status(self, person):
        """This person's last audit, or 'idle'."""
        with self._lock:
            job = self._jobs.get(person.key)
            if not job:
                return {'state': 'idle'}
            ahead = sum(j.state == 'queued' and j.created < job.created for j in self._jobs.values()) if job.state == 'queued' else 0
            iso = lambda t: t and datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds')
            return {'state': job.state, 'step': job.step, 'message': job.message, 'ahead': ahead,
                    'startedAt': iso(job.started), 'finishedAt': iso(job.finished)}

    def busy(self, person):
        with self._lock:
            job = self._jobs.get(person.key)
            return bool(job and job.active)

    def stop(self, person):
        with self._lock:
            job = self._jobs.get(person.key)
        if job and job.active:
            job.stop()

    def forget_old(self, hours=24):
        with self._lock:
            for key in [k for k, j in self._jobs.items() if not j.active and time.time() - j.finished > hours * 3600]:
                del self._jobs[key]
