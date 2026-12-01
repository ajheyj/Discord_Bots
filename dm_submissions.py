"""Server-only slash entry point opens a time-limited private DM upload session."""
import time
import discord
from discord import app_commands
from player_language import LANGUAGE_NAMES, interaction_language, normalize, translate
from submission_results import add_capture_help, result_embed

def register_submissions(bot,store,guild_id):
    @bot.tree.command(name='submit',description='Start a private screenshot submission in DMs')
    @app_commands.guild_only()
    async def submit(interaction:discord.Interaction):
        locale = interaction_language(store, interaction)
        if interaction.guild_id!=(guild_id() if callable(guild_id) else guild_id):
            await interaction.response.send_message(translate(locale, 'server'),ephemeral=True);return
        await interaction.response.defer(ephemeral=True)
        try:
            instructions = discord.Embed(
                title='Leaderboard screenshot submission',
                description='Send one or two PNG, JPG or WebP images in this DM per message, up to 15 MB each. '
                'I’ll send you a private result showing which stats I saved. Moderators may see your images and results '
                'in the audit channel. Your upload session lasts 24 hours.',
            )
            if normalize(locale) != 'en':
                instructions.title = translate(locale, 'upload')
                instructions.description = 'PNG · JPG · WebP | 1–2 | ≤15 MB\n' + translate(locale, 'upload_notice')
            if getattr(bot, 'operator_audit_channel_id', 0) and store.operator_audit_enabled():
                instructions.description += '\n' + translate(locale, 'operator_audit_notice')
            await interaction.user.send(embed=add_capture_help(instructions, locale),
                                        allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.followup.send(translate(locale, 'blocked'),ephemeral=True);return
        with store.db:store.db.execute('INSERT OR REPLACE INTO dm_sessions VALUES(?,?)',(str(interaction.user.id),time.time()+86400))
        await interaction.followup.send(translate(locale, 'check_dm'),ephemeral=True)

    @bot.tree.command(name='submission-result',description='Privately view your latest screenshot result')
    @app_commands.guild_only()
    async def submission_result(interaction:discord.Interaction):
        locale = interaction_language(store, interaction)
        if interaction.guild_id!=(guild_id() if callable(guild_id) else guild_id):
            await interaction.response.send_message(translate(locale, 'server'),ephemeral=True);return
        row=store.db.execute('SELECT message,url FROM submission_results WHERE user=? ORDER BY time DESC LIMIT 1',(str(interaction.user.id),)).fetchone()
        if not row:
            await interaction.response.send_message(translate(locale, 'pending'),ephemeral=True);return
        await interaction.response.send_message(embed=result_embed(store.result(row[0]),row[1],locale=locale),ephemeral=True)

    @bot.tree.command(name='language', description='Choose the language for private bot messages')
    @app_commands.guild_only()
    @app_commands.choices(language=[app_commands.Choice(name='Follow Discord', value='auto')] + [
        app_commands.Choice(name=name, value=locale) for locale, name in LANGUAGE_NAMES.items()
    ])
    async def language(interaction: discord.Interaction, language: str):
        if interaction.guild_id != (guild_id() if callable(guild_id) else guild_id):
            locale = interaction_language(store, interaction)
            await interaction.response.send_message(translate(locale, 'server'), ephemeral=True)
            return
        locale = interaction_language(store, interaction, override=language)
        await interaction.response.send_message(translate(locale, 'language'), ephemeral=True)
