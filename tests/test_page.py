"""The built demo page: one file that can run only its own scripts."""
import re

import pytest

from lantern import site


@pytest.fixture(scope="module")
def html(tmp_path_factory):
    out = tmp_path_factory.mktemp("site") / "index.html"
    site.build(str(out))
    return out.read_text()


def test_policy_lists_exactly_the_scripts_in_the_page(html):
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', html).group(1)
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(scripts) == 5
    assert re.search(r"script-src ([^;]*);", policy).group(1).split() == [site.csp_hash(s) for s in scripts]
    assert re.search(r"style-src ([^;]*);", policy).group(1) == site.csp_hash(re.search(r"<style>(.*?)</style>", html, re.S).group(1))
    assert "unsafe" not in policy and "default-src 'none'" in policy


def test_no_inline_handlers_or_styles(html):
    app = (site.WEB / "app.js").read_text()
    assert not re.search(r"""\son(click|error|load|submit|change)=|\sstyle=""", app)


def test_data_cannot_close_its_script(html):
    data = re.search(r"window\.LANTERN = (.*?);</script>", html, re.S).group(1)
    assert "<" not in data


def test_sample_drafts_are_not_presented_as_model_output(html):
    assert "Claude" not in html and "claude-" not in html
