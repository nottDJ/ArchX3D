"""
ArchX3D — What drafters around the world call their layers
==========================================================
Building words in the major drafting languages, and the matching that keeps
them from being read into names that mean something else.

A layer called ``PUERTAS``, ``ДВЕРИ`` or ``门窗`` classifies its contents just as
deliberately as ``A-DOOR`` does. Read as unknown it costs the drawing its doors,
or worse: with no wall layer recognised, every line on the sheet is a candidate
wall. So the words are read, under rules that stop them from matching by accident:

* **Whole words.** A Latin-script word matches a whole token of the name, never
  a part of one: ``PORTA`` is a door and ``PORTABLE`` is not. A Germanic
  compound ends in the thing it names (``INNENWAND``, ``BINNENMUUR``), so those
  words may also end a token. Slavic stems may start one (``СТЕНЫ``, ``СТЕН``).
* **Scripts without spaces** are matched anywhere in the name, longest word
  first, because ``外墙填充`` is one run of characters.
* **Accents are folded** on both sides, since the same office writes ``FENÊTRE``
  and ``FENETRE``. A few words are something else without their accent, such as
  ``TÜR`` in ``ARCHITEKTUR``, and are matched only as written.
* **A word that is also an English word** (Dutch ``TRAP``, Italian ``SCALE``)
  counts only on a drawing whose other layers speak that language.

Names that mention two things are settled the way the English rules settle
them: what describes the drawing before what describes the building, and
openings before walls, because ``COTAS PUERTAS`` holds dimensions and
``VANOS EN MUROS`` holds openings. A section mark comes last of all: ``MUROS EN
CORTE`` are the walls that are cut, which is every wall on a plan.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

# ---------------------------------------------------------------------------
# The words
# ---------------------------------------------------------------------------
# Each entry is a space-separated list. A word may carry marks:
#   ~word   may also end a longer word (Germanic compounds)
#   word*   may also begin a longer word (Slavic and Turkish endings)
#   !word   only with its accents, as written
#   ?word   only on a drawing whose other layers are in this language
# Words in scripts without spaces need no mark; they match anywhere.

_WORDS: Dict[str, Dict[str, str]] = {
    "es": {
        "dimension": "COTA COTAS ACOTADO ACOTADOS ACOTACION ACOTACIONES DIMENSIONES MEDIDAS",
        "annotation": "TEXTO TEXTOS ROTULOS LEYENDA ANOTACION ANOTACIONES SIMBOLOS NOTAS",
        "title_block": "ROTULO CAJETIN MEMBRETE MARGEN FORMATO",
        "grid": "EJE EJES",
        "hatch": "SOMBREADO SOMBREADOS RELLENO RELLENOS ACHURADO ACHURADOS TRAMAS RAYADO",
        "structure_below": "CIMENTACION CIMENTACIONES CIMIENTOS ZAPATAS LOSA LOSAS",
        "structure_above": "VIGA VIGAS CUBIERTA CUBIERTAS TECHO TECHOS TEJADO DINTEL DINTELES FALSOTECHO",
        "window": "VENTANA VENTANAS VENTANAL VENTANALES VIDRIO VIDRIOS CRISTAL CRISTALERIA",
        "door": "PUERTA PUERTAS PORTON PORTONES",
        "opening": "VANO VANOS HUECO HUECOS CARPINTERIA CARPINTERIAS ABERTURA ABERTURAS",
        "fixture": "SANITARIO SANITARIOS FONTANERIA GRIFERIA",
        "furniture": "MOBILIARIO MUEBLE MUEBLES AMUEBLAMIENTO",
        "stair": "ESCALERA ESCALERAS PELDANOS",
        "column": "COLUMNA COLUMNAS PILAR PILARES",
        "electrical": "ELECTRICIDAD ELECTRICO ELECTRICA ILUMINACION LUMINARIAS",
        "landscape": "JARDIN JARDINERIA VEGETACION ARBOL ARBOLES",
        "wall": "MURO MUROS PARED PAREDES TABIQUE TABIQUES TABIQUERIA MAMPOSTERIA ALBANILERIA",
        "section": "CORTE CORTES SECCION SECCIONES",
    },
    "pt": {
        "dimension": "COTA COTAS COTAGEM DIMENSOES",
        "annotation": "TEXTO TEXTOS LEGENDA LEGENDAS ANOTACOES",
        "title_block": "CARIMBO SELO MARGEM",
        "grid": "EIXO EIXOS",
        "hatch": "HACHURA HACHURAS PREENCHIMENTO",
        "structure_below": "FUNDACAO FUNDACOES LAJE LAJES",
        "structure_above": "VIGA VIGAS TELHADO COBERTURA FORRO VERGA VERGAS",
        "window": "JANELA JANELAS VIDRO VIDROS",
        "door": "PORTA PORTAS PORTAO PORTOES",
        "opening": "ESQUADRIA ESQUADRIAS CAIXILHO CAIXILHOS CAIXILHARIA VAO VAOS",
        "fixture": "LOUCA LOUCAS SANITARIOS HIDRAULICA",
        "furniture": "MOBILIARIO MOBILIA MOVEIS",
        "stair": "ESCADA ESCADAS DEGRAUS",
        "column": "PILAR PILARES COLUNA COLUNAS",
        "electrical": "ELETRICA ELETRICO ELETRICIDADE ILUMINACAO",
        "landscape": "PAISAGISMO VEGETACAO ARVORES",
        "wall": "PAREDE PAREDES ALVENARIA ALVENARIAS DIVISORIA DIVISORIAS MURO MUROS",
        "section": "CORTE CORTES",
    },
    "fr": {
        "dimension": "COTE COTES COTATION COTATIONS",
        "annotation": "TEXTE TEXTES LEGENDE LEGENDES ANNOTATIONS",
        "title_block": "CARTOUCHE CARTOUCHES",
        "grid": "AXE AXES TRAME TRAMES ?FILES",
        "hatch": "HACHURE HACHURES REMPLISSAGE",
        "structure_below": "FONDATION FONDATIONS DALLE DALLES",
        "structure_above": "POUTRE POUTRES TOITURE TOIT LINTEAU LINTEAUX PLAFOND PLAFONDS",
        "window": "FENETRE FENETRES VITRAGE VITRAGES VERRE VITRE VITRES BAIE BAIES CROISEE",
        "door": "PORTE PORTES PORTAIL",
        "opening": "MENUISERIE MENUISERIES OUVERTURE OUVERTURES HUISSERIE HUISSERIES",
        "fixture": "SANITAIRE SANITAIRES PLOMBERIE",
        "furniture": "MOBILIER MEUBLE MEUBLES AMEUBLEMENT",
        "stair": "ESCALIER ESCALIERS MARCHES",
        "column": "POTEAU POTEAUX COLONNE COLONNES",
        "electrical": "ELECTRICITE ELECTRIQUE ECLAIRAGE",
        "landscape": "JARDIN VEGETATION ARBRE ARBRES",
        "wall": "MUR MURS CLOISON CLOISONS CLOISONNEMENT MACONNERIE REFEND REFENDS",
        "section": "COUPE COUPES",
    },
    "it": {
        "dimension": "QUOTA QUOTE QUOTATURA QUOTATURE",
        "annotation": "TESTO TESTI SCRITTE LEGENDA",
        "title_block": "CARTIGLIO SQUADRATURA",
        "grid": "ASSI",
        "hatch": "RETINO RETINI TRATTEGGIO CAMPITURA CAMPITURE",
        "structure_below": "FONDAZIONE FONDAZIONI SOLAIO SOLAI",
        "structure_above": "TRAVE TRAVI TETTO COPERTURA ARCHITRAVE ARCHITRAVI CONTROSOFFITTO",
        "window": "FINESTRA FINESTRE VETRO VETRI VETRATA VETRATE",
        "door": "PORTA PORTE PORTONE PORTONI",
        "opening": "INFISSO INFISSI SERRAMENTO SERRAMENTI APERTURE BUCATURE",
        "fixture": "SANITARI IDRAULICA",
        "furniture": "ARREDO ARREDI ARREDAMENTO MOBILI",
        "stair": "SCALA ?SCALE GRADINI",
        "column": "PILASTRO PILASTRI COLONNA COLONNE",
        "electrical": "ELETTRICO IMPIANTO ILLUMINAZIONE",
        "landscape": "GIARDINO ALBERI",
        "wall": "MURO MURI MURATURA MURATURE PARETE PARETI TRAMEZZO TRAMEZZI TRAMEZZE TAMPONAMENTO",
        "section": "SEZIONE SEZIONI",
    },
    "de": {
        "dimension": "~BEMASSUNG ~BEMASSUNGEN BEMASZUNG MASSKETTE MASSKETTEN VERMASSUNG",
        "annotation": "~BESCHRIFTUNG ~BESCHRIFTUNGEN TEXTE RAUMTEXT RAUMSTEMPEL LEGENDE NOTIZEN",
        "title_block": "PLANKOPF SCHRIFTFELD PLANRAHMEN",
        "grid": "ACHSE ~ACHSEN ~RASTER",
        "hatch": "~SCHRAFFUR ~SCHRAFFUREN",
        "structure_below": "~FUNDAMENT ~FUNDAMENTE BODENPLATTE",
        "structure_above": "~TRAEGER !~TRÄGER UNTERZUG UNTERZUEGE UNTERZUGE ~DACH STURZ ~DECKE ~DECKEN",
        "window": "~FENSTER ~VERGLASUNG VERGLASUNGEN",
        "door": "!~TÜR !~TÜREN ~TUER ~TUEREN TUREN GARAGENTOR ROLLTOR SEKTIONALTOR ?TUR ?TOR",
        "opening": "~OEFFNUNG ~OEFFNUNGEN !~ÖFFNUNG !~ÖFFNUNGEN",
        "fixture": "SANITAR SANITAER SANITAROBJEKTE",
        "furniture": "~MOEBEL !~MÖBEL MOBEL MOEBLIERUNG MOBLIERUNG EINRICHTUNG AUSSTATTUNG",
        "stair": "~TREPPE ~TREPPEN",
        "column": "~STUETZE ~STUETZEN !~STÜTZE !~STÜTZEN STUTZEN PFEILER",
        "electrical": "ELEKTRO BELEUCHTUNG",
        "landscape": "GARTEN BEPFLANZUNG",
        "wall": "~WAND ~WAENDE ~WANDE ~MAUER ~MAUERN ~MAUERWERK",
        "section": "SCHNITT SCHNITTE",
    },
    "nl": {
        "dimension": "~MAATVOERING MAATLIJNEN MATEN",
        "annotation": "TEKST TEKSTEN RUIMTENAMEN",
        "title_block": "KADER TITELHOEK",
        "grid": "STRAMIEN STRAMIENEN ASLIJNEN",
        "hatch": "ARCERING ARCERINGEN",
        "structure_below": "~FUNDERING ~VLOER ~VLOEREN",
        "structure_above": "~BALK ~BALKEN ~DAK LATEI LATEIEN ~PLAFOND",
        "window": "~RAAM ~RAMEN ~BEGLAZING ?GLAS",
        "door": "~DEUR ~DEUREN",
        "opening": "~KOZIJN ~KOZIJNEN SPARING SPARINGEN",
        "fixture": "SANITAIR",
        "furniture": "MEUBILAIR MEUBELS INRICHTING",
        "stair": "?TRAP TRAPPEN TRAPPENHUIS",
        "column": "KOLOM KOLOMMEN",
        "electrical": "ELEKTRA VERLICHTING",
        "landscape": "TUIN BEPLANTING",
        "wall": "~MUUR ~MUREN ~WAND ~WANDEN METSELWERK",
        "section": "DOORSNEDE DOORSNEDES",
    },
    "pl": {
        "dimension": "WYMIAR WYMIARY WYMIAROWANIE",
        "annotation": "TEKSTY OPIS OPISY NAPISY",
        "title_block": "TABELKA RAMKA",
        "grid": "OSIE !OŚ",
        "hatch": "KRESKOWANIE KRESKOWANIA",
        "structure_below": "FUNDAMENT FUNDAMENTY STROP STROPY",
        "structure_above": "BELKA BELKI DACH NADPROZE NADPROZA SUFIT",
        "window": "OKNO OKNA OKIEN SZYBA SZYBY",
        "door": "DRZWI",
        "opening": "STOLARKA OTWOR OTWORY",
        "fixture": "SANITARIATY ARMATURA",
        "furniture": "MEBLE WYPOSAZENIE",
        "stair": "SCHODY",
        "column": "SLUP SLUPY",
        "electrical": "ELEKTRYKA OSWIETLENIE",
        "landscape": "ZIELEN DRZEWA",
        "wall": "SCIANA SCIANY SCIANKA SCIANKI MURY",
        "section": "PRZEKROJ PRZEKROJE",
    },
    "tr": {
        "dimension": "OLCU OLCULER OLCULENDIRME",
        "annotation": "YAZI YAZILAR METIN METINLER",
        "title_block": "ANTET PAFTA CERCEVE",
        "grid": "AKS AKSLAR",
        "hatch": "TARAMA TARAMALAR",
        "structure_below": "TEMEL DOSEME",
        "structure_above": "KIRIS KIRISLER CATI TAVAN LENTO",
        "window": "PENCERE PENCERELER ?CAM ?CAMLAR",
        "door": "KAPI KAPILAR",
        "opening": "DOGRAMA DOGRAMALAR",
        "fixture": "VITRIFIYE TESISAT",
        "furniture": "MOBILYA MOBILYALAR TEFRIS",
        "stair": "MERDIVEN MERDIVENLER",
        "column": "KOLON KOLONLAR",
        "electrical": "ELEKTRIK AYDINLATMA",
        "landscape": "PEYZAJ BITKI AGAC",
        "wall": "DUVAR* TUGLA",
        "section": "KESIT KESITLER",
    },
    "ru": {     # and Ukrainian, and both in Latin letters
        "dimension": "РАЗМЕР* РОЗМІР* RAZMER RAZMERY",
        "annotation": "ТЕКСТ* НАДПИС* ПОДПИС* ЭКСПЛИКАЦИЯ TEKST NADPISI",
        "title_block": "ШТАМП РАМКА ФОРМАТ SHTAMP",
        "grid": "ОСИ ОСЬ ОСІ ?OSI",
        "hatch": "ШТРИХ* SHTRIHOVKA",
        "structure_below": "ФУНДАМЕНТ* ПЛИТА ПЛИТЫ ПЕРЕКРЫТ*",
        "structure_above": "БАЛК* КРОВЛ* КРЫШ* ПЕРЕМЫЧК* ПОТОЛ*",
        "window": "ОКН* ОКОН* ВІКН* ОСТЕКЛЕН* ВИТРАЖ* OKNA OKNO",
        "door": "ДВЕР* ВОРОТА DVERI DVER",
        "opening": "ПРОЕМ* ПРОЄМ* ПРОРІЗ* PROEM PROEMY",
        "fixture": "САНТЕХ* САНУЗ* SANTEHNIKA",
        "furniture": "МЕБЕЛ* МЕБЛІ МЕБЛІВ* ОБОРУДОВАН* MEBEL",
        "stair": "ЛЕСТНИЦ* СХОДИ LESTNICA LESTNICY",
        "column": "КОЛОНН* КОЛОНИ KOLONNA KOLONNY",
        "electrical": "ЭЛЕКТР* ОСВЕЩЕН* ЕЛЕКТР*",
        "landscape": "ОЗЕЛЕН* ДЕРЕВЬЯ",
        "wall": "СТЕН* СТІН* ПЕРЕГОРОД* КИРПИЧ* КЛАДКА STENA STENY STENI PEREGORODKI",
        "section": "РАЗРЕЗ* СЕЧЕН* РОЗРІЗ*",
    },
    "ar": {
        "dimension": "أبعاد ابعاد قياسات",
        "annotation": "نص نصوص كتابة كتابات",
        "title_block": "إطار",
        "grid": "محاور محور",
        "hatch": "تهشير",
        "structure_below": "أساسات أساس بلاطة",
        "structure_above": "سقف أسقف كمرة كمرات جسور",
        "window": "نافذة نوافذ شباك شبابيك زجاج",
        "door": "باب أبواب ابواب",
        "opening": "فتحة فتحات",
        "fixture": "صحي صحية",
        "furniture": "أثاث اثاث فرش",
        "stair": "درج سلم سلالم أدراج",
        "column": "عمود أعمدة اعمدة",
        "electrical": "كهرباء إنارة",
        "wall": "جدار جدران حائط حوائط حيطان",
        "section": "قطاع مقطع",
    },
    "hi": {
        "dimension": "NAAP माप",
        "window": "KHIDKI KHIDKIYAN KHIRKI खिड़की",
        "door": "DARWAZA DARWAZE DARVAZA DARWAJA दरवाज़ा दरवाजा दरवाज़े",
        "stair": "SEEDHI SEEDHIYAN SIDHI सीढ़ी",
        "column": "KHAMBA KHAMBE खंभा स्तंभ",
        "wall": "DEEWAR DEEWAL DIWAR DIWAL DIVAR DEEWAREIN दीवार",
        "structure_above": "CHHAT छत",
        "furniture": "फर्नीचर",
    },
    "zh": {
        "dimension": "标注 標註 尺寸 尺寸线",
        "annotation": "文字 文字标注 文字標註 注释 說明 说明 门窗表 门窗编号 門窗編號 编号 編號 房间名 房間名 图例 符号 索引 标高",
        "title_block": "图框 圖框 图签 图纸 标题栏",
        "grid": "轴线 軸線 轴网 轴号 轴 軸",
        "hatch": "填充 图案",
        "structure_below": "基础 基礎 楼板 樓板",
        "structure_above": "梁 屋顶 屋頂 屋面 吊顶 天花 天棚 过梁",
        "window": "窗 玻璃 幕墙 幕牆",
        "door": "门 門",
        "opening": "门窗 門窗 洞口 洞 开洞 門窓",
        "fixture": "洁具 潔具 卫生洁具 卫浴 给排水",
        "furniture": "家具 傢俱 家私 设备 設備 橱柜",
        "stair": "楼梯 樓梯 梯段 踏步 扶手 栏杆",
        "column": "柱 柱子",
        "electrical": "电气 灯具 照明 插座",
        "landscape": "绿化 景观 植物",
        "wall": "墙 牆 墙体 墙线 隔断 砌体",
        "section": "剖切 剖面 剖面线",
    },
    "ja": {
        "dimension": "寸法",
        "annotation": "文字 注記 室名 記号",
        "title_block": "図枠 図面枠",
        "grid": "通り芯 通芯 基準線 壁芯 芯線",
        "hatch": "ハッチ ハッチング",
        "structure_below": "基礎 床スラブ スラブ",
        "structure_above": "梁 屋根 天井",
        "window": "窓 サッシ ガラス",
        "door": "扉 ドア 戸 引戸",
        "opening": "建具 開口 開口部",
        "fixture": "衛生器具 衛生",
        "furniture": "家具 什器",
        "stair": "階段",
        "column": "柱",
        "electrical": "電気 照明",
        "landscape": "植栽 外構",
        "wall": "壁 間仕切 間仕切り 躯体",
        "section": "断面線",
    },
    "ko": {
        "dimension": "치수",
        "annotation": "문자 텍스트 글자 주석 실명",
        "title_block": "도곽 표제란",
        "grid": "중심선 그리드 축선",
        "hatch": "해치",
        "structure_below": "기초 바닥 슬라브",
        "structure_above": "지붕 천장 천정",
        "window": "창문 창 유리",
        "door": "문 도어 출입문 현관문 방문",
        "opening": "창호 개구부",
        "fixture": "위생기구 위생",
        "furniture": "가구",
        "stair": "계단",
        "column": "기둥",
        "electrical": "전기 조명",
        "landscape": "조경",
        "wall": "벽 벽체 조적 칸막이",
        "section": "단면선",
    },
    "id": {     # and Malay
        "dimension": "DIMENSI UKURAN",
        "annotation": "TEKS TULISAN KETERANGAN",
        "title_block": "KOP ETIKET",
        "hatch": "ARSIR ARSIRAN",
        "structure_below": "PONDASI ?PLAT",
        "structure_above": "BALOK ATAP PLAFON PLAFOND",
        "window": "JENDELA TINGKAP KACA",
        "door": "PINTU",
        "opening": "KUSEN BUKAAN",
        "fixture": "SANITER",
        "furniture": "PERABOT PERABOTAN FURNITUR MEBEL",
        "stair": "TANGGA",
        "column": "KOLOM TIANG",
        "electrical": "LISTRIK LAMPU",
        "landscape": "TAMAN POHON",
        "wall": "DINDING TEMBOK",
        "section": "POTONGAN",
    },
    "vi": {
        "dimension": "KICH+THUOC DIM+TEXT",
        "annotation": "GHI+CHU CHU+THICH !CHỮ",
        "title_block": "KHUNG+TEN",
        "grid": "TRUC",
        "structure_below": "!MÓNG !SÀN",
        "structure_above": "!DẦM !MÁI !TRẦN",
        "window": "CUA+SO !KÍNH",
        "door": "CUA+DI CUA+CHINH",
        "opening": "!CỬA ?CUA",
        "furniture": "NOI+THAT",
        "stair": "CAU+THANG",
        "column": "!CỘT ?COT",
        "wall": "TUONG VACH",
        "section": "MAT+CAT",
    },
    "nordic": {
        "dimension": "MATTSATTNING !MÅL",
        "window": "~FONSTER ~VINDUE ~VINDUER ~VINDU ~VINDUER",
        "door": "~DORR ~DORRAR !~DØR !~DØRE !~DØRER",
        "stair": "~TRAPPA ~TRAPPOR ~TRAPPE ~TRAPPER",
        "furniture": "MOBLER MOBLERING",
        "wall": "~VAGG ~VAGGAR ~VAEG ~VAEGGE ~VEGG ~VEGGER INNERVAGG",
    },
    "cs": {     # and Slovak
        "dimension": "KOTY KOTOVANI KOTA",
        "window": "OKNA OKNO",
        "door": "DVERE",
        "stair": "SCHODISTE SCHODISKO",
        "furniture": "NABYTEK NABYTOK",
        "wall": "STENA STENY ZDI ZDIVO PRICKY",
    },
}

#: Things drawn as blocks, for block names only. Named after what they are
#: rather than what they are for, so they say nothing as layer names.
_OBJECTS: Dict[str, str] = {
    "fixture": "INODORO LAVABO DUCHA BANERA LAVAMANOS FREGADERO RETRETE BIDE EVIER DOUCHE BAIGNOIRE "
               "LAVANDINO DOCCIA VASCA CHUVEIRO BANHEIRA ~WASCHBECKEN ~DUSCHE ~BADEWANNE ~SPULE "
               "WASTAFEL УНИТАЗ РАКОВИНА ВАННА ДУШ УМЫВАЛЬНИК KLOZET LAVABOLAR "
               "马桶 坐便 洗手盆 洗脸盆 浴缸 淋浴 水槽 小便 便器 洗面 浴槽 변기 세면대 욕조",
    "casework": "NEVERA ARMARIO REFRIGERATEUR ARMOIRE PLACARD FRIGORIFERO GELADEIRA ~SCHRANK ~KASTEN "
                "ШКАФ ХОЛОДИЛЬНИК BUZDOLABI DOLAP 冰箱 衣柜 橱柜 洗衣机 冷蔵庫 냉장고",
    "furniture": "CAMA MESA SILLA SILLON CHAISE FAUTEUIL CANAPE LETTO TAVOLO SEDIA DIVANO CADEIRA "
                 "~BETT ~TISCH ~STUHL ~TAFEL ~STOEL КРОВАТЬ СТОЛ СТУЛ ДИВАН КРЕСЛО YATAK MASA "
                 "SANDALYE KOLTUK 床 桌 椅 沙发 ベッド テーブル ソファ 침대 식탁 소파 의자",
}

#: Which reading wins when a name holds more than one, first to last.
_PRECEDENCE = (
    "title_block", "dimension", "annotation", "hatch", "grid",
    "structure_below", "structure_above", "opening", "window", "door",
    "fixture", "furniture", "stair", "electrical", "landscape",
    "wall", "column", "section",
)


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

_LETTERS = {"Ł": "L", "Đ": "D", "Ø": "O", "Æ": "AE", "Œ": "OE", "Þ": "TH"}
#: Scripts matched anywhere in a name: written without spaces between words, or
#: (Devanagari) with vowel signs that no letter class covers.
_UNSPACED = re.compile(r"[\u0900-\u097f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]")
#: The parts of a name: runs of letters, broken at a change from small to capital.
_RUNS = re.compile(r"[^\W\d_]+")
_CAMEL = re.compile(r"(?<=[a-zà-öø-ÿа-я])(?=[A-ZÀ-ÖØ-ÞА-Я])")
#: The Arabic article, which is written joined to its word.
_ARTICLE = re.compile(r"^ال(?=\w{3,})")


def fold(text: str) -> str:
    """Capitals without accents, the form both sides are compared in.

    >>> fold('Fenêtre'), fold('ściana'), fold('kapı')
    ('FENETRE', 'SCIANA', 'KAPI')
    """
    up = unicodedata.normalize("NFKC", text or "").upper()
    flat = "".join(c for c in unicodedata.normalize("NFKD", up)
                   if unicodedata.category(c) != "Mn")
    return unicodedata.normalize("NFC", "".join(_LETTERS.get(c, c) for c in flat))


@dataclass(frozen=True)
class _Word:
    parts: Tuple[str, ...]        # the word, or words that must all be present
    concept: str
    language: str
    ends: bool = False            # may end a longer token
    starts: bool = False          # may begin one
    accented: bool = False        # compared as written, accents and all
    doubtful: bool = False        # also an English word
    unspaced: bool = False


def _compile(text: str, concept: str, language: str) -> List[_Word]:
    out = []
    for raw in text.split():
        accented, doubtful, ends = False, False, False
        while raw[0] in "!?~":
            accented |= raw[0] == "!"
            doubtful |= raw[0] == "?"
            ends |= raw[0] == "~"
            raw = raw[1:]
        starts = raw.endswith("*")
        raw = raw.rstrip("*")
        form = (lambda s: unicodedata.normalize("NFC", s.upper())) if accented else fold
        out.append(_Word(tuple(form(p) for p in raw.split("+")), concept, language,
                         ends, starts, accented, doubtful, bool(_UNSPACED.search(raw))))
    return out


_VOCABULARY: List[_Word] = [w for lang, table in _WORDS.items()
                            for concept, text in table.items()
                            for w in _compile(text, concept, lang)]
_OBJECT_WORDS: List[_Word] = [w for concept, text in _OBJECTS.items()
                              for w in _compile(text, concept, "*")]


def _matches(word: _Word, folded: str, tokens: Set[str], written: Set[str]) -> bool:
    if word.unspaced:
        return word.parts[0] in folded
    pool = written if word.accented else tokens
    for part in word.parts:
        if part in pool:
            continue
        if word.ends and any(t.endswith(part) for t in pool):
            continue
        if word.starts and any(t.startswith(part) for t in pool):
            continue
        return False
    return True


def _hits(name: str, words: Iterable[_Word]) -> List[_Word]:
    text = _CAMEL.sub(" ", unicodedata.normalize("NFC", name or ""))
    folded = fold(text)
    if not folded.strip():
        return []
    tokens = {_ARTICLE.sub("", t) for t in _RUNS.findall(folded)}
    written = set(_RUNS.findall(unicodedata.normalize("NFC", text.upper())))
    found = [w for w in words if _matches(w, folded, tokens, written)]
    # Inside a run of characters the longer word is the one meant: the window
    # in 门窗 is half of "doors and windows", the wall in 幕墙 half of "glazing".
    spelled = [w.parts[0] for w in found if w.unspaced]
    # Likewise a word that is half of a two-word name: a "cửa" with "sổ".
    halves = {p for w in found if len(w.parts) > 1 for p in w.parts}
    return [w for w in found if not (
        w.unspaced and any(w.parts[0] != s and w.parts[0] in s
                           and _only_within(w.parts[0], s, folded) for s in spelled)
        or len(w.parts) == 1 and fold(w.parts[0]) in halves)]


def _only_within(short: str, long_: str, text: str) -> bool:
    return short not in text.replace(long_, " ")


@lru_cache(maxsize=4096)
def _name_languages(name: str) -> FrozenSet[str]:
    return frozenset(w.language for w in _hits(name, _VOCABULARY) if not w.doubtful)


def languages(names: Iterable[str]) -> FrozenSet[str]:
    """The languages a drawing's layer names are written in, from sure words only."""
    out: Set[str] = set()
    for n in names:
        out |= _name_languages(n)
    return frozenset(out)


