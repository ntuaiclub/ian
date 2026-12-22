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

import time

from ian.application.metrics import ApplicationMetrics


class GatewayRequest:
    """Track one text request across background work and platform delivery."""

    def __init__(self, metrics: ApplicationMetrics, platform: str):
        self.metrics = metrics
        self.platform = platform
        self.started_at = time.monotonic()
        self.stage = "ingress"
        self.finished = False

        metrics.start_gateway_request(platform)

    def degraded(self, stage: str) -> None:
        self.metrics.record_gateway_issue(self.platform, stage, "degraded")

    def finish(self, outcome: str, *, failure_stage: str | None = None) -> None:
        if self.finished:
            return

        self.finished = True
        self.metrics.record_gateway_message(self.platform, outcome)
        self.metrics.finish_gateway_request(
            self.platform, outcome, time.monotonic() - self.started_at,
        )

        if outcome == "error":
            self.metrics.record_gateway_issue(
                self.platform, failure_stage or self.stage, "error",
            )
