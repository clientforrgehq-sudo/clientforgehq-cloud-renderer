import copy

import pytest

from tts import audio, profiles
from tts.errors import SpecError
from tts.spec import (MAX_ESTIMATED_S, MAX_SCRIPT_CHARS, MAX_SCRIPT_WORDS, estimate_duration_s, validate_script,
                      validate_spec)

from .tts_helpers import REQ, SCRIPT, good_spec


def reason(spec, rid=REQ):
    with pytest.raises(SpecError) as e:
        validate_spec(spec, rid)
    return e.value.reason


def test_valid_spec_normalizes_script():
    r = validate_spec(good_spec(script="  " + SCRIPT + "\n"), REQ)
    assert r["script"] == SCRIPT and r["voice_profile"] == "warm_professional" and r["output_format"] == "mp3"


@pytest.mark.parametrize("spec", ["text", [], None, 5])
def test_spec_must_be_an_object(spec):
    assert reason(spec) == "invalid_spec"


def test_unknown_and_missing_keys_rejected():
    assert reason(good_spec(extra="x")) == "invalid_spec"
    assert reason(good_spec(voice="af_heart")) == "invalid_spec"      # raw voice ids can never be supplied
    for k in good_spec():
        s = copy.deepcopy(good_spec()); del s[k]
        assert reason(s) == "invalid_spec"


@pytest.mark.parametrize("v", [2, 0, "1", True, None])
def test_schema_version(v):
    assert reason(good_spec(schema_version=v)) == "invalid_spec"


@pytest.mark.parametrize("bad", ["otherrequest_id_0000", "", 5, None, REQ + "\n", "short"])
def test_request_id_mismatch_or_malformed(bad):
    assert reason(good_spec(request_id=bad)) == "invalid_spec"


def test_request_id_must_equal_dispatched_input():
    assert reason(good_spec(), rid="cfhq-tts-test-0000000002") == "invalid_spec"


@pytest.mark.parametrize("flag", [False, None, "true", 1, "yes", 0])
def test_approval_flag_must_be_literal_true(flag):
    assert reason(good_spec(approved_for_tts=flag)) == "not_approved"


def test_approval_is_checked_before_content():
    assert reason(good_spec(approved_for_tts=False, script="")) == "not_approved"


@pytest.mark.parametrize("vp", ["af_heart", "unknown", "", None, 5, "warm_professional ", "WARM_PROFESSIONAL", ["warm_professional"]])
def test_unsupported_voice_profile(vp):
    assert reason(good_spec(voice_profile=vp)) == "voice_unsupported"


@pytest.mark.parametrize("name", sorted(profiles.PROFILES))
def test_every_approved_profile_validates(name):
    assert validate_spec(good_spec(voice_profile=name), REQ)["voice_profile"] == name


@pytest.mark.parametrize("fmt", ["wav", "MP3", "mp3; rm -rf /", "", None, 5, "ogg"])
def test_output_format_allow_list(fmt):
    assert reason(good_spec(output_format=fmt)) == "invalid_spec"


@pytest.mark.parametrize("script", [
    "", "   ", "ab", "x" * (MAX_SCRIPT_CHARS + 1), " ".join(["word"] * (MAX_SCRIPT_WORDS + 1)), "Hello {name} there friend", "back\\slash text here",
    "say <b>this</b> now", "hello \x00 world there", "TODO write this script", "{{hook}} and more words", "lorem ipsum dolor sit",
    "visit https://example.com today", "go to www.example.com now", "12345 67890 !!!!", 123, None, ["a"], "tick `cmd` here",
])
def test_invalid_scripts(script):
    assert reason(good_spec(script=script)) == "script_invalid"


def test_script_text_never_appears_in_errors():
    secret = "SuperSecretCampaignLine {{private}} www.private.example"
    with pytest.raises(SpecError) as e:
        validate_spec(good_spec(script=secret), REQ)
    assert "SuperSecret" not in str(e.value) and "private" not in str(e.value)


def test_boundary_lengths_and_whitespace_allowed():
    assert validate_script("Hello there friend.\nSecond line\twith tab.")
    assert validate_script("a" * 4 + "b")  # exactly the minimum
    assert len(validate_script("word " * 100)) <= MAX_SCRIPT_CHARS


# ---- script length limit and estimated duration (checked before any model download or synthesis) -----------------
LONG_CHARS = " ".join(["abcdefgh"] * 98)   # 98 words / 881 chars: inside both hard caps, estimated at ~58.7 s at speed 1.0


def test_limits_are_about_140_words_and_estimate_stays_under_the_qc_ceiling():
    assert MAX_SCRIPT_WORDS == 140 and MAX_ESTIMATED_S < audio.MAX_DURATION_S
    assert estimate_duration_s(" ".join(["go"] * MAX_SCRIPT_WORDS)) <= MAX_ESTIMATED_S   # the word cap alone can never exceed it


def test_word_cap_boundary():
    assert validate_script(" ".join(["go"] * MAX_SCRIPT_WORDS))
    with pytest.raises(SpecError) as e:
        validate_script(" ".join(["go"] * (MAX_SCRIPT_WORDS + 1)))
    assert e.value.reason == "script_invalid"


def test_estimate_uses_the_slower_of_words_and_characters():
    assert estimate_duration_s(" ".join(["go"] * 100)) == 40.0                     # word-bound: 100 / 2.5
    assert estimate_duration_s("a" * 300) == 20.0                                  # char-bound: 300 / 15
    assert estimate_duration_s(LONG_CHARS) > MAX_ESTIMATED_S
    assert estimate_duration_s(" ".join(["go"] * 100), speed=1.1) < 40.0           # a faster profile shortens the estimate


def test_long_script_is_rejected_by_estimate_without_echoing_it():
    assert len(LONG_CHARS) <= MAX_SCRIPT_CHARS and len(LONG_CHARS.split()) <= MAX_SCRIPT_WORDS
    assert reason(good_spec(script=LONG_CHARS)) == "script_invalid"
    with pytest.raises(SpecError) as e:
        validate_spec(good_spec(script=LONG_CHARS), REQ)
    assert "abcdefgh" not in str(e.value)


def test_estimate_respects_the_profile_speed():
    # same script: too long at 1.0x (warm_professional), acceptable at 1.1x (natural_american)
    assert reason(good_spec(script=LONG_CHARS, voice_profile="warm_professional")) == "script_invalid"
    assert validate_spec(good_spec(script=LONG_CHARS, voice_profile="natural_american"), REQ)["script"] == LONG_CHARS


@pytest.mark.parametrize("name", sorted(profiles.PROFILES))
def test_a_maximum_allowed_script_fits_every_profile(name):
    script = " ".join(["go"] * MAX_SCRIPT_WORDS)
    assert estimate_duration_s(script, profiles.get(name).speed) <= MAX_ESTIMATED_S
    assert validate_spec(good_spec(script=script, voice_profile=name), REQ)["voice_profile"] == name
