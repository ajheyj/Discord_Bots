import asyncio,logging,os,time
from decimal import Decimal
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv
from ocr import extract,OCRFailure,SUFFIXES,merge_screenshots
from store import Store
from admin_commands import check_moderator, register_admin
from audit_channel import AuditChannel
from submission_replay import SubmissionReplay
from queue_config import QueueConfig
load_dotenv()
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
GUILD=int(os.getenv('GUILD_ID') or '0'); SUB=int(os.getenv('SUBMISSIONS_CHANNEL_ID') or '0'); BOARD=int(os.getenv('LEADERBOARD_CHANNEL_ID') or '0')
ADMIN_ROLE=int(os.getenv('ADMIN_ROLE_ID') or '0'); AUDIT_CHANNEL=int(os.getenv('AUDIT_CHANNEL_ID') or '0')
if ADMIN_ROLE < 0 or AUDIT_CHANNEL < 0 or (ADMIN_ROLE and ADMIN_ROLE == GUILD):
    raise ValueError('Use valid role/channel IDs; @everyone cannot be the admin role.')
OPERATOR_GUILD = int(os.getenv('OPERATOR_AUDIT_GUILD_ID') or '0')
OPERATOR_CHANNEL = int(os.getenv('OPERATOR_AUDIT_CHANNEL_ID') or '0')
if bool(OPERATOR_GUILD) != bool(OPERATOR_CHANNEL) or min(OPERATOR_GUILD, OPERATOR_CHANNEL) < 0:
    raise ValueError('Set both operator audit IDs or leave both unset.')
HISTORY_HOURS=int(os.getenv('HISTORY_LOOKBACK_HOURS') or '72')
DB=Store(os.getenv('DATABASE_PATH','data/leaderboard.sqlite3'))
saved_setup = DB.guild_setup()
if saved_setup:
    GUILD, SUB, BOARD, AUDIT_CHANNEL, ADMIN_ROLE = saved_setup

META={'packs':('📦 Packs Opened',0xE5B83B),'money':('💰 Money Earned',0x2ECC71),'coins':('🪙 Grade Coins',0x9B59B6),'shiny':('✨ Shiny Cards',0x3498DB),'playtime':('⏱️ Total Playtime',0xE67E22)}
def display(key,value):
    if value is None:return 'Not recorded'
    if key=='playtime':
        days,seconds=divmod(value,86400);hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
        return f'{days:02d}d {hours:02d}h {minutes:02d}m {seconds:02d}s'
    if key!='money': return f'{value:,}'
    for suffix,power in reversed(list(SUFFIXES.items())):
        if value>=10**power:
            return '$'+format(Decimal(value)/Decimal(10**power),'.3f').rstrip('0').rstrip('.')+suffix
    return '$0'
def player_label(user,name):
    return f'{discord.utils.escape_markdown(discord.utils.escape_mentions(name))} (<@{user}>)'

