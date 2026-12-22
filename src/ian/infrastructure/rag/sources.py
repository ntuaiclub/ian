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

"""Knowledge-base source files and their content fingerprint."""

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ian.utils.logging import log_event


@contextmanager
def _log_read_failure(operation: str) -> Iterator[None]:
    """Log and suppress read errors so the other source can still be indexed."""
    try:
        yield
    except FileNotFoundError:
        log_event(
            "operation_failed",
            "rag",
            level="warning",
            status="failure",
            operation=operation,
            reason="file_not_found",
        )
    except Exception as error:
        log_event(
            "operation_failed",
            "rag",
            level="error",
            status="error",
            operation=operation,
            error=error,
        )


def load_jsonl_data(path: Path) -> list[dict[str, Any]]:
    """Load records up to the first malformed line."""
    records: list[dict[str, Any]] = []
    with _log_read_failure("load_jsonl"), path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                records.append(json.loads(line))

    return records


def load_markdown_data(path: Path) -> str:
    content = ""
    with _log_read_failure("load_markdown"):
        content = path.read_text(encoding="utf-8")

    return content


def compute_source_hash(*paths: Path) -> str:
    """Fingerprint the sources that exist, in the given order."""
    hasher = hashlib.md5()
    for path in paths:
        if path.exists():
            hasher.update(path.read_bytes())

    return hasher.hexdigest()
