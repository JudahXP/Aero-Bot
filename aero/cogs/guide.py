"""Category-based guide generated from registered slash commands."""
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds
from utils.ui import respond

SECTIONS = {
    "Community": "roles rank leaderboard faq ask gemini help",
    "Staff tools": "faqadd faqremove embed giveaway giveawayreroll ticketpanel",
    "Moderation": "ban kick timeout untimeout lockdown slowmode purge warn unwarn warnings modnote modhistory scan",
    "Tickets": "tickets",
    "Daily polls": "poll",
    "Outlast applications": "apply applypanel applications interviews reviews status review queue history reopen",
    "Outlast competition": "outlast",
}


def sections(tree):
    groups = defaultdict(list)
    for command in tree.walk_commands():
        if isinstance(command, app_commands.Group):
            continue
        names = command.qualified_name.split()
        for section, keys in SECTIONS.items():
            if names[0] in keys.split() or (names[0] == "outlast" and names[-1] in keys.split()):
                groups[section].append(command)
                break
        else:
            groups["Community"].append(command)
    return groups


class Guide(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(description="Browse Aero commands by category or see what a command does")
    @app_commands.choices(category=[app_commands.Choice(name=k, value=k) for k in SECTIONS])
    async def help(self, interaction: discord.Interaction, category: str | None = None):
        groups = sections(self.bot.tree)
        card = embeds.blue(category or "Aero  ·  Command guide",
                           "Staff commands require permission." if category else
                           "Pick a category in `/help` for descriptions. Staff commands require permission.")
        for key in SECTIONS:
            if category and category != key:
                continue
            entries = sorted(groups[key], key=lambda cmd: cmd.qualified_name)
            if category:
                for cmd in entries:
                    card.add_field(name="/" + cmd.qualified_name, value=cmd.description, inline=False)
            else:
                card.add_field(name=key, value="  ".join(f"`/{c.qualified_name}`" for c in entries), inline=False)
        await respond(interaction, embed=card)


async def setup(bot):
    await bot.add_cog(Guide(bot))