class Bot(discord.Client):
    def __init__(self):
        intents=discord.Intents.default(); intents.message_content=True
        super().__init__(intents=intents,allowed_mentions=discord.AllowedMentions.none())
        self.tree=app_commands.CommandTree(self); self.lock=asyncio.Lock()
        self.setup_lock = asyncio.Lock()
        self.audit_channel_id=AUDIT_CHANNEL
        self.operator_audit_channel_id=OPERATOR_CHANNEL
        self.config=QueueConfig.from_env(DB.path)
        self.submissions=SubmissionReplay(self,DB,GUILD,SUB,hours=HISTORY_HOURS,config=self.config)
        self.boards_dirty=True;self.board_revision=0;self.last_board_check=0
    async def setup_hook(self):
        if GUILD:
            await self.sync_guild_commands(GUILD)
        else:
            await self.tree.sync()
        if GUILD and BOARD:
            self.start_leaderboard()

    async def sync_guild_commands(self, guild_id):
        guild = discord.Object(id=guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    def start_leaderboard(self):
        self.submissions.pipeline.start()
        self.refresh.change_interval(seconds=self.config.board_interval)
        self.refresh.start()
        self.audit_refresh.start()
        self.history_task = asyncio.create_task(self.submissions.run())
    async def reaction(self,msg,emoji,remove=False):
        try:
            if remove: await msg.remove_reaction(emoji,self.user)
            else: await msg.add_reaction(emoji)
        except discord.HTTPException: logging.warning('Reaction failed for message %s',msg.id)
    async def on_message(self,msg):
        if not (GUILD and BOARD):
            return
        if not msg.author.bot and msg.guild is None and msg.attachments and not self.submissions.eligible(msg):
            await self.submissions.private_notice(msg,'Run /submit in the leaderboard server to open a 24-hour private upload session, then send your screenshots here.')
            return
        await self.submissions.enqueue(msg)

    def mark_scores_changed(self):
        self.board_revision+=1;self.boards_dirty=True

    async def close(self):
        task=getattr(self,'history_task',None)
        if task is not None:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.refresh.cancel();self.audit_refresh.cancel()
        await self.submissions.pipeline.close()
        await super().close()

    async def boards(self):
        async with self.lock:
            channel=await self.fetch_channel(BOARD)
            if channel.guild.id!=GUILD: raise ValueError('Leaderboard channel belongs to another server')
            from leaderboard_guide import ensure_guide
            await ensure_guide(self,DB,channel,META)
            disabled = DB.disabled_boards()
            for key,(title,color) in META.items():
                if key in disabled:
                    mid = DB.board(key)
                    if mid:
                        try:
                            message = await channel.fetch_message(mid)
                            if message.author.id == self.user.id:
                                if message.embeds:
                                    await message.edit(content=f'{title} is disabled.', embed=None)
                                if message.pinned:
                                    try:
                                        await message.unpin(reason='Leaderboard disabled')
                                    except discord.Forbidden:
                                        logging.warning('Pin permission missing for disabled leaderboard %s', key)
                        except discord.NotFound:
                            pass
                    continue
                all_rows=DB.ranked(key); rows=all_rows[:10]
                lines=[f'**{1+sum(r[2]>v for r in all_rows)}.** {player_label(u,n)} — **{display(key,v)}**' for u,n,v in rows]
                embed=discord.Embed(title=title+' — Top 10',description='\n'.join(lines) or 'No submissions yet.',color=color)
                embed.set_footer(text='All-time personal bests • /rank • /leaderboard')
                mid=DB.board(key); message=None
                if mid:
                    try: message=await channel.fetch_message(mid)
                    except discord.NotFound: pass
                if message:
                    old=message.embeds[0] if message.embeds else None
                    if old is None or old.title!=embed.title or old.description!=embed.description or old.color!=embed.color or old.footer.text!=embed.footer.text:
                        await message.edit(content=None, embed=embed)
                else:
                    message=await channel.send(embed=embed); DB.save_board(key,message.id)
                if not message.pinned:
                    try: await message.pin(reason='Leaderboard')
                    except discord.Forbidden: logging.warning('Pin permission missing; manually pin leaderboard messages')
    @tasks.loop(seconds=60)
    async def audit_refresh(self):
        results = await asyncio.gather(audit_log.flush(), operator_audit.flush(), return_exceptions=True)
        for destination, result in zip(('server', 'operator'), results, strict=True):
            if isinstance(result, Exception):
                logging.error('%s audit delivery pending; will retry', destination, exc_info=result)
    @audit_refresh.before_loop
    async def before_audit_refresh(self): await self.wait_until_ready()
    @tasks.loop(seconds=30)
    async def refresh(self):
        if not self.boards_dirty and time.monotonic()-self.last_board_check<300:return
        revision=self.board_revision
        try:
            await self.boards();self.last_board_check=time.monotonic()
            if revision==self.board_revision:self.boards_dirty=False
        except Exception:logging.exception('Leaderboard refresh failed')
    @refresh.before_loop
    async def before_refresh(self): await self.wait_until_ready()
bot=Bot()
from dm_submissions import register_submissions
from player_language import interaction_language, translate
register_submissions(bot,DB,lambda: GUILD if BOARD else 0)
@bot.tree.command(name='leaderboard-privacy', description='Leave or rejoin the leaderboard')
@app_commands.guild_only()
@app_commands.choices(action=[
    app_commands.Choice(name='Opt out', value='hide'),
    app_commands.Choice(name='Rejoin', value='show'),
])
async def leaderboard_privacy(interaction: discord.Interaction, action: str):
    locale = interaction_language(DB, interaction)
    if interaction.guild_id != GUILD or not BOARD:
        await interaction.response.send_message(translate(locale, 'server'), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    hidden = action == 'hide'
    DB.set_leaderboard_hidden(interaction.user.id, hidden)
    bot.mark_scores_changed()
    summary = translate(locale, 'board_hidden' if hidden else 'board_visible')
    try:
        await bot.boards()
    except Exception:
        logging.exception('Leaderboard visibility saved; board refresh pending')
        summary += '\n' + translate(locale, 'board_pending')
    await interaction.followup.send(summary, ephemeral=True)


@bot.tree.command(description='View your personal standings across all tracked statistics')
@app_commands.guild_only()
async def rank(interaction:discord.Interaction):
    locale = interaction_language(DB, interaction)
    if interaction.guild_id != GUILD or not BOARD:
        await interaction.response.send_message(translate(locale, 'server'), ephemeral=True)
        return
    if DB.leaderboard_hidden(interaction.user.id):
        await interaction.response.send_message(translate(locale, 'board_hidden'), ephemeral=True)
        return
    epic=DB.identity(interaction.user.id)
    lines=['**'+translate(locale, 'name')+': '+discord.utils.escape_markdown(discord.utils.escape_mentions(epic))+'**'] if epic else []
    disabled = DB.disabled_boards()
    for key in META:
        if key in disabled:
            continue
        title = translate(locale, key)
        rows=DB.ranked(key); found=next(((i,u,n,v) for i,(u,n,v) in enumerate(rows,1) if u==str(interaction.user.id)),None)
        if found:
            i,u,n,v=found; position=1+sum(r[2]>v for r in rows)
            lines.append(f'{title}: **#{position}** / {len(rows)} — {display(key,v)}')
        else: lines.append(title+': '+translate(locale, 'none'))
    await interaction.response.send_message('\n'.join(lines) or translate(locale, 'none'),ephemeral=True)
@bot.tree.command(description='Browse rankings, including players outside the top 10')
@app_commands.choices(category=[app_commands.Choice(name=title,value=key) for key,(title,_) in META.items()])
@app_commands.guild_only()
async def leaderboard(interaction:discord.Interaction,category:str='packs',page:app_commands.Range[int,1,100000]=1):
    locale = interaction_language(DB, interaction)
    if interaction.guild_id != GUILD or not BOARD:
        await interaction.response.send_message(translate(locale, 'server'), ephemeral=True)
        return
    if category in DB.disabled_boards():
        await interaction.response.send_message(translate(locale, 'board_disabled'), ephemeral=True)
        return
    rows=DB.ranked(category); start=(page-1)*10
    lines=[f'{1+sum(r[2]>v for r in rows)}. {player_label(u,n)} — {display(category,v)}' for u,n,v in rows[start:start+10]]
    await interaction.response.send_message(f'**{translate(locale, category)} — {translate(locale, "page")} {page}**\n'+('\n'.join(lines) or translate(locale, 'none')),ephemeral=True)
audit_log=AuditChannel(bot, DB, GUILD, AUDIT_CHANNEL, META, display, announce_updates=True)
operator_audit = AuditChannel(bot, DB, GUILD, OPERATOR_CHANNEL, META, display,
                              announce_updates=True, operator_guild_id=OPERATOR_GUILD)
register_admin(bot, DB, lambda: GUILD if BOARD else 0, META, display, role_id=lambda: DB.moderator_roles(ADMIN_ROLE),
               audit_channel=audit_log,queue_status=bot.submissions.pipeline.status)

@bot.tree.command(name='leaderboard-setup', description='Choose the channels and optional moderator role for this server')
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    submissions='Optional screenshot channel. Leave blank to accept screenshots only by DM.',
    leaderboard_channel='Text channel for the public leaderboard and submission guide',
    audit='Private moderator text channel for audit logs. Omit to disable.',
    moderator='First role allowed to moderate scores and boards',
    moderator_2='Additional moderator role', moderator_3='Additional moderator role',
    moderator_4='Additional moderator role', moderator_5='Additional moderator role',
    clear_moderators='Clear the role list and use Manage Server permission',
    mirror_audit='Copy historical and new audit records, including available screenshots, to the private operator server',
    packs='Publish Packs Opened', money='Publish Money Earned',
    coins='Publish Grade Coins', shiny='Publish Shiny Cards', playtime='Publish Total Playtime',
)
async def leaderboard_setup(
    interaction: discord.Interaction,
    leaderboard_channel: discord.TextChannel,
    submissions: discord.TextChannel | None = None,
    audit: discord.TextChannel | None = None,
    moderator: discord.Role | None = None,
    moderator_2: discord.Role | None = None,
    moderator_3: discord.Role | None = None,
    moderator_4: discord.Role | None = None,
    moderator_5: discord.Role | None = None,
    clear_moderators: bool = False,
    mirror_audit: bool | None = None,
    packs: bool | None = None, money: bool | None = None, coins: bool | None = None,
    shiny: bool | None = None, playtime: bool | None = None,
):
    global GUILD, SUB, BOARD, AUDIT_CHANNEL, ADMIN_ROLE
    guild = interaction.guild
    if guild is None or not interaction.permissions.manage_guild:
        await interaction.response.send_message('You need Manage Server to configure the leaderboard.', ephemeral=True)
        return
    if mirror_audit and (not OPERATOR_CHANNEL or OPERATOR_GUILD == guild.id):
        await interaction.response.send_message('The operator must first configure a private audit channel in a separate server.', ephemeral=True)
        return
    channels = [channel for channel in (submissions, leaderboard_channel, audit) if channel is not None]
    if (any(channel.guild.id != guild.id for channel in channels)
            or len({channel.id for channel in channels}) != len(channels)):
        await interaction.response.send_message('Choose distinct text channels in this server.', ephemeral=True)
        return
    selected_roles = [role for role in (moderator, moderator_2, moderator_3, moderator_4, moderator_5) if role]
    if selected_roles and clear_moderators:
        await interaction.response.send_message('Choose moderator roles or clear the list in a separate run.', ephemeral=True)
        return
    if any(role.guild.id != guild.id or role.is_default() for role in selected_roles):
        await interaction.response.send_message('Choose a moderator role in this server other than @everyone.', ephemeral=True)
        return
    if audit and audit.permissions_for(guild.default_role).view_channel:
        await interaction.response.send_message('Choose an audit channel that @everyone cannot view. It may contain player screenshots.', ephemeral=True)
        return
    requirements = [
        (leaderboard_channel, ('view_channel', 'read_message_history', 'send_messages', 'embed_links')),
    ]
    if submissions is not None:
        requirements.append((submissions, ('view_channel', 'read_message_history')))
    if audit:
        requirements.append((audit, ('view_channel', 'read_message_history', 'send_messages', 'embed_links',
                                     'attach_files', 'create_public_threads', 'send_messages_in_threads')))
    for channel, required in requirements:
        permissions = channel.permissions_for(guild.me)
        missing = [name.replace('_', ' ') for name in required if not getattr(permissions, name)]
        if missing:
            await interaction.response.send_message(
                f'I need these permissions in {channel.mention}: {", ".join(missing)}.', ephemeral=True)
            return
    await interaction.response.defer(ephemeral=True)
    async with bot.setup_lock:
        if GUILD and GUILD != guild.id:
            await interaction.followup.send('This bot instance is already configured for another server.', ephemeral=True)
            return
        already_running = bool(GUILD and BOARD)
        old_submissions = SUB
        moved_board = BOARD and BOARD != leaderboard_channel.id
        async with bot.lock, audit_log.lock, operator_audit.lock:
            if moved_board:
                # Remove old public scores so later opt-outs do not leave stale listings.
                try:
                    old_channel = await bot.fetch_channel(BOARD)
                    for key in ('instructions', *META):
                        message_id = DB.board(key)
                        if message_id is None:
                            continue
                        try:
                            message = await old_channel.fetch_message(message_id)
                            if message.author.id == bot.user.id:
                                await message.edit(content=f'Leaderboard moved to {leaderboard_channel.mention}.',
                                                   embed=None, allowed_mentions=discord.AllowedMentions.none())
                        except discord.NotFound:
                            continue
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    bot.mark_scores_changed()
                    await interaction.followup.send('I could not update the old leaderboard messages. Restore my access to that channel and retry.', ephemeral=True)
                    return
            GUILD, SUB, BOARD = guild.id, submissions.id if submissions else 0, leaderboard_channel.id
            AUDIT_CHANNEL = audit.id if audit else 0
            role_ids = sorted({role.id for role in selected_roles} or
                              (set() if clear_moderators else DB.moderator_roles(ADMIN_ROLE)))
            ADMIN_ROLE = role_ids[0] if role_ids else 0
            board_modes = {key: enabled for key, enabled in
                           zip(META, (packs, money, coins, shiny, playtime), strict=True)
                           if enabled is not None}
            DB.save_guild_setup(GUILD, SUB, BOARD, AUDIT_CHANNEL, ADMIN_ROLE,
                                additional_roles=role_ids[1:], board_modes=board_modes, mirror_audit=mirror_audit)
            if moved_board:
                with DB.db:
                    DB.db.execute('DELETE FROM boards')
            bot.audit_channel_id = AUDIT_CHANNEL
            bot.submissions.guild_id, bot.submissions.channel_id = GUILD, SUB
            pipeline = bot.submissions.pipeline
            pipeline.guild_id, pipeline.channel_id = GUILD, SUB
            if old_submissions != SUB:
                pipeline.channel = None
            pipeline.audit_enabled = bool(AUDIT_CHANNEL)
            audit_log.guild_id, audit_log.channel_id = GUILD, AUDIT_CHANNEL
            operator_audit.guild_id = GUILD
            bot.mark_scores_changed()
        if not already_running:
            bot.start_leaderboard()
        if old_submissions != SUB and already_running:
            bot.history_task.cancel()
            await asyncio.gather(bot.history_task, return_exceptions=True)
            bot.history_task = asyncio.create_task(bot.submissions.run())
        moderators = ', '.join(f'<@&{role}>' for role in role_ids) or 'members with Manage Server'
        disabled = DB.disabled_boards()
        published = ', '.join(title for key, (title, _) in META.items() if key not in disabled) or 'none'
        summary = (f'Setup saved. Submissions: {submissions.mention if submissions else "DM only via /submit"}. Leaderboard: {leaderboard_channel.mention}. '
                   f'Audit: {audit.mention if audit else "off"}. '
                   f'Moderators: {moderators}. Published boards: {published}. '
                   f'Operator audit copies: {"on" if OPERATOR_CHANNEL and DB.operator_audit_enabled() else "off"}.')
        try:
            await bot.boards()
        except Exception:
            logging.exception('Setup saved; initial leaderboard refresh pending')
            summary += ' The board will be published on the next successful refresh.'
        await interaction.followup.send(summary, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name='leaderboard-boards', description='Enable or disable a public stat leaderboard')
@app_commands.guild_only()
@app_commands.choices(category=[app_commands.Choice(name=title, value=key) for key, (title, _) in META.items()])
async def leaderboard_boards(interaction: discord.Interaction, category: str, enabled: bool):
    try:
        check_moderator(interaction, GUILD if BOARD else 0, DB.moderator_roles(ADMIN_ROLE))
    except app_commands.CheckFailure as error:
        await interaction.response.send_message(str(error), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    async with bot.lock:
        DB.set_board_modes({category: enabled})
        bot.mark_scores_changed()
    summary = f'{META[category][0]}: {"enabled" if enabled else "disabled"}.'
    try:
        await bot.boards()
    except Exception:
        logging.exception('Board setting saved; refresh pending')
        summary += ' The public channel will update on the next successful refresh.'
    await interaction.followup.send(summary, ephemeral=True)


if __name__=='__main__': bot.run(os.environ['DISCORD_TOKEN'],log_handler=None)
