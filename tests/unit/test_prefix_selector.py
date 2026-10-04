"""`PrefixSelector`: dotted Python prefixes query their root and keep only their API subtree."""

from utils.code_retrieval import PrefixSelector


def _row(path: str) -> dict[str, str]:
    return {"apiPath": path}


def test_dotted_python_prefix_queries_the_root_and_keeps_only_its_subtree() -> None:
    selector = PrefixSelector(["OpenSSL.crypto", "requests"], "pypi")
    assert selector.query_roots == ["OpenSSL", "requests"]

    crypto = 'moduleImport("OpenSSL").getMember("crypto").getMember("X509")'
    returned = 'moduleImport("OpenSSL").getMember("crypto").getMember("load_certificate").getReturn().getMember("get_subject")'
    assert selector.match(_row(crypto), "OpenSSL") == "OpenSSL.crypto"
    assert selector.match(_row(returned), "OpenSSL") == "OpenSSL.crypto"
    assert selector.match(_row('moduleImport("OpenSSL").getMember("SSL").getMember("Context")'), "OpenSSL") is None
    assert selector.match(_row('moduleImport("OpenSSL")'), "OpenSSL") is None
    assert selector.match(_row('moduleImport("requests").getMember("get")'), "requests") == "requests"


def test_maven_prefixes_are_passed_through_unchanged() -> None:
    selector = PrefixSelector(["javax.servlet"], "maven")
    assert selector.query_roots == ["javax.servlet"]
    assert selector.match({"memberName": "HttpServlet"}, "javax.servlet") == "javax.servlet"
