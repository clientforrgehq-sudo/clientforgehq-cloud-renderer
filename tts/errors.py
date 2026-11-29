"""Typed TTS failures. Every failure carries a fixed reason code the callback can report.

Reason codes are an enum on purpose: free text from a failure could leak the private script into a public run page or a
callback. renderer/errors.py is deliberately not modified; Drive-client failures (RenderError) are mapped by `from_render`.
"""

REASONS = (
    "ok",
    "invalid_spec",
    "not_approved",
    "script_invalid",
    "voice_unsupported",
    "model_load_failed",
    "synthesis_failed",
    "audio_empty",
    "audio_invalid",
    "audio_limit_exceeded",
    "qc_failed",
    "upload_failed",
    "auth_failed",
    "drive_quota",
    "asset_unavailable",
    "asset_invalid",
    "asset_forbidden",
    "not_configured",
    "rerun_rejected",
    "cancelled",
    "unexpected",
)


class TtsError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        assert reason in REASONS, reason
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class SpecError(TtsError):
    def __init__(self, detail: str, reason: str = "invalid_spec"):
        super().__init__(reason, detail)


def from_render(e: Exception) -> TtsError:
    """Map a renderer.errors.RenderError (raised by the shared Drive client) onto a TTS reason; unknown -> unexpected."""
    reason = getattr(e, "reason", "unexpected")
    return TtsError(reason if reason in REASONS else "unexpected", getattr(e, "detail", ""))
