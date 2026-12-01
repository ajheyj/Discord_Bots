"""Whole-image stat-label search; no fixed screenshot/panel coordinates."""
from collections import defaultdict
from functools import lru_cache
import unicodedata
from difflib import SequenceMatcher
import re
import cv2
import numpy as np
import pytesseract
from PIL import Image,ImageOps
from ocr import OCRFailure,AmbiguousPanel,number,playtime_seconds
from player_panel import ALIASES,readings,money_readings

SCAN_ALIASES={**ALIASES,'coins':ALIASES['coins']+('Grade Coins',),
              'shiny':ALIASES['shiny']+('Shiny Cards',)}


# Includes observed island wording and candidate translations for rows not yet seen.
LOCALIZED_LABELS = {
    'packs': ('Packs ouverts', 'Packs geöffnet', 'Открытые наборы', 'تم فتح الحزم', 'Packs abiertos', 'Paquetes abiertos', 'Paket Dibuka', 'パックを開封', '개봉한 팩', 'Otworzone pakiety', 'Pacotes Abertos', 'จำนวนแพ็กที่เปิด', '已開啟組合包', '卡包已打开', 'Pacchetti aperti'),
    'money': ('Dollars gagnés', 'Verdientes Geld', 'Полученные деньги', 'الأموال المكتسبة', 'Dinero obtenido', 'Uang Diperoleh', '獲得した資金', '벌어들인 돈', 'Zdobyte pieniądze', 'Dinheiro Ganho', 'เงินที่ได้รับ', '已賺金錢', '已获得金钱', 'Soldi guadagnati'),
    'coins': ('Pièces de note obtenues', 'Note-Münzen eingesammelt', 'Собрано монет курса', 'تم جمع عملات الفئة', 'Monedas de clase obtenidas', 'Monedas de calificación obtenidas', 'Koin Level yang Terkumpul', 'グレードコインを収集した', '수집한 등급 코인', 'Zebrane monety oceny', 'Moedas de Grade Coletadas', 'จำนวนเหรียญคะแนนที่เก็บได้', '已收集分級硬幣', '等级硬币已收集', 'Monete Grade raccolte'),
    'shiny': ('Cartes brillantes obtenues', 'Glitzernde Karten eingesammelt', 'Собрано блестящих карт', 'تم جمع البطاقات اللامعة', 'Cartas brillantes conseguidas', 'Cartas brillantes obtenidas', 'Kartu Berkilau Terkumpul', 'シャイニーカードを収集した', '수집한 빛나는 카드', 'Zebrane błyszczące karty', 'Cartas Brilhantes Coletadas', 'การ์ดแวววับที่สะสมได้', '已收集閃亮卡牌', '闪光卡牌已收集', 'Carte brillanti raccolte'),
    'playtime': ('Temps de jeu total', 'Spieldauer insgesamt', 'Всего времени в игре', 'إجمالي وقت اللعب', 'Tiempo de juego total', 'Total Durasi Permainan', '合計プレイ時間', '총 플레이 시간', 'Czas gry', 'Tempo Total de Jogo', 'เวลาเล่นทั้งหมด', '總遊玩時間', '总游戏时间', 'Tempo di gioco totale'),
}
SCAN_ALIASES = {key: aliases + LOCALIZED_LABELS[key] for key, aliases in SCAN_ALIASES.items()}


def clean(text):
    normalized = unicodedata.normalize('NFKD', text.casefold())
    return ''.join(c for c in normalized if c.isalpha())


@lru_cache(maxsize=1)
def installed_label_models():
    return tuple(lang for lang in pytesseract.get_languages() if lang in ('fra', 'deu', 'rus', 'ara', 'spa', 'ind', 'ita', 'jpn', 'kor', 'pol', 'por', 'tha', 'chi_tra', 'chi_sim'))


def parse_count(text):
    # Counts are integral. A period or space is allowed only as a true grouping separator.
    text = text.strip()
    if re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{3})+', text):
        text = text.replace('.', '')
    if re.fullmatch(r'[0-9]{1,3}(?:\s+[0-9]{3})+', text):
        text = ''.join(text.split())
    if not re.fullmatch(r'[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+', text):
        raise OCRFailure('Invalid whole count')
    return number(text)


