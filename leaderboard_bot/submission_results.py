"""Private and moderator summaries share the same committed before/after snapshot."""
from decimal import Decimal
import discord
import re
from ocr import SUFFIXES
from player_language import normalize, translate

LABELS={'packs':'Packs Opened','money':'Money Earned','coins':'Grade Coins',
        'shiny':'Shiny Cards','playtime':'Total Playtime'}

REQUIRED_STATS = ('packs', 'money', 'coins', 'shiny')

CAPTURE_STEPS = (
    '1. In Fortnite, open **Player Stats** and select **Stats**. Scroll to the top. '
    'Keep your Epic name and the numbers on the right visible. If a requested row is farther down, '
    'scroll until you can see the whole row and take a second picture.\n'
    '2. Take a screenshot using the controls below.\n'
    '3. Send the screenshot using the attachment steps below.'
)

DEVICE_STEPS = (
    '**Windows:** Press **Windows + Shift + S**, then drag a box around the entire stats panel. '
    'Open this DM and press **Ctrl + V** to paste it.\n'
    '**PlayStation:** Press **Create** on PS5 or **SHARE** on PS4 and choose the screenshot option.\n'
    '**Xbox:** Press the **Share** button, or press the **Xbox** button and then **Y**.\n'
    '**Switch:** Press the square **Capture** button on the left controller.\n'
    '**Phone photo:** If you can’t get the screenshot onto Discord, hold your phone straight in front of the screen. '
    'Turn off flash, tap the stats to focus, and leave a little space around all four edges of the panel.'
)


def add_capture_help(embed, locale='en'):
    embed.add_field(name=translate(locale, 'upload'), value=translate(locale, 'attachment_help'), inline=False)
    if normalize(locale) != 'en':
        embed.add_field(name=translate(locale, 'upload'), value=translate(locale, 'capture'), inline=False)
        embed.add_field(name='Windows · PlayStation · Xbox · Switch',
                        value='Windows: **⊞ + Shift + S → Ctrl + V**\n'
                              'PS5: **Create** · PS4: **SHARE**\n'
                              'Xbox: **Share** / **Xbox → Y** · Switch: **Capture**\n'
                              + translate(locale, 'photo'), inline=False)
        return embed

    embed.add_field(name='How to capture your stats', value=CAPTURE_STEPS, inline=False)
    embed.add_field(name='Screenshot buttons and phone photos', value=DEVICE_STEPS, inline=False)
    return embed


def display(key,value):
    if value is None:return 'Not recorded'
    if key=='playtime':
        days,seconds=divmod(value,86400);hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
        return f'{days:02d}d {hours:02d}h {minutes:02d}m {seconds:02d}s'
    if key=='money':
        for suffix,power in reversed(list(SUFFIXES.items())):
            if value>=10**power:return '$'+format(Decimal(value)/Decimal(10**power),'.3f').rstrip('0').rstrip('.')+suffix
        return '$0'
    return f'{value:,}'

def image_failed(payload):
    return any(re.match(r'^Image [12]:', str(note)) for note in payload.get('warnings', []))


def localized_result(payload, url, locale):
    recognized = payload.get('recognized', {})
    saved = payload.get('after', {})
    embed = discord.Embed(title=translate(locale, 'result'),
                          color=0x2ECC71 if recognized else 0xE74C3C)
    if not recognized:
        embed.description = translate(locale, 'failed')
    name = payload.get('username')
    if name:
        embed.add_field(name=translate(locale, 'name'),
                        value=discord.utils.escape_markdown(discord.utils.escape_mentions(name)), inline=False)
    for key in LABELS:
        current = display(key, saved[key]) if saved.get(key) is not None else translate(locale, 'none')
        line = f"**{translate(locale, 'saved')}:** {current}"
        if key in recognized:
            line += f" · **{translate(locale, 'read')}:** {display(key, recognized[key])}"
        embed.add_field(name=translate(locale, key), value=line, inline=False)
    missing = [translate(locale, key) for key in REQUIRED_STATS if key not in recognized]
    if not name:
        missing.append(translate(locale, 'name'))
    if missing:
        embed.add_field(name='↻', value=translate(locale, 'retry', fields=', '.join(missing)), inline=False)
    if image_failed(payload):
        embed.add_field(name='↻', value=translate(locale, 'failed_image'), inline=False)
    if missing or image_failed(payload) or payload.get('error'):
        add_capture_help(embed, locale)
    if url:
        embed.add_field(name=translate(locale, 'upload'), value=f'[↗]({url})', inline=False)
    return embed


def result_embed(payload,url=None, *, for_player=True, locale='en'):
    if for_player and normalize(locale) != 'en':
        return localized_result(payload, url, locale)
    error=payload.get('error');recognized=payload.get('recognized',{})
    missing = [LABELS[key] for key in REQUIRED_STATS if key not in recognized]
    if not payload.get('username'):
        missing.append('Epic name')
    needs_retry = for_player and (error or missing or image_failed(payload))
    embed=discord.Embed(title='Screenshot could not be processed' if error else 'Screenshot results',
                        color=0xE74C3C if error else 0x2ECC71)
    if for_player and error:
        embed.description = 'I couldn’t save any stats from this submission. Your saved scores are still available.'
    elif needs_retry:
        embed.description = 'I processed the stats I could read. The results below show your saved scores.'
    elif error:
        embed.description = str(error)[:1000]
    if payload.get('username'):
        embed.add_field(name='Epic name',value=discord.utils.escape_markdown(discord.utils.escape_mentions(payload['username'])),inline=False)
    before,after=payload.get('before',{}),payload.get('after',{})
    for key,label in LABELS.items():
        old,new=before.get(key),after.get(key)
        if key not in recognized:
            line=f'Not read in this submission. Saved: {display(key,new)}.'
        elif new!=old:
            line=f'{display(key,old)} → **{display(key,new)}**'
        else:
            line=f'No change. Read: {display(key,recognized[key])}; saved best: {display(key,new)}.'
        embed.add_field(name=label,value=line,inline=False)
    warnings=payload.get('warnings',[])
    if warnings and not for_player:embed.add_field(name='Recognition notes',value='\n'.join(dict.fromkeys(str(w) for w in warnings))[:1000],inline=False)
    if needs_retry:
        if missing:
            embed.add_field(name='Please send a new image', value='Show **' + ', '.join(missing) +
                            '** clearly. You can resend just the rows listed here, with your Epic name visible.', inline=False)
        if image_failed(payload):
            embed.add_field(name='Image could not be read', value=translate(locale, 'failed_image'), inline=False)
        add_capture_help(embed)
    if url:embed.add_field(name='Submission',value=f'[Open your original message]({url})',inline=False)
    embed.set_footer(text='Scores belong to your Discord account. Unreadable stats stay unchanged; lifetime bests never decrease.')
    return embed
