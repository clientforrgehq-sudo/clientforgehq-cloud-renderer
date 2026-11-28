"""Typed failures. Every failure carries a fixed reason code that the callback can report.

Reason codes are an enum on purpose: free text from a failure could leak private content
(headlines, subtitle text, file names) into a public run page or a callback.
"""

REASONS = (
    "ok",
    "invalid_spec",
    "not_approved",
    "license_blocked",
    "asset_unavailable",
    "asset_invalid",
    "asset_forbidden",
    "narration_invalid",
    "sync_mismatch",
    "render_error",
    "qc_failed",
    "upload_failed",
    "auth_failed",
    "drive_quota",
    "not_configured",
    "rerun_rejected",
    "cancelled",
    "unexpected",
)


class RenderError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        assert reason in REASONS, reason
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class SpecError(RenderError):
    def __init__(self, detail: str, reason: str = "invalid_spec"):
        super().__init__(reason, detail)
