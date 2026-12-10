"""Read the blue Player Stats layout by detecting its banner and row/value boxes."""
import re
import unicodedata
from difflib import SequenceMatcher
import cv2
import numpy as np
import pytesseract
from ocr import OCRFailure, AmbiguousPanel, number, playtime_seconds

ALIASES = {'packs': ('Packs Opened',), 'money': ('Money Earned',),
           'coins': ('Grade Coins Collected',), 'shiny': ('Shiny Cards Collected',),
           'playtime': ('Total Playtime',)}

PANEL_TITLES = (
    'Player Stats', 'Statistiques du joueur', 'Stats de joueur', 'Spielerstatistiken',
    'Estadísticas de jugador', 'Estadísticas del jugador', 'Statistik Pemain',
    'Statistiche giocatore', 'Statystyki gracza', 'Estatísticas do jogador',
    'Статистика игрока', 'إحصائيات اللاعب', 'プレイヤーの統計データ',
    '플레이어 통계', 'สถิติผู้เล่น', '玩家數據', '玩家数据',
)


def title_matches(text):
    normalized = ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if c.isalpha())
    return any(SequenceMatcher(None, normalized, title).ratio() >= .9
               for title in NORMALIZED_TITLES)


NORMALIZED_TITLES = tuple(
    ''.join(c for c in unicodedata.normalize('NFKD', title.casefold()) if c.isalpha())
    for title in PANEL_TITLES
)


def clean(text):
    return re.sub('[^a-z]', '', text.lower())

STANDARD_PASSES = ((100, 2), (140, 2), (140, 4))


