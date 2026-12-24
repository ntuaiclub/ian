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

import fcntl
import json
import threading
from dataclasses import asdict
from pathlib import Path
from typing import BinaryIO

from ian.application.chat_history import ChatHistoryEntry
from ian.utils.logging import log_event


class JsonlChatHistoryWriter:
    """Append chat-history entries as UTF-8 JSON Lines records."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def append(self, entry: ChatHistoryEntry) -> bool:
        try:
            record = json.dumps(
                asdict(entry),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            self._append_line(record.encode("utf-8"))
            return True
        except Exception as error:
            log_event(
                "chat_history_write_failed",
                "chat_history_writer",
                level="error",
                platform=entry.platform,
                status="error",
                error=error,
            )
            return False

    def _append_line(self, line: bytes) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)

            with self.path.open("a+b") as history_file:
                fcntl.flock(history_file.fileno(), fcntl.LOCK_EX)
                separator = b"\n" if _has_partial_line(history_file) else b""
                history_file.write(separator + line + b"\n")
                history_file.flush()


def _has_partial_line(history_file: BinaryIO) -> bool:
    """Return whether an interrupted write left the last line unterminated."""
    if history_file.seek(0, 2) == 0:
        return False

    history_file.seek(-1, 2)
    return history_file.read(1) not in {b"\n", b"\r"}
