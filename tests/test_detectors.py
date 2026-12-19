import pytest

from pagewatch.detectors import detect, parse_link_header

U = "https://api.test/items?limit=2"


def kinds(cursors):
    return [(c.kind, c.target) for c in cursors]


# --- Link header ------------------------------------------------------------------------
def test_link_picks_next_in_any_order():
    h = '<https://api.test/items?c=1>; rel="prev", <https://api.test/items?c=3>; rel="next", <https://api.test/items?c=9>; rel="last"'
    assert kinds(detect(U, 200, {"Link": h}, None)) == [("link", "https://api.test/items?c=3")]


def test_link_rel_with_multiple_values_unquoted_and_mixed_case():
    assert parse_link_header('<a>; rel="next last"') == [("a", {"next", "last"})]
    assert parse_link_header("<a>; rel=next") == [("a", {"next"})]
    assert parse_link_header('<a>; REL="Next"') == [("a", {"next"})]


def test_link_relative_url_resolved_and_comma_in_url_and_title():
    h = '<?c=1,2>; title="a, b"; rel="next"'
    cs = detect("https://api.test/items?limit=2", 200, {"link": h}, None)
    assert kinds(cs) == [("link", "https://api.test/items?c=1,2")]


def test_link_without_next_or_garbage():
    assert detect(U, 200, {"Link": '<x>; rel="prev"'}, None) == []
    assert detect(U, 200, {"Link": "nonsense"}, None) == []
    assert detect(U, 200, {"Link": "<>; rel=next"}, None) == []


# --- JSON keys ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [
    ("abc", ["abc"]), (7, ["7"]),
    (None, []), ("", []), (False, []), (True, []), (0, []), ([], []), ({}, []),
])
def test_next_cursor_values(value, expected):
    assert [c.token for c in detect(U, 200, {}, {"next_cursor": value})] == expected


def test_missing_key_is_end_of_pagination():
    assert detect(U, 200, {}, {"items": []}) == []


@pytest.mark.parametrize("value,expected", [("tok", ["tok"]), ("", []), (None, []), (5, [])])
def test_next_page_token(value, expected):
    assert [c.token for c in detect(U, 200, {}, {"nextPageToken": value})] == expected


@pytest.mark.parametrize("value,target", [
    ("https://other.test/x?p=2", "https://other.test/x?p=2"),
    ("/items?p=2", "https://api.test/items?p=2"),
    ("?p=2", "https://api.test/items?p=2"),
])
def test_next_url_forms(value, target):
    assert kinds(detect(U, 200, {}, {"next": value})) == [("next", target)]


@pytest.mark.parametrize("value", ["abc", "", None, {"a": 1}, 3, ["x"]])
def test_next_non_url_ignored(value):
    assert detect(U, 200, {}, {"next": value}) == []


def test_token_cursor_scope_comes_from_request():
    (c,) = detect("HTTPS://API.test:443/items?x=1", 200, {}, {"next_cursor": "a"})
    assert c.scope == ("https", "api.test", "/items") and c.source_url.startswith("HTTPS://")


# --- gating ------------------------------------------------------------------------------
@pytest.mark.parametrize("status", [301, 404, 500])
def test_non_2xx_gives_nothing(status):
    assert detect(U, status, {"Link": '<x>; rel="next"'}, {"next_cursor": "a"}) == []


@pytest.mark.parametrize("body", [[{"next_cursor": "a"}], "str", 5, None])
def test_non_dict_body_gives_nothing(body):
    assert detect(U, 200, {}, body) == []


def test_multiple_signals_all_reported():
    cs = detect(U, 200, {"Link": '<https://api.test/items?c=2>; rel="next"'},
                {"next_cursor": "c2", "nextPageToken": "t2", "next": "?c=2"})
    assert [c.kind for c in cs] == ["link", "next_cursor", "nextPageToken", "next"]
