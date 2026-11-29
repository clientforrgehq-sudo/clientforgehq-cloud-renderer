import pytest

from tts import profiles


def test_fixed_mapping_and_default():
    assert set(profiles.PROFILES) == {"warm_professional", "conversational", "confident_marketing", "natural_american"}
    assert profiles.DEFAULT_PROFILE == "warm_professional"
    assert profiles.get("warm_professional").voice == "af_heart"
    assert profiles.LANG == "en-us"


def test_profiles_are_immutable_and_bounded():
    for p in profiles.PROFILES.values():
        assert 0.9 <= p.speed <= 1.1 and p.voice[:3] in ("af_", "am_")
        with pytest.raises(Exception):
            p.speed = 2.0  # frozen dataclass: no runtime model-parameter overrides


def test_unknown_profile_raises():
    with pytest.raises(KeyError):
        profiles.get("af_heart")
