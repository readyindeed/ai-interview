"""What LiteLLM's local model map reports for the two default models (keyless).

D14 wants three states per capability: ``verified`` (the map says true),
``unsupported`` (the map says false) and ``unverified`` (the map says nothing).
LiteLLM's own ``supports_*`` helpers return a plain bool and turn "says
nothing" into ``False``; these tests pin that difference.
"""

from spike.capabilities import CAPABILITIES, capability_report, classify
from spike.targets import TARGETS


def test_classify_keeps_unknown_apart_from_false() -> None:
    assert classify(True) == "verified"
    assert classify(False) == "unsupported"
    assert classify(None) == "unverified"


def test_openai_default_model_reports_every_capability() -> None:
    report = capability_report(TARGETS["openai"])
    assert report["supports_function_calling"].status == "verified"
    assert report["supports_response_schema"].status == "verified"
    assert report["supports_parallel_function_calling"].status == "verified"
    assert report["supports_parallel_function_calling"].helper is True


def test_baseten_default_model_has_no_parallel_flag_but_the_helper_says_false() -> None:
    report = capability_report(TARGETS["baseten"])
    assert report["supports_function_calling"].status == "verified"
    assert report["supports_response_schema"].status == "verified"
    parallel = report["supports_parallel_function_calling"]
    assert parallel.map_value is None
    assert parallel.status == "unverified"
    # D4 as written ("send the flag only where the helper reports support")
    # would never send it to Baseten: the helper conflates unknown with false.
    assert parallel.helper is False


def test_the_report_covers_the_three_d14_capabilities() -> None:
    assert set(CAPABILITIES) == {
        "supports_function_calling",
        "supports_response_schema",
        "supports_parallel_function_calling",
    }
