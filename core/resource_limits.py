"""Single source of truth for guest upload limits.

The requested file limit is an operator preference, bounded by configured
processing memory and workspace/transport budgets. All layers use this policy.
"""
import os


def _int(name, default, minimum=1):
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def guest_upload_limits():
    requested = _int("IKRLS_GUEST_MAX_FILE_MB", 25)
    processing = _int("IKRLS_GUEST_PROCESSING_MAX_FILE_MB", 50)
    workspace = _int("IKRLS_GUEST_MAX_WORKSPACE_MB", 100)
    batch = _int("IKRLS_GUEST_MAX_UPLOAD_BATCH", 5)
    # Reserve 2 MiB of multipart metadata, and use a finite disk transfer budget.
    transport = min(256, _int("IKRLS_GUEST_MAX_REQUEST_MB", 256, 3))
    file_mb = min(requested, processing, workspace, transport - 2)
    body_mb = min(transport, file_mb * batch + 2)
    return {"max_file_mb": file_mb, "max_upload_batch": batch,
            "max_request_mb": body_mb, "max_workspace_mb": workspace}
