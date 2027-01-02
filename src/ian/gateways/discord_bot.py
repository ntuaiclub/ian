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

import discord
from discord.ext import commands

from ian.application.gateway_request import GatewayRequest
from ian.bootstrap import get_application
from ian.config import ALLOWED_DISCORD_CHANNELS, DISCORD_BOT_TOKEN
from ian.domain.members import Platform, User
from ian.domain.messages import split_message_chunks
from ian.utils.logging import elapsed_ms, log_event
from ian.utils.redaction import hash_identifier

application = get_application()

agent_service = application.agent
chat_history_service = application.chat_history
member_service = application.members
metrics_service = application.metrics


def _require_user(interaction: discord.Interaction) -> discord.User | discord.Member:
    if interaction.user is None:
        raise ValueError("Discord interaction has no user")
    return interaction.user


def _interaction_correlation_id(interaction: discord.Interaction) -> str:
    interaction_id = getattr(interaction, "id", None)
    return hash_identifier(interaction_id or _require_user(interaction).id)


async def _find_member(
    user_id: str, correlation_id: str, observation: GatewayRequest,
) -> User | None:
    """Look up the member, treating the user as a visitor when that fails."""
    try:
        return await member_service.find_user_by_platform("Discord", user_id)
    except Exception as error:
        observation.degraded("identity")
        log_event(
            "member_lookup_failed",
            "discord_bot",
            level="warning",
            platform="Discord",
            status="degraded",
            correlation_id=correlation_id,
            user_id=user_id,
            error=error,
        )
        return None


def _channel_allowed(interaction) -> bool:
    if not ALLOWED_DISCORD_CHANNELS or getattr(interaction, "guild_id", None) is None:
        return True
    channel = getattr(interaction, "channel", None)
    ids = {str(interaction.channel_id), str(getattr(channel, "parent_id", None))}
    return bool(ids & set(ALLOWED_DISCORD_CHANNELS))


async def _answer_question(interaction: discord.Interaction, prompt: str, *, source: str):
    if not _channel_allowed(interaction):
        await interaction.response.send_message("Ian is not enabled in this channel.", ephemeral=True)
        return
    user = _require_user(interaction)
    observation = GatewayRequest(metrics_service, "discord")
    started_at = observation.started_at
    correlation_id = _interaction_correlation_id(interaction)

    try:
        observation.stage = "delivery"
        await interaction.response.defer(ephemeral=source == "faq")

        observation.stage = "identity"
        member = await _find_member(str(user.id), correlation_id, observation)
        log_event(
            "request_received",
            "discord_bot",
            platform="Discord",
            status="accepted",
            correlation_id=correlation_id,
            interaction_id=getattr(interaction, "id", None),
            user_id=str(user.id),
            channel_id=str(interaction.channel_id),
            source=source,
            message_length=len(prompt),
        )

        observation.stage = "agent"
        log_event(
            "agent_invoked",
            "discord_bot",
            platform="Discord",
            status="started",
            correlation_id=correlation_id,
            user_id=str(user.id),
        )
        result = await agent_service.handle_message(
            session_id=user.name,
            user_name=user.display_name,
            question=prompt,
            timestamp=time.time(),
            channel_id=str(interaction.channel_id),
            platform="Discord",
            account_id=str(user.id),
            member=member,
            correlation_id=correlation_id,
        )

        observation.stage = "delivery"
        if not result.should_reply:
            if result.reaction_emoji:
                await interaction.followup.send(result.reaction_emoji)

            observation.finish(result.outcome)
            log_event(
                "no_response",
                "discord_bot",
                platform="Discord",
                status="success",
                duration_ms=elapsed_ms(started_at),
                correlation_id=correlation_id,
                user_id=str(user.id),
                reason="agent_decision",
            )
            return

        for chunk in split_message_chunks(result.text, max_chunks=None):
            await interaction.followup.send(chunk)

        observation.finish(result.outcome, failure_stage=result.failure_stage)

        if source == "slash_command":
            chat_history_service.record(
                platform=Platform.DISCORD,
                sender_id=str(user.id),
                user_name=user.display_name,
                user_message=prompt,
                bot_response=result.text,
            )

        log_event(
            "reply_sent",
            "discord_bot",
            platform="Discord",
            status="success",
            duration_ms=elapsed_ms(started_at),
            correlation_id=correlation_id,
            user_id=str(user.id),
        )
    except Exception as error:
        observation.finish("error")
        log_event(
            "request_failed",
            "discord_bot",
            level="error",
            platform="Discord",
            status="error",
            duration_ms=elapsed_ms(started_at),
            correlation_id=correlation_id,
            user_id=str(user.id),
            error=error,
        )

        if interaction.response.is_done():
            await interaction.followup.send("⚠️ Error.")
        else:
            await interaction.response.send_message("⚠️ Error.")
    finally:
        observation.finish("error")


