#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Copyright (c) 2026 NTU AI Club
#
# This file is part of Ian, an open-source AI agent framework developed
# and maintained by NTU AI Club.
#
# Ian is licensed under the GNU General Public License, either version 3
# of the License, or (at your option) any later version.
#
# Ian is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Ian. If not, see <https://www.gnu.org/licenses/>.
#

import pytest

from ian.domain.urls import (
    URL_PLACEHOLDER,
    extract_urls,
    parse_no_response,
    validate_urls_in_response,
)


def test_parse_no_response_supports_optional_emoji():
    assert parse_no_response("[NO_RESPONSE]") == (True, None)
    assert parse_no_response("[NO_RESPONSE:🔥]") == (True, "🔥")
    assert parse_no_response("一般回覆") == (False, None)


def test_extract_urls_strips_common_cjk_punctuation():
    text = "請看 https://example.com/a?b=1，或 https://ntuai.org/path。"
    assert extract_urls(text) == {"https://example.com/a?b=1", "https://ntuai.org/path"}


def test_validate_urls_replaces_unapproved_response_urls():
    response = "官方連結 https://linktr.ee/ntuai 與假連結 https://fake.example/path"
    cleaned, rejected = validate_urls_in_response(
        response,
        tool_results=["講義在 https://docs.example/slides"],
        prompt_text="NTUAI Links：https://linktr.ee/ntuai",
    )
    assert "https://linktr.ee/ntuai" in cleaned
    assert "https://fake.example/path" not in cleaned
    assert "(連結讀取錯誤，請重新索取)" in cleaned
    assert rejected


def test_extract_urls_is_case_insensitive():
    assert extract_urls("HTTPS://EXAMPLE.COM/a Http://example.com/b") == {
        "HTTPS://EXAMPLE.COM/a",
        "Http://example.com/b",
    }


@pytest.mark.parametrize("delimiter", ['"', "`"])
@pytest.mark.parametrize("accepted", [False, True])
def test_validate_quoted_urls_preserves_surrounding_delimiters(delimiter, accepted):
    allowed = "https://docs.example/slides"
    tool_result = f'{{"url": "{allowed}"}}'
    url = allowed if accepted else "https://unapproved.example/slides"
    response = f"See {delimiter}{url}{delimiter}"

    assert extract_urls(tool_result) == {allowed}
    assert validate_urls_in_response(response, [tool_result]) == (
        f"See {delimiter}{url if accepted else URL_PLACEHOLDER}{delimiter}",
        not accepted,
    )


@pytest.mark.parametrize(
    ("allowed", "response", "accepted"),
    [
        ("https://example.com", "https://example.com.evil.test", False),
        ("https://example.com", "https://example.com@evil.test/path", False),
        ("https://example.com", "https://user@example.com/path", False),
        ("https://example.com", "http://example.com", False),
        ("https://example.com", "https://example.com:444", False),
        ("https://example.com", "https://EXAMPLE.COM:443/path", True),
        ("http://example.com", "HTTP://EXAMPLE.COM:80/path", True),
        ("https://example.com/foo", "https://example.com/foobar", False),
        ("https://example.com/foobar", "https://example.com/foo", False),
        ("https://example.com/foo", "https://example.com/foo/bar", True),
        ("https://example.com/foo/bar", "https://example.com/foo", True),
        ("https://example.com/foo/", "https://example.com/foo", True),
        ("https://example.com/foo", "https://example.com/foo/", True),
        ("https://example.com/", "https://example.com", True),
        ("https://example.com/a?next=/", "https://example.com/a?next=", False),
        ("https://example.com/a?x=1", "https://example.com/a?x=10", False),
        ("https://example.com/a#part", "https://example.com/a#partial", False),
        ("https://example.com/a/?x=/", "https://example.com/a?x=/", True),
        ("https://example.com", "https://example.com:invalid", False),
        ("https://example.com", "https://[invalid", False),
        ("https://example.com", "HTTPS://evil.test", False),
        ("https://example.com:invalid", "https://example.com", False),
    ],
)
def test_validate_urls_matches_authority_and_path_boundaries(allowed, response, accepted):
    assert validate_urls_in_response(response, [allowed]) == (
        response if accepted else URL_PLACEHOLDER,
        not accepted,
    )


@pytest.mark.parametrize("standalone_first", [False, True])
def test_validate_urls_replaces_only_the_rejected_occurrence(standalone_first):
    nested = "https://unapproved.example/path"
    proxy = f"https://proxy.example/?url={nested}"
    urls = [nested, proxy] if standalone_first else [proxy, nested]

    cleaned, rejected = validate_urls_in_response(" ".join(urls), [proxy])

    expected = [URL_PLACEHOLDER if url == nested else proxy for url in urls]
    assert cleaned == " ".join(expected)
    assert rejected
