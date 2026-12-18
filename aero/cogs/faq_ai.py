"""FAQ browsing, grounded /ask with human review, and /gemini."""
from __future__ import annotations

import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

from config import BASE_DIR
from cogs.scans import scan_intent
from utils import embeds
from utils.checks import admin_only, require_mod
from utils.gemini import GeminiError
from utils.helpers import get_channel, get_member, normalize_question, safe_dm, truncate
from utils.ui import SafeModal, SafeView, UserError, guarded, respond


def faq_embed(row) -> discord.Embed:
    return embeds.blue(row["question"], row["answer"])


def review_embed(question, user_id, *, moderator=None, answer=None):
    if answer is not None:
        card = embeds.green("✓  FAQ answered", f"**{question}**\n\n{answer}")
        card.add_field(name="Answered by", value=moderator.mention)
    elif moderator:
        card = embeds.build("Review dismissed", question, colour=discord.Colour.greyple())
        card.add_field(name="Dismissed by", value=moderator.mention)
    else:
        card = embeds.gold("FAQ  ·  Awaiting an answer", question)
    card.add_field(name="Asked by", value=f"<@{user_id}>")
    return card


class FAQSelect(discord.ui.Select):
    def __init__(self, rows) -> None:
        options = [discord.SelectOption(label=truncate(r["question"], 100), value=str(r["id"])) for r in rows]
        super().__init__(custom_id="faq:select", placeholder="Pick a question",
                         options=options or [discord.SelectOption(label="No entries", value="0")])

    async def callback(self, interaction: discord.Interaction) -> None:
        row = await interaction.client.db.get_faq(int(self.values[0]))
        if row is None:
            raise UserError("That entry was removed. Run /faq again.")
        await respond(interaction, embed=faq_embed(row))


class FAQView(SafeView):
    def __init__(self, rows=()) -> None:
        super().__init__()
        self.add_item(FAQSelect(rows))


class AnswerModal(SafeModal, title="Answer and save to FAQ"):
    def __init__(self, review, message: discord.Message) -> None:
        super().__init__()
        self.review, self.message = review, message
        self.question = discord.ui.TextInput(label="Question", default=truncate(review["question"], 200),
                                             max_length=200)
        self.answer = discord.ui.TextInput(label="Answer", style=discord.TextStyle.paragraph, max_length=2000)
        self.add_item(self.question)
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        require_mod(interaction)
        question, answer = self.question.value.strip(), self.answer.value.strip()
        normalized = normalize_question(question)
        if not normalized or not answer:
            raise UserError("Enter both a question and an answer.")
        await interaction.response.defer(ephemeral=True)
        saved = await interaction.client.db.upsert_faq(
            question, normalized, answer, interaction.user.id, review_id=self.review["id"])
        if not saved:
            raise UserError("Someone already handled this one.")
        receipt = "Saved to the FAQ."
        card = review_embed(question, self.review["user_id"], moderator=interaction.user, answer=answer)
        try:
            await self.message.edit(embed=card, view=None)
        except discord.HTTPException:
            receipt += " I couldn't update the review card."
        user = await get_member(interaction.guild, self.review["user_id"])
        sent = user and await safe_dm(user, embed=embeds.green(question, answer))
        await respond(interaction, receipt + (" Answer sent by DM." if sent else " I couldn't DM the asker."))


class ReviewButton(discord.ui.DynamicItem[discord.ui.Button],
                   template=r"qna:(?P<action>answer|dismiss):(?P<id>\d+)"):
    def __init__(self, action: str, review_id: int) -> None:
        super().__init__(discord.ui.Button(
            label="Answer & Save to FAQ" if action == "answer" else "Dismiss",
            style=discord.ButtonStyle.success if action == "answer" else discord.ButtonStyle.secondary,
            custom_id=f"qna:{action}:{review_id}"))
        self.action, self.review_id = action, review_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["id"]))

    @guarded
    async def callback(self, interaction: discord.Interaction) -> None:
        require_mod(interaction)
        db = interaction.client.db
        review = await db.one("SELECT * FROM qna_reviews WHERE id=? AND status='pending'", self.review_id)
        if review is None:
            raise UserError("Someone already handled this one.")
        if self.action == "answer":
            await interaction.response.send_modal(AnswerModal(review, interaction.message))
            return
        _, changed = await db.execute(
            "UPDATE qna_reviews SET status='dismissed' WHERE id=? AND status='pending'", self.review_id)
        if not changed:
            raise UserError("Someone already handled this one.")
        embed = review_embed(review["question"], review["user_id"], moderator=interaction.user)
        await interaction.response.edit_message(embed=embed, view=None)