def labels_in(data, *, right_to_left=False, unspaced=False):
    groups=defaultdict(list)
    for i,text in enumerate(data['text']):
        if text.strip():groups[data['block_num'][i],data['par_num'][i],data['line_num'][i]].append(i)
    found=[]
    for indices in groups.values():
        indices.sort(key=lambda i:data['left'][i], reverse=right_to_left)
        for start in range(len(indices)):
            for count in range(1, 25) if unspaced else range(2, 6):
                ids=indices[start:start+count]
                if len(ids)!=count:continue
                text=' '.join(data['text'][i] for i in ids)
                if any(float(data['conf'][i])<65 for i in ids):continue
                matches=sorted((SequenceMatcher(None,clean(text),clean(alias)).ratio(),key)
                               for key,aliases in SCAN_ALIASES.items() for alias in aliases)
                score,key=matches[-1]
                if score<.9:continue
                first=clean(data['text'][ids[0]])
                if not unspaced and (not first or not any(SequenceMatcher(None,first,clean(alias.split()[0])).ratio()>=.8 for alias in SCAN_ALIASES[key])):continue
                x=min(data['left'][i] for i in ids);y=min(data['top'][i] for i in ids)
                right=max(data['left'][i]+data['width'][i] for i in ids)
                bottom=max(data['top'][i]+data['height'][i] for i in ids)
                if not any(key==k and abs(y-by)<10 for k,_,by,_,_ in found):found.append((key,x,y,right,bottom))
    return found


def value_boxes(image):
    hsv=cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2HSV);boxes=[]
    for floor in (90,140,180,220):
        _,_,stats,_=cv2.connectedComponentsWithStats(cv2.inRange(hsv,(90,60,floor),(140,255,255)))
        for x,y,w,h,area in stats[1:]:
            if w<50 or h<20 or not 1.3<w/h<8 or area/(w*h)<.06:continue
            box=tuple(map(int,(x,y,w,h)))
            if not any(abs(x-a)<8 and abs(y-b)<8 and abs(w-c)<15 and abs(h-d)<15 for a,b,c,d in boxes):boxes.append(box)
    return boxes


def neutral_readings(image):
    gray=np.asarray(ImageOps.autocontrast(ImageOps.grayscale(image)))
    for threshold in (None,150):
        if threshold is None:_,mask=cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
        else:mask=255-cv2.inRange(gray,threshold,255)
        mask=cv2.copyMakeBorder(mask,10,10,10,10,cv2.BORDER_CONSTANT,value=255)
        for scale in (2,3):
            scaled=cv2.resize(mask,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
            data=pytesseract.image_to_data(scaled,config='--psm 7',output_type=pytesseract.Output.DICT,timeout=20)
            ids=[i for i,text in enumerate(data['text']) if text.strip()]
            if ids and min(float(data['conf'][i]) for i in ids)>=65:
                yield ' '.join(data['text'][i].strip() for i in ids)


def foreground_crop(image):
    """Remove colored value-box borders without changing characters."""
    rgb=np.asarray(image.convert('RGB'))
    mask=cv2.inRange(rgb,(175,175,175),(255,255,255))
    _,_,stats,_=cv2.connectedComponentsWithStats(mask)
    parts=[r for r in stats[1:] if r[4]>30 and r[2]>3 and r[3]>max(8,image.height*.12)
           and r[2]<image.width*.9]
    if not parts:return image
    x=min(r[0] for r in parts);y=min(r[1] for r in parts)
    right=max(r[0]+r[2] for r in parts);bottom=max(r[1]+r[3] for r in parts)
    return image.crop((max(0,x-6),max(0,y-6),min(image.width,right+6),min(image.height,bottom+6)))


def read_value(image,key):
    parse = {'playtime': playtime_seconds, 'money': lambda text: number(text, True)}.get(key, parse_count)
    foreground = foreground_crop(image)
    accepted=[]
    passes = (readings(foreground), neutral_readings(foreground))
    if key == 'money' and foreground.size != image.size:
        # A tight foreground crop can lose the decimal point or currency suffix.
        passes += (readings(image), money_readings(image))
    for texts in passes:
        for text in texts:
            try:accepted.append(parse(text))
            except OCRFailure:pass
        if len(set(accepted))>1:raise OCRFailure('Conflicting whole-image '+key+' readings')
        if len(accepted)>=2:return accepted[0]
    if key=='money':
        for text in money_readings(foreground):
            try:accepted.append(parse(text))
            except OCRFailure:pass
    if len(accepted)<2 or len(set(accepted))!=1:raise OCRFailure('Could not confidently read '+ALIASES[key][0])
    return accepted[0]


def straighten_monitor_photo(image):
    """Estimate screen tilt from long, nearly horizontal edges."""
    rgb = np.asarray(image)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 60, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, 70,
                           minLineLength=int(image.width * .23), maxLineGap=25)
    if lines is None:
        return None
    slopes = []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        dx, dy = int(x2) - int(x1), int(y2) - int(y1)
        if abs(dx) > 4 * abs(dy):
            slopes.append((abs(dx), np.degrees(np.arctan(dy / dx))))
    if len(slopes) < 3:
        return None
    angle = float(np.median([angle for _, angle in sorted(slopes, reverse=True)[:12]]))
    if not .1 <= abs(angle) <= 10:
        return None
    center = (image.width / 2, image.height / 2)
    transform = cv2.getRotationMatrix2D(center, angle, 1)
    return Image.fromarray(cv2.warpAffine(rgb, transform, image.size))


