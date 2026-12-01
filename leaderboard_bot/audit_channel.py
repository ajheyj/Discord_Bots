"""Durable delivery of admin edit logs to a configured Discord text channel."""
import asyncio
import json
from datetime import datetime
import discord

# Update this version and its notes together for each release.
RELEASE_VERSION = '2026-11-30.2'
RELEASE_NOTES = (
    'Improves multilingual stat recognition, large currency values, and recovery from angled monitor photos.',
    'Adds localized upload and retake instructions, language preferences, and leaderboard opt-out.',
    'Adds Discord-based setup, multiple moderator roles, selectable stat boards, and optional operator audit copies.',
)

class AuditChannel:
    def __init__(self, bot, store, guild_id, channel_id, categories, display, *, announce_updates=False, operator_guild_id=0):
        self.bot, self.store = bot, store
        self.guild_id, self.channel_id = guild_id, channel_id
        self.categories, self.display = categories, display
        self.lock = asyncio.Lock()
        self.announce_updates = announce_updates
        self.operator_guild_id = operator_guild_id

    def release_pending(self):
        if not self.announce_updates:
            return False
        with self.store.db:
            self.store.db.execute(
                'CREATE TABLE IF NOT EXISTS release_notices ('
                'channel TEXT NOT NULL, version TEXT NOT NULL, '
                'PRIMARY KEY (channel, version))'
            )
        return self.store.db.execute(
            'SELECT 1 FROM release_notices WHERE channel=? AND version=?',
            (str(self.channel_id), RELEASE_VERSION),
        ).fetchone() is None

    async def send_release_notice(self, channel):
        embed = discord.Embed(
            title=f'Leaderboard bot updated · {RELEASE_VERSION}',
            description='\n'.join(f'• {note}' for note in RELEASE_NOTES),
            color=0x3498DB,
        )
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        with self.store.db:
            self.store.db.execute(
                'INSERT INTO release_notices (channel, version) VALUES (?, ?)',
                (str(self.channel_id), RELEASE_VERSION),
            )

    @staticmethod
    def read_status(data):
        recognized=data.get('recognized') or {}
        if not recognized:return 'failed'
        if data.get('warnings') or not all(key in recognized for key in ('packs','money','coins','shiny')):
            return 'partial'
        return 'successful'

    async def submission_thread(self, channel, kind):
        names = {'successful': 'Complete reads', 'partial': 'Partial reads', 'failed': 'Failed reads'}
        if self.operator_guild_id:
            names.update(successful='Success Reads', partial='Partial Reads', failed='Failed Reads', admin='Audit Events')
            guild = self.bot.get_guild(self.guild_id)
            source = guild.name if guild else str(self.guild_id)
            suffix = ' ' + names[kind]
            name = source[:100-len(suffix)] + suffix
            saved = self.store.db.execute(
                'SELECT thread FROM operator_audit_threads WHERE channel=? AND source=? AND kind=?',
                (str(channel.id), str(self.guild_id), kind)).fetchone()
        else:
            name = names[kind]
            self.store.db.execute('CREATE TABLE IF NOT EXISTS audit_threads(kind TEXT PRIMARY KEY,channel TEXT,thread TEXT)')
            self.store.db.commit()
            saved = self.store.db.execute('SELECT thread FROM audit_threads WHERE kind=? AND channel=?',
                                          (kind, str(channel.id))).fetchone()
        thread = None
        if saved:
            try:
                thread = await self.bot.fetch_channel(int(saved[0]))
            except discord.NotFound:
                pass
        if thread is not None:
            if (not isinstance(thread, discord.Thread) or thread.parent_id != channel.id
                    or thread.guild.id != (self.operator_guild_id or self.guild_id)):
                raise ValueError('Saved audit thread does not belong to the configured audit channel.')
            changes = {}
            if thread.archived:
                changes['archived'] = False
            if thread.name != name:
                changes['name'] = name
            if changes:
                await thread.edit(**changes)
            return thread
        thread = await channel.create_thread(name=name, type=discord.ChannelType.public_thread,
                                             auto_archive_duration=10080,
                                             reason='Separate leaderboard submission audits')
        with self.store.db:
            if self.operator_guild_id:
                self.store.db.execute('INSERT OR REPLACE INTO operator_audit_threads VALUES(?,?,?,?)',
                                      (str(channel.id), str(self.guild_id), kind, str(thread.id)))
            else:
                self.store.db.execute('INSERT OR REPLACE INTO audit_threads VALUES(?,?,?)',
                                      (kind, str(channel.id), str(thread.id)))
        return thread

    def pending_events(self):
        if not self.operator_guild_id:
            return (
                self.store.pending_admin_audits(),
                [row for row in self.store.pending_submission_failures() if self.store.result(row[1]) is None],
                self.store.db.execute('SELECT message,user,url,payload,dm_status FROM submission_results '
                                      'WHERE delivered_message IS NULL ORDER BY time LIMIT 20').fetchall(),
            )
        db = self.store.db
        destination = (str(self.channel_id),)
        return (
            db.execute("""SELECT a.id,a.actor,a.user,a.time,a.action,a.category,a.before_values,a.after_values,a.reason
                FROM admin_audit a WHERE NOT EXISTS (SELECT 1 FROM operator_audit_delivery d
                WHERE d.channel=? AND d.kind='admin' AND d.event=CAST(a.id AS TEXT))
                ORDER BY a.id LIMIT 20""", destination).fetchall(),
            db.execute("""SELECT f.id,f.message,f.user,f.url,f.time,f.reason FROM submission_failures f
                WHERE NOT EXISTS (SELECT 1 FROM submission_results r WHERE r.message=f.message)
                AND NOT EXISTS (SELECT 1 FROM operator_audit_delivery d
                WHERE d.channel=? AND d.kind='failure' AND d.event=CAST(f.id AS TEXT))
                ORDER BY f.id LIMIT 20""", destination).fetchall(),
            db.execute("""SELECT r.message,r.user,r.url,r.payload,r.dm_status FROM submission_results r
                WHERE NOT EXISTS (SELECT 1 FROM operator_audit_delivery d WHERE d.channel=?
                AND d.kind='result' AND d.event=r.message AND d.payload=r.payload)
                ORDER BY r.time LIMIT 20""", destination).fetchall(),
        )

    def mark_operator_delivered(self, kind, event, payload=''):
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO operator_audit_delivery VALUES(?,?,?,?)',
                                  (str(self.channel_id), kind, str(event), payload))

    def embed(self, row):
        audit_id, actor, user, time, action, category, before, after, reason = row
        before, after = json.loads(before), json.loads(after)
        embed = discord.Embed(title='Score corrected' if action == 'set' else 'Player removed',
                              color=0xE5B83B if action == 'set' else 0xE74C3C,
                              timestamp=datetime.fromisoformat(time))
        embed.add_field(name='Moderator', value=f'<@{actor}>\nID: {actor}')
        embed.add_field(name='Player', value=f'<@{user}>\nID: {user}')
        keys = (category,) if category else tuple(key for key in before if key in self.categories)
        for key in keys:
            # Show the exact stored integers as well as the abbreviated display.
            old = f'{self.display(key,before[key])} (exact: {before[key]})' if key in before else 'Not recorded'
            new = f'{self.display(key,after[key])} (exact: {after[key]})' if after else 'Removed'
            embed.add_field(name=self.categories[key][0], value=f'Before: {old}\nAfter: {new}', inline=False)
        embed.add_field(name='Reason', value=discord.utils.escape_markdown(reason), inline=False)
        embed.set_footer(text=f'Admin audit #{audit_id}')
        return embed

    def failure_embed(self, row):
        failure_id,message_id,user,url,time,reason = row
        embed = discord.Embed(title='Screenshot processing failed',color=0xE74C3C,
                              description=f'[Open original image message]({url})',
                              timestamp=datetime.fromisoformat(time))
        embed.add_field(name='Player',value=f'<@{user}>\nID: {user}')
        embed.add_field(name='Message ID',value=message_id)
        embed.add_field(name='Reason',value=discord.utils.escape_markdown(reason),inline=False)
        if self.store.seen(message_id):
            embed.add_field(name='Current status',value='This submission has since processed successfully.',inline=False)
        embed.set_footer(text=f'Submission failure #{failure_id} • same message/reason logged once')
        return embed

    async def flush(self):
        if not self.channel_id:
            return
        async with self.lock:
            if self.operator_guild_id and (not self.guild_id or not self.store.operator_audit_enabled()):
                return
            rows, failures, results = self.pending_events()
            release_pending = self.release_pending()
            if not release_pending and not rows and not failures and not results:
                return
            channel = await self.bot.fetch_channel(self.channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != (self.operator_guild_id or self.guild_id):
                raise ValueError('Audit destination must be a text channel in the configured server.')
            if self.operator_guild_id:
                if channel.guild.id == self.guild_id or channel.permissions_for(channel.guild.default_role).view_channel:
                    raise ValueError('Operator audit must use a private channel in a separate server.')
                if release_pending or rows:
                    admin_thread = await self.submission_thread(channel, 'admin')
            else:
                admin_thread = channel
            if release_pending:
                await self.send_release_notice(admin_thread)
            for row in rows:
                message = await admin_thread.send(embed=self.embed(row), allowed_mentions=discord.AllowedMentions.none())
                if self.operator_guild_id:
                    self.mark_operator_delivered('admin', row[0])
                else:
                    self.store.mark_admin_delivered(row[0], message.id)
            for row in failures:
                target=await self.submission_thread(channel,'failed')
                message = await target.send(embed=self.failure_embed(row), allowed_mentions=discord.AllowedMentions.none())
                if self.operator_guild_id:
                    self.mark_operator_delivered('failure', row[0])
                else:
                    self.store.mark_failure_delivered(row[0], message.id)

            from submission_results import result_embed
            from pathlib import Path
            for mid,user,url,payload,dm_status in results:
                data=json.loads(payload)
                embed=result_embed(data,url,for_player=False)
                if data.get('recognized'):
                    exact='\n'.join(f'{key}: {value} → {data.get("after",{}).get(key,"not recorded")}' for key,value in ((k,data.get('before',{}).get(k,'not recorded')) for k in data.get('after',{})))
                    if exact:embed.add_field(name='Exact saved values (before → after)',value=exact[:1000],inline=False)
                embed.add_field(name='Discord account',value=f'<@{user}> (ID: {user})',inline=False)
                embed.add_field(name='Private delivery',value=dm_status or 'Pending; /submission-result also available',inline=False)
                files=[];skipped=0
                # A DM jump link is visible only to its participants. Copy cached images to the audit channel.
                config=getattr(self.bot,'config',None)
                root=Path(config.spool) if config else self.store.path.parent/'spool'
                for path in sorted((root/str(mid)).glob('*.img'))[:2]:
                    if path.stat().st_size<=channel.guild.filesize_limit:
                        files.append(discord.File(path,filename=f'submission-{mid}-{path.stem}.png'))
                    else:skipped+=1
                if skipped:embed.add_field(name='Omitted attachments',value=f'{skipped} image(s) exceed the audit channel upload limit.',inline=False)
                if not files:
                    embed.add_field(name='Images',value='Cached images unavailable or exceed the audit channel upload limit. DM links are private to the submitter.',inline=False)
                try:
                    target=await self.submission_thread(channel,self.read_status(data))
                    message=await target.send(embed=embed,files=files,allowed_mentions=discord.AllowedMentions.none())
                finally:
                    for file in files:file.close()
                if self.operator_guild_id:
                    self.mark_operator_delivered('result', mid, payload)
                    continue
                with self.store.db:
                    self.store.db.execute('UPDATE submission_results SET delivered_message=? WHERE message=? AND payload=?',(str(message.id),mid,payload))
                    self.store.db.execute('UPDATE submission_failures SET delivered_message=? WHERE message=? AND delivered_message IS NULL',(str(message.id),mid))
