from tiffinai.text import estimate_tokens, fts_query, glob_match, identifiers, terms


def test_glob_double_star():
    assert glob_match("app/migrations/001.sql", "**/migrations/**")
    assert glob_match("migrations/001.sql", "**/migrations/**")
    assert glob_match("src/a/b/c.py", "src/**/*.py")
    assert glob_match("src/c.py", "src/**/*.py")
    assert not glob_match("lib/c.py", "src/**/*.py")


def test_glob_single_star_and_braces():
    assert glob_match("app/x.ts", "app/*.{ts,tsx}")
    assert glob_match("app/x.tsx", "app/*.{ts,tsx}")
    assert not glob_match("app/sub/x.ts", "app/*.{ts,tsx}")


def test_glob_keeps_dot_folders():
    assert glob_match(".github/workflows/ci.yml", ".github/**")
    assert glob_match("./.context/core.md", ".context/*.md")


def test_terms_split_and_stopwords():
    assert terms("Fix the loginRedirect in user_session") == [
        "loginredirect", "login", "redirect", "user_session", "user", "session"
    ]


def test_fts_query_is_safe():
    assert fts_query('drop "table"; OR -- x') == '"drop" OR "table"'
    assert fts_query("the a of") == ""


def test_identifiers():
    assert identifiers("fix createSession in session_store") == ["createSession", "session_store"]


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd" * 10) == 10
