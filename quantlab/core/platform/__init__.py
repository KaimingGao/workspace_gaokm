"""Platform archive: jobs, manifests, decisions, memory, feedback.

Canonical import path is ``core.platform.<module>``; root ``core.<module>``
shims have been removed.
"""

from . import (
    decision_record,
    feedback_suggest,
    job_progress,
    memory_store,
    run_manifest,
    schedule_jobs,
)

__all__ = [
    "decision_record",
    "feedback_suggest",
    "job_progress",
    "memory_store",
    "run_manifest",
    "schedule_jobs",
]