class FAQAndAI(commands.Cog):
    PERSISTENT_VIEWS = (FAQView,)
    DYNAMIC_ITEMS = (ReviewButton,)

    def __init__(self, bot) -> None:
        self.bot = bot
        self._asked: dict[int, float] = {}
        self.sessions = {}

    def _throttle(self, user_id: int) -> None:
        """Only applied when a question actually reaches Gemini."""
        wait = self._asked.get(user_id, float("-inf")) + self.bot.config.ai_cooldown - time.monotonic()
        if wait > 0:
            raise UserError(f"Slow down. Try again in {wait:.0f}s.")
        self._asked[user_id] = time.monotonic()

    async def _context(self) -> str:
        def read(name):
            path = BASE_DIR / "data" / name
            return path.read_text(encoding="utf-8") if path.exists() else ""
        rules, outlast = await asyncio.gather(asyncio.to_thread(read, "server_rules.md"),
                                              asyncio.to_thread(read, "outlast_context.md"))
        faq = "\n".join(f"Q: {r['question']}\nA: {r['answer']}" for r in await self.bot.db.search_faq(limit=100))
        return f"SERVER RULES:\n{rules}\n\nOUTLAST:\n{outlast}\n\nFAQ:\n{faq}"

    @app_commands.command(description="Browse frequently asked questions")
    async def faq(self, interaction: discord.Interaction, question: str | None = None):
        db = self.bot.db
        if question:
            row = (await db.get_faq(int(question)) if question.isdigit() and len(question) < 12
                   else await db.find_faq(normalize_question(question)))
            if row is None:
                raise UserError("No FAQ entry matches that. Try /ask.")
            await interaction.response.send_message(embed=faq_embed(row), ephemeral=True)
            return
        rows = await db.search_faq()
        if not rows:
            raise UserError("The FAQ is empty.")
        await respond(interaction, embed=embeds.blue("FAQ", "Choose a question below."), view=FAQView(rows))

    async def _faq_choices(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=truncate(r["question"], 100), value=str(r["id"]))
                for r in await self.bot.db.search_faq(current)]

    faq.autocomplete("question")(_faq_choices)

    @app_commands.command(name="faqadd", description="Add or update a FAQ entry (admin)")
    @admin_only()
    async def faq_add(self, interaction: discord.Interaction, question: app_commands.Range[str, 3, 200],
                      answer: app_commands.Range[str, 1, 2000]):
        normalized = normalize_question(question)
        if not normalized or not answer.strip():
            raise UserError("Enter both a question and an answer.")
        await self.bot.db.upsert_faq(question.strip(), normalized, answer.strip(), interaction.user.id)
        await respond(interaction, "Saved.")

    @app_commands.command(name="faqremove", description="Remove a FAQ entry (admin)")
    @admin_only()
    async def faq_remove(self, interaction: discord.Interaction, question: str):
        if not (question.isdigit() and len(question) < 12):
            raise UserError("Pick an entry from the autocomplete list.")
        _, changed = await self.bot.db.execute("DELETE FROM faq WHERE id=?", int(question))
        if not changed:
            raise UserError("That entry doesn't exist.")
        await respond(interaction, "Removed.")

    faq_remove.autocomplete("question")(_faq_choices)

    @app_commands.command(description="Ask about the server or Outlast")
    async def ask(self, interaction: discord.Interaction, question: app_commands.Range[str, 3, 500]):
        db, cfg = self.bot.db, self.bot.config
        normalized = normalize_question(question)
        if not normalized:
            raise UserError("Write the question using words.")
        if match := await db.find_faq(normalized):
            await interaction.response.send_message(embed=faq_embed(match))
            return
        self._throttle(interaction.user.id)
        await interaction.response.defer(thinking=True)
        try:
            result = await self.bot.gemini.answer(question, context=await self._context())
        except GeminiError:
            result = None
        if result and result.confident and result.answer.strip():
            embed = embeds.blue(truncate(question, 256), truncate(result.answer, 3900))
            embed.add_field(name="\u200b", value="-# AI answer. Staff have the final say.", inline=False)
            await interaction.followup.send(embed=embed)
            return

        channel = await get_channel(self.bot, cfg.qna_review_channel_id)
        if channel is None:
            await interaction.followup.send("I'm not sure about that one. Please ask a moderator.")
            return
        pending = await db.one("SELECT 1 FROM qna_reviews WHERE normalized=? AND user_id=? AND status='pending'",
                               normalized, interaction.user.id)
        if not pending:
            review_id, _ = await db.execute(
                "INSERT INTO qna_reviews (user_id,question,normalized,created_at) VALUES (?,?,?,?)",
                interaction.user.id, question, normalized, time.time())
            view = SafeView()
            view.add_item(ReviewButton("answer", review_id))
            view.add_item(ReviewButton("dismiss", review_id))
            try:
                await channel.send(embed=review_embed(question, interaction.user.id), view=view)
            except discord.HTTPException:
                await db.execute("DELETE FROM qna_reviews WHERE id=? AND status='pending'", review_id)
                await interaction.followup.send("I couldn't reach the review channel. Please ask a moderator.")
                return
        await interaction.followup.send("I'm not sure, so I've sent that to the team. You'll get a DM if they answer.")

    @app_commands.command(description="Ask Gemini anything (bot-commands channel only)")
    async def gemini(self, interaction: discord.Interaction, prompt: app_commands.Range[str, 1, 1500]):
        channel_id = self.bot.config.bot_commands_channel_id
        if not channel_id:
            raise UserError("BOT_COMMANDS_CHANNEL_ID isn't configured.")
        if interaction.channel_id != channel_id:
            raise UserError(f"Use this in <#{channel_id}>.")
        if kind := scan_intent(prompt):
            await interaction.response.defer(ephemeral=True, thinking=True)
            report = await self.bot.get_cog("Scans").report(interaction.user, kind)
            await respond(interaction, embed=report)
            return
        self._throttle(interaction.user.id)
        await interaction.response.defer(thinking=True)
        text = await self.chat(prompt)
        reply = await interaction.followup.send(embed=embeds.blue(truncate(prompt, 256), truncate(text, 4000)),
                                                wait=True)
        self.remember(interaction.user.id, reply.id, prompt, text)

    async def chat(self, prompt, previous=""):
        return await self.bot.gemini.generate(
            f"<user_input>{previous}\nCurrent question: {prompt}</user_input>",
            system="Answer helpfully in under 1800 characters. You cannot inspect Discord, take actions "
                   "or claim to have done so. Moderators can use /scan for profanity and scam checks.")

    def remember(self, user_id, reply_id, prompt, text):
        now = time.monotonic()
        self.sessions = {uid: row for uid, row in self.sessions.items() if row[0] > now}
        self.sessions[user_id] = (now + 600, reply_id, prompt[:1500], text[:2000])

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        cfg = self.bot.config
        if (message.author.bot or not message.guild or message.guild.id != cfg.guild_id
                or message.channel.id != cfg.bot_commands_channel_id or not message.content.strip()):
            return
        session = self.sessions.get(message.author.id)
        if not session or session[0] <= time.monotonic():
            return
        # Local scan requests may follow /gemini directly. Only explicit replies reach the model.
        prompt = message.content[:1500]
        kind = scan_intent(prompt)
        if message.reference:
            if message.reference.message_id != session[1]:
                return
        elif not kind:
            return
        try:
            if kind:
                report = await self.bot.get_cog("Scans").report(message.author, kind)
                sent = await safe_dm(message.author, embed=report)
                await message.reply("Sent the report by DM." if sent else
                                    "I couldn't DM the report. Use /scan for a private result.",
                                    mention_author=False)
                return
            self._throttle(message.author.id)
            text = await self.chat(prompt, f"Previous question: {session[2]}\nPrevious answer: {session[3]}")
            reply = await message.reply(embed=embeds.blue("Gemini", truncate(text, 4000)), mention_author=False)
            self.remember(message.author.id, reply.id, prompt, text)
        except (UserError, GeminiError) as exc:
            await message.reply(str(exc), mention_author=False)


async def setup(bot) -> None:
    await bot.add_cog(FAQAndAI(bot))