def readings(image,min_conf=65, *, lang=None, passes=STANDARD_PASSES):
    rgb = np.asarray(image)
    for threshold, scale in passes:
        mask = 255-cv2.inRange(rgb,(threshold,threshold,threshold),(255,255,255))
        mask = cv2.copyMakeBorder(mask,8,8,8,8,cv2.BORDER_CONSTANT,value=255)
        mask = cv2.resize(mask,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
        data = pytesseract.image_to_data(mask,config='--psm 7',lang=lang,
                    output_type=pytesseract.Output.DICT,timeout=20)
        indices = [i for i,text in enumerate(data['text']) if text.strip()]
        if indices and min(float(data['conf'][i]) for i in indices) >= min_conf:
            yield ' '.join(data['text'][i].strip() for i in indices)

def agree(image, parser, label, min_conf=65, *, min_readings=2, passes=STANDARD_PASSES, fallback_passes=()):
    accepted=[]
    for text in readings(image,min_conf,passes=passes):
        try: accepted.append(parser(text))
        except (ValueError, OCRFailure): pass
    if len(set(accepted))>1:raise OCRFailure('Conflicting accepted readings for '+label)
    if len(accepted)<min_readings and fallback_passes:
        for text in readings(image,min_conf,passes=fallback_passes):
            try: accepted.append(parser(text))
            except (ValueError, OCRFailure): pass
        if len(set(accepted))>1:raise OCRFailure('Conflicting accepted readings for '+label)
    if len(accepted)<min_readings:raise OCRFailure('Could not confidently read '+label)
    return accepted[0]

def money_readings(image,min_conf=65):
    """Extra unrestricted OCR passes for short currency strings; no digit/suffix substitutions."""
    rgb=np.asarray(image)
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    _,otsu=cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
    masks=[255-cv2.inRange(rgb,(threshold,threshold,threshold),(255,255,255))
           for threshold in (120,140)] + [otsu]
    masks += [255-cv2.inRange(rgb,(threshold,threshold,threshold),(255,255,255)) for threshold in (80,90)]
    for mask,scale in zip(masks,(2,3,3,1,1)):
        padded=cv2.copyMakeBorder(mask,10,10,10,10,cv2.BORDER_CONSTANT,value=255)
        scaled=cv2.resize(padded,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
        for psm in ((7,8) if scale>1 else (7,)):
            data=pytesseract.image_to_data(scaled,config=f'--psm {psm}',
                         output_type=pytesseract.Output.DICT,timeout=20)
            indices=[i for i,text in enumerate(data['text']) if text.strip()]
            if indices and min(float(data['conf'][i]) for i in indices)>=min_conf:
                yield ' '.join(data['text'][i].strip() for i in indices)

def agree_money(image):
    accepted=[]
    def collect(texts):
        for text in texts:
            try:accepted.append(number(text,money=True))
            except OCRFailure:pass
    collect(readings(image))
    # A supported-number conflict cannot be rescued by a majority of later readings.
    if len(set(accepted))>1:raise OCRFailure('Could not confidently read Money Earned: conflicting accepted readings')
    if len(accepted)<2:collect(money_readings(image))
    if len(set(accepted))>1:raise OCRFailure('Could not confidently read Money Earned: conflicting accepted readings')
    if len(accepted)<2:
        raise OCRFailure(f'Could not confidently read Money Earned: only {len(accepted)} valid high-confidence reading(s); need two agreeing readings')
    return accepted[0]


def username(text):
    text=unicodedata.normalize('NFC',' '.join(text.split()))
    if not 1 <= len(text) <= 64 or any(c in text for c in '<>@') or not any(c.isalnum() for c in text):
        raise ValueError('Invalid username')
    return text

def category(text):
    candidates=[(SequenceMatcher(None,clean(text),clean(alias)).ratio(),key)
                for key,aliases in ALIASES.items() for alias in aliases]
    ranked=sorted(candidates,reverse=True)
    confidence,key=ranked[0]
    if confidence < .84 or confidence-ranked[1][0]<.08: raise ValueError('Unrecognized row')
    return key

def extract_player_panel(image):
    hsv=cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2HSV)
    _,_,stats,_=cv2.connectedComponentsWithStats(cv2.inRange(hsv,(90,90,90),(130,255,255)))
    components=[tuple(map(int,row)) for row in stats[1:]]
    headers=[r for r in components if r[2]>=max(180,image.width*.12) and r[3]>=25
             and 3<r[2]/r[3]<14 and r[4]/(r[2]*r[3])>.40]
    results=[]
    for x,y,w,h,_ in sorted(headers,key=lambda r:r[4],reverse=True)[:4]:
        title=image.crop((x+int(w*.18),y+int(h*.04),x+int(w*.86),y+int(h*.65)))
        if not any(title_matches(t) for t in readings(title, min_conf=0)):
            from image_scan import installed_label_models
            if not any(title_matches(t) for lang in installed_label_models()
                       for t in readings(title, min_conf=0, lang=lang)):
                continue
        name_image=image.crop((x+int(w*.18),y+int(h*.66),x+int(w*.86),y+h-2))
        try:
            name = agree(name_image, username, 'Player Stats username')
        except OCRFailure:
            # Try an intermediate brightness threshold and require three agreeing reads.
            try:
                name = agree(name_image, username, 'Player Stats username',
                             min_conf=45, min_readings=3,
                             passes=STANDARD_PASSES + ((120, 2),))
            except OCRFailure:
                name = None
        rows=[r for r in components if .75*w<=r[2]<=1.05*w and .45*h<=r[3]<=1.4*h
              and x-w*.05<=r[0] and r[0]+r[2]<=x+w*1.18
              and y+h<r[1]<y+h*7 and .015<r[4]/(r[2]*r[3])<.35]
        result={'_warnings':[]}
        if name:result['username']=name
        else:result['_warnings'].append('Could not confidently read Player Stats username; Discord identity retained.')
        conflicts=set()
        for rx,ry,rw,rh,_ in sorted(rows,key=lambda r:r[1]):
            boxes=[r for r in components if .12*rw<=r[2]<=.42*rw and .3*rh<=r[3]<rh
                   and rx+rw*.55<r[0] and r[0]+r[2]<rx+rw
                   and ry<r[1] and r[1]+r[3]<ry+rh]
            try:
                if not boxes:continue # Tabs and clipped row borders are not complete value rows.
                vx,vy,vw,vh,_=max(boxes,key=lambda r:r[4])
                label_image=image.crop((rx+int(rw*.18),ry+int(rh*.1),vx-4,ry+rh-int(rh*.1)))
                key=agree(label_image,category,'visible Player Stats label',min_conf=0)
                value_image=image.crop((vx+int(vw*.06),vy+int(vh*.1),vx+vw-int(vw*.06),vy+vh-int(vh*.1)))
                parser=playtime_seconds if key=='playtime' else lambda text,k=key:number(text,k=='money')
                value=agree_money(value_image) if key=='money' else agree(
                    value_image,parser,ALIASES[key][0],
                    fallback_passes=((75,2),(80,2),(95,1),(105,1)) if key=='playtime' else ())
                if key in result and result[key]!=value:
                    result.pop(key,None);conflicts.add(key)
                    raise OCRFailure('Conflicting visible '+key+' rows')
                if key not in conflicts:result[key]=value
            except OCRFailure as error:
                result['_warnings'].append(str(error))
        if not name and not any(key in result for key in ALIASES):
            raise OCRFailure('Could not confidently read any Player Stats values')
        if not result['_warnings']:result.pop('_warnings')
        results.append(result)
    if len(results)>1:raise AmbiguousPanel('More than one Player Stats panel found; crop to one player')
    return results[0] if results else None
