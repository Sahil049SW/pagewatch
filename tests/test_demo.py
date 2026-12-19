from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent / "demo" / "test_sync.py"


def test_demo_buggy_syncs_fail_only_with_the_flag(pytester):
    r = pytester.runpytest_subprocess(str(DEMO), "--pagewatch", "-rf", "-W", "ignore")
    r.assert_outcomes(passed=2, failed=2)
    r.stdout.fnmatch_lines(["FAILED *test_sync_v1_buggy*", "FAILED *test_sync_v2_buggy*"])
    assert "rel=next" in r.stdout.str() and "next_cursor" in r.stdout.str()

    pytester.runpytest_subprocess(str(DEMO), "-W", "ignore").assert_outcomes(passed=4)
