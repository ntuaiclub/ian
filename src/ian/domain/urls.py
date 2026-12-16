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

import re
from urllib.parse import urlsplit


URL_PLACEHOLDER = "(連結讀取錯誤，請重新索取)"
URL_PATTERN = re.compile(r"https?://[^\s\)）\]」'\"`>,，、。]+", re.IGNORECASE)


def extract_urls(text: str) -> set[str]:
    return set(URL_PATTERN.findall(text or ""))


def parse_no_response(text: str) -> tuple[bool, str | None]:
    if "NO_RESPONSE" not in text:
        return False, None

    match = re.search(r"\[NO_RESPONSE(?::(.+?))?\]", text)
    if match:
        return True, match.group(1) or None
    return True, None


def _url_parts(url: str) -> tuple[str, str, int, str, str, str] | None:
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return None

        port = parsed.port
        return (
            parsed.scheme,
            parsed.hostname,
            port if port is not None else (443 if parsed.scheme == "https" else 80),
            parsed.path.rstrip("/"),
            parsed.query,
            parsed.fragment,
        )
    except ValueError:
        return None


def validate_urls_in_response(
    response: str,
    tool_results: list[str],
    prompt_text: str = "",
) -> tuple[str, bool]:
    """Return sanitized text and whether any URL occurrence was rejected."""
    allowed_urls = extract_urls(prompt_text)
    for result in tool_results:
        allowed_urls.update(extract_urls(result))

    allowed_parts = {
        parts for url in allowed_urls if (parts := _url_parts(url)) is not None
    }
    rejected = False

    def replace_url(match: re.Match[str]) -> str:
        nonlocal rejected
        url = match.group()
        parts = _url_parts(url)
        if parts is not None and any(
            parts[:3] == allowed[:3]
            and parts[4:] == allowed[4:]
            and (
                parts[3] == allowed[3]
                or parts[3].startswith(allowed[3] + "/")
                or allowed[3].startswith(parts[3] + "/")
            )
            for allowed in allowed_parts
        ):
            return url

        rejected = True
        return URL_PLACEHOLDER

    return URL_PATTERN.sub(replace_url, response), rejected