def extract_image_stats(image):
    # Locate labels across the entire image. Two aligned, distinct labels establish a stats cluster.
    variants=[image,ImageOps.autocontrast(ImageOps.grayscale(image))]
    labels=[];text_boxes=[]
    for variant in variants:
        data=pytesseract.image_to_data(variant,config='--psm 11',output_type=pytesseract.Output.DICT,timeout=20)
        for i,text in enumerate(data['text']):
            if re.match(r'^\$?\d',text.strip()):
                x,y,w,h=(int(data[k][i]) for k in ('left','top','width','height'))
                text_boxes.append((max(0,x-6),max(0,y-6),w+12,h+12))
        for row in labels_in(data):
            if not any(row[0]==old[0] and abs(row[2]-old[2])<15 for old in labels):labels.append(row)
    if len({row[0] for row in labels}) < 2:
        for lang in installed_label_models():
            data = pytesseract.image_to_data(variants[1], lang=lang, config='--psm 11',
                output_type=pytesseract.Output.DICT, timeout=20)
            for row in labels_in(data, right_to_left=(lang == 'ara'), unspaced=(lang in ('jpn', 'tha', 'chi_tra', 'chi_sim'))):
                if not any(row[0]==old[0] and abs(row[2]-old[2])<15 for old in labels):
                    labels.append(row)
    clusters=[]
    for anchor in labels:
        cluster=[row for row in labels if abs(row[1]-anchor[1])<=max(40,(anchor[4]-anchor[2])*2)]
        if len({row[0] for row in cluster})>=2 and not any({r[:3] for r in cluster}=={r[:3] for r in c} for c in clusters):clusters.append(cluster)
    from stat_icons import icon_rows
    icons = icon_rows(image) if len({row[0] for row in labels}) < 5 else []
    aligned_icons = []
    for anchor in icons:
        group = [row for row in icons if abs(row[1]-anchor[1]) <= max(20, (anchor[3]-anchor[1])*.4)]
        if len({row[0] for row in group}) >= 2:
            aligned_icons = max(aligned_icons, group, key=len)
    if not clusters and not aligned_icons:return None
    # Distinct simultaneous panels are unsafe to associate to a single account.
    if len(clusters)>1 and any(abs(c[0][1]-clusters[0][0][1])>100 for c in clusters[1:]):
        raise AmbiguousPanel('Multiple stat panels found; submit one player per image')
    labels=max(clusters,key=len) if clusters else []
    blue_boxes = value_boxes(image)
    boxes=blue_boxes+text_boxes;result={};conflicts=set();notes=[]
    # Icon evidence can fill a missing row only in the same column of the same panel.
    occupied = {row[0] for row in labels}
    icon_labels = []
    for row in aligned_icons:
        key, left, top, right, bottom = row
        if key in occupied:
            continue
        if key not in ('money', 'packs') and labels and (right > min(label[1] for label in labels)
                or min(label[1] for label in labels)-right > (right-left)*2
                or any(abs((top+bottom)-(label[2]+label[4])) < bottom-top for label in labels)):
            continue
        icon_labels.append(row)
    labels += icon_labels
    for key,x,y,right,bottom in labels:
        height=bottom-y;cy=(y+bottom)/2
        candidates=[box for box in boxes if box[0]>right and abs(box[1]+box[3]/2-cy)<=max(height*1.6,box[3]*.6)
                    and box[3]>=height*.7 and box[3]<=height*4]
        if (key,x,y,right,bottom) in icon_labels:
            # Require a value box to the right of the row label area, not loose HUD text.
            candidates = [box for box in candidates if box in blue_boxes
                          and box[0]-right > (right-x)*1.5
                          and box[3] <= height*1.8
                          and abs(box[1]+box[3]/2-cy) <= height*.55]
        if not candidates:continue
        if (key,x,y,right,bottom) in icon_labels:
            vx,vy,vw,vh=min(candidates,key=lambda b:(abs(b[1]+b[3]/2-cy), -b[2]))
        else:
            vx,vy,vw,vh=min(candidates,key=lambda b:b[0]-right)
        crop=image.crop((vx+int(vw*.08),vy+int(vh*.12),vx+vw-int(vw*.08),vy+vh-int(vh*.12)))
        try:value=read_value(crop,key)
        except OCRFailure as error:notes.append(str(error));continue
        if key in result and result[key]!=value:
            conflicts.add(key);result.pop(key,None);notes.append('Conflicting whole-image '+key+' rows')
        if key not in conflicts:
            result[key]=value
            if (key,x,y,right,bottom) in icon_labels:
                notes.append('Stat icon fallback used for '+ALIASES[key][0])
    if not result:return None
    if notes:result['_warnings']=list(dict.fromkeys(notes))
    return result