@lru_cache(maxsize=8192)
def lookup(name: str, spoken: FrozenSet[str] = frozenset(),
           objects: bool = False) -> Optional[Tuple[str, str]]:
    """What a layer or block name says it holds: ``(concept, word)``, or ``None``.

    ``spoken`` are the drawing's languages, from :func:`languages`; words that
    also exist in English are read only in those. ``objects`` adds the names of
    things drawn as blocks.

    >>> lookup('PUERTAS_INT')
    ('door', 'PUERTAS')
    >>> lookup('Innenwände')
    ('wall', 'WANDE')
    >>> lookup('PORTABLE') is None
    True
    """
    found = [w for w in _hits(name, _VOCABULARY)
             if not w.doubtful or w.language in spoken]
    if objects:
        found += _hits(name, _OBJECT_WORDS)
    if not found:
        return None
    rank = {c: i for i, c in enumerate(_PRECEDENCE)}
    spoken_of = {w.concept for w in found}
    if {"door", "window"} <= spoken_of and min(rank[c] for c in spoken_of) >= rank["opening"]:
        # One layer for both: which is which is for the drawing to say.
        return "opening", " ".join(sorted(w.parts[0] for w in found
                                          if w.concept in ("door", "window")))
    best = min(found, key=lambda w: (rank.get(w.concept, 0), -sum(map(len, w.parts)), w.parts))
    return best.concept, " ".join(best.parts)
