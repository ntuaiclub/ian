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

"""Background execution of webhook requests after acknowledging the platform."""

import asyncio
from collections.abc import Coroutine
import threading
from typing import Any

from ian.application.gateway_request import GatewayRequest


def run_in_background(
    coroutine: Coroutine[Any, Any, None], observation: GatewayRequest,
) -> None:
    """Run the coroutine in its own thread, recording a failure to start."""
    try:
        threading.Thread(target=asyncio.run, args=(coroutine,)).start()
    except BaseException:
        coroutine.close()
        observation.finish("error")
        raise