# FAQ 按鈕視圖
class FAQView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def ask_llm(self, interaction: discord.Interaction, prompt: str):
        await _answer_question(interaction, prompt, source="faq")

    @discord.ui.button(
        label="社課時間？", style=discord.ButtonStyle.secondary, custom_id="faq_time"
    )
    async def time_button(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ):
        await self.ask_llm(interaction, "請問 NTUAI 的社課時間是什麼時候？")

    @discord.ui.button(
        label="社費多少？", style=discord.ButtonStyle.secondary, custom_id="faq_fee"
    )
    async def fee_button(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ):
        await self.ask_llm(interaction, "加入 NTUAI 社團需要多少社費？")

    @discord.ui.button(
        label="需要 AI 基礎嗎？",
        style=discord.ButtonStyle.secondary,
        custom_id="faq_ai",
    )
    async def ai_button(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ):
        await self.ask_llm(interaction, "參加 NTUAI 的課程需要有 AI 基礎嗎？")

    @discord.ui.button(
        label="怎麼加入專案組？",
        style=discord.ButtonStyle.secondary,
        custom_id="faq_project",
    )
    async def project_button(
        self, button: discord.ui.Button, interaction: discord.Interaction
    ):
        await self.ask_llm(interaction, "想加入 NTUAI 的專案組需要什麼條件？")


intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents, auto_sync_commands=False)


@bot.event
async def on_ready():
    await bot.sync_commands()
    await agent_service.startup()

    log_event(
        "service_ready",
        "discord_bot",
        platform="Discord",
        status="ready",
        service="discord_bot",
    )


@bot.slash_command(name="ask", description="Ask Avatar.")
@discord.option("prompt", description="歡迎詢問 NTUAI! Ask anything about NTUAI!")
async def ask(ctx: discord.ApplicationContext, prompt: str):
    await _answer_question(ctx.interaction, prompt, source="slash_command")


@bot.slash_command(name="faq", description="常見問題")
async def faq(ctx: discord.ApplicationContext):
    await ctx.interaction.response.send_message(
        "點選下方按鈕查看常見問題：", view=FAQView()
    )


@bot.slash_command(name="clear", description="清除記憶")
async def clear(ctx: discord.ApplicationContext):
    interaction = ctx.interaction
    user = _require_user(interaction)
    correlation_id = _interaction_correlation_id(interaction)

    try:
        await agent_service.clear(user.name)

        await interaction.response.send_message(
            "🫥 已清除記憶，請開始新的對話。\nCleared. Please start a new conversation."
        )
    except Exception as e:
        await interaction.response.send_message("⚠️ Error.")

        log_event(
            "request_failed",
            "discord_bot",
            level="error",
            platform="Discord",
            status="error",
            correlation_id=correlation_id,
            user_id=str(user.id),
            operation="clear_session",
            error=e,
        )


def run_discord_bot() -> None:
    if not DISCORD_BOT_TOKEN:
        log_event(
            "job_failed",
            "discord_bot",
            level="critical",
            platform="Discord",
            status="error",
            job="bot_startup",
            reason="missing_bot_token",
        )
        raise SystemExit(1)

    try:
        bot.run(DISCORD_BOT_TOKEN)
    finally:
        agent_service.close()
