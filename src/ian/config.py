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

import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value else default


MCP_HOST = _env("MCP_HOST", "0.0.0.0")
MCP_PORT = _env_int("MCP_PORT", 5191)
MCP_SERVER_URL = _env("MCP_SERVER_URL", "http://localhost:5191/mcp")
MCP_AUTH_SECRET = _env("MCP_AUTH_SECRET")

CACHE_DIR = PROJECT_ROOT / "cache"
DATA_DIR = PROJECT_ROOT / "data"
CHAT_HISTORY_FILE = PROJECT_ROOT / "uploads" / "chat_history.jsonl"

DISCORD_BOT_TOKEN = _env("DISCORD_BOT_TOKEN")
DISCORD_LOG_CHANNEL_ID = _env("DISCORD_LOG_CHANNEL_ID")
DISCORD_LOG_CHANNEL_ID_INT = _env_int("DISCORD_LOG_CHANNEL_ID", 0)
STAFF_NOTIFICATION_CHANNEL_ID = _env("STAFF_NOTIFICATION_CHANNEL_ID")

GOOGLE_API_KEY = _env("GOOGLE_API_KEY")

PAGE_ACCESS_TOKEN = _env("PAGE_ACCESS_TOKEN")
FB_VERIFY_TOKEN = _env("FB_VERIFY_TOKEN")

LINE_CHANNEL_ACCESS_TOKEN = _env("LINE_CHANNEL_ACCESS_TOKEN")
LINE_CHANNEL_SECRET = _env("LINE_CHANNEL_SECRET")

NTUAI_MCP_URL = _env("NTUAI_MCP_URL", "https://ntuai.dev/api/mcp")
NTUAI_MCP_API_KEY = _env("NTUAI_MCP_API_KEY")
NTUAI_MCP_TIMEOUT_SECONDS = _env_int("NTUAI_MCP_TIMEOUT_SECONDS", 20)

OTEL_SERVICE_NAME = _env("OTEL_SERVICE_NAME", "ian")
OTEL_METRICS_EXPORTER = _env("OTEL_METRICS_EXPORTER", "none")
OTEL_EXPORTER_OTLP_ENDPOINT = _env(
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "http://localhost:4317",
)
OTEL_METRIC_EXPORT_INTERVAL = _env_int("OTEL_METRIC_EXPORT_INTERVAL", 60000)

ALLOWED_DISCORD_CHANNELS = [
    c.strip() for c in _env("DISCORD_ALLOWED_CHANNELS").split(",") if c.strip()
]
LINE_ALLOWED_GROUPS = [
    g.strip() for g in _env("LINE_ALLOWED_GROUPS").split(",") if g.strip()
]
ALLOWED_CHANNELS = ALLOWED_DISCORD_CHANNELS + LINE_ALLOWED_GROUPS
