"""End-to-end through a real pytest subprocess (in-process runs would double-patch httpx)."""

PRELUDE = '''
import httpx, pytest, pagewatch

PAGES = {None: ("c2", [1, 2]), "c2": ("c3", [3, 4]), "c3": (None, [5])}

def api(request):
    nxt, items = PAGES[request.url.params.get("cursor")]
    return httpx.Response(200, json={"items": items, "next_cursor": nxt})

def client():
    return httpx.Client(transport=httpx.MockTransport(api), base_url="https://api.test")

def fetch_all(c):
    out, cur = [], None
    while True:
        d = c.get("/items", params={"cursor": cur} if cur else None).json()
        out += d["items"]
        cur = d["next_cursor"]
        if not cur:
            return out
'''

SUITE = PRELUDE + '''
@pytest.fixture
def warmed():
    with client() as c:
        c.get("/items")  # setup-time traffic must not be attributed to the test

def test_stops_early():
    with client() as c:
        assert c.get("/items").json()["items"] == [1, 2]

def test_full_walk():
    with client() as c:
        assert fetch_all(c) == [1, 2, 3, 4, 5]

def test_allow_partial():
    with client() as c, pagewatch.allow_partial():
        c.get("/items")

@pytest.mark.pagewatch_allow_partial
def test_marker():
    with client() as c:
        c.get("/items")

def test_fixture_traffic_not_flagged(warmed):
    pass
'''


def test_flag_flags_only_the_early_exit_as_failed_not_error(pytester):
    pytester.makepyfile(test_suite=SUITE)
    r = pytester.runpytest_subprocess("--pagewatch", "-rf")
    r.assert_outcomes(passed=4, failed=1, errors=0)
    r.stdout.fnmatch_lines(["FAILED test_suite.py::test_stops_early*"])
    out = r.stdout.str()
    assert "pagination cursor(s) issued but never followed" in out
    assert "'c2'" in out and "allow_partial" in out


def test_without_flag_nothing_changes(pytester):
    pytester.makepyfile(test_suite=SUITE)
    pytester.runpytest_subprocess().assert_outcomes(passed=5)


def test_ini_option_enables_it(pytester):
    pytester.makeini("[pytest]\npagewatch = true\n")
    pytester.makepyfile(test_suite=SUITE)
    pytester.runpytest_subprocess().assert_outcomes(passed=4, failed=1)


def test_failing_test_keeps_its_own_error_and_is_not_masked(pytester):
    pytester.makepyfile(test_real=PRELUDE + '''
def test_real_bug():
    with client() as c:
        c.get("/items")  # leaves a cursor open too
    assert 1 == 2, "the real failure"
''')
    r = pytester.runpytest_subprocess("--pagewatch")
    r.assert_outcomes(failed=1)
    out = r.stdout.str()
    assert "the real failure" in out and "pagewatch:" not in out


def test_unconfigure_disabled_leaves_active_install():
    from pagewatch import hooks, pytest_plugin

    class Config:
        def getoption(self, name):
            return False

        def getini(self, name):
            return False

    hooks.install()
    try:
        pytest_plugin.pytest_unconfigure(Config())
        assert hooks.is_installed()
    finally:
        hooks.uninstall()


def test_plugin_is_registered_and_marker_known(pytester):
    r = pytester.runpytest_subprocess("--markers")
    assert "pagewatch_allow_partial" in r.stdout.str()
    assert "--pagewatch" in pytester.runpytest_subprocess("--help").stdout.str()
