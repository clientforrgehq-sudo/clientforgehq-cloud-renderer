"""Fixed voice profiles. A spec names a PROFILE; it can never supply a voice id, speed or any model parameter.

Mapping is provisional until the owner approves it after listening to the benchmark samples
(docs/TTS.md, "Voice selection"). Published Kokoro-82M v1.0 grades: af_heart A, af_bella A-, af_nicole B-, am_michael C+.
"""
from __future__ import annotations

from dataclasses import dataclass

LANG = "en-us"  # fixed: American English only in Phase I
DEFAULT_PROFILE = "warm_professional"


@dataclass(frozen=True)
class Profile:
    voice: str      # Kokoro voice id
    speed: float    # fixed pace multiplier, always within 0.9-1.1
    note: str


PROFILES: dict[str, Profile] = {
    "warm_professional": Profile("af_heart", 1.0, "default: warm, clear American English female (grade A)"),
    "conversational": Profile("af_bella", 1.0, "friendly, conversational American English female (grade A-)"),
    "confident_marketing": Profile("am_michael", 1.0, "steady, confident American English male (grade C+)"),
    "natural_american": Profile("af_nicole", 1.1, "soft, natural American English female (grade B-, slow by nature)"),
}

assert DEFAULT_PROFILE in PROFILES
assert all(0.9 <= p.speed <= 1.1 for p in PROFILES.values())


def get(name: str) -> Profile:
    return PROFILES[name]
