import pytest
from pst_viewer.search import split_tokens, build_where

def test_split_tokens_quotes():
    assert split_tokens('error "base de données" timeout') == ["error", "base de données", "timeout"]

def test_build_where_basic_fields():
    where, params = build_where(
        pst_id="abc",
        sender="orange.com",
        subject="facture",
        mode="all",
    )
    assert "pst_id = ?" in where
    assert "sender LIKE ?" in where
    assert "subject LIKE ?" in where
    assert params[0] == "abc"
    assert "%orange.com%" in params
    assert "%facture%" in params

def test_build_where_tokens_all_vs_any():
    w_all, p_all = build_where("abc", q="one two", mode="all")
    w_any, p_any = build_where("abc", q="one two", mode="any")
    assert " AND " in w_all  # token joiner (inside)
    assert " OR " in w_any
    assert len(p_all) == len(p_any)

def test_build_where_include_body_adds_param_count():
    w0, p0 = build_where("abc", q="x", include_body=False)
    w1, p1 = build_where("abc", q="x", include_body=True)
    assert "body LIKE ?" not in w0
    assert "body LIKE ?" in w1
    assert len(p1) > len(p0)
