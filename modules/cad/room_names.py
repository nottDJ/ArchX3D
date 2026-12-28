"""
ArchX3D — What people around the world call their rooms
=======================================================
Room names beyond the American ones in :mod:`modules.cad.text`: the names used
on Indian, British and Gulf plans, and the everyday rooms of a home in the major
drafting languages. A room whose name is not understood keeps its walls but is
typed ``unknown``, which leaves it unfurnished, untiled and unlit, so a plan
lettered ``DORMITORIO`` came out as an empty shell however well it was drawn.

The words here are only asked when the English rules find nothing, so they
cannot change how an English plan reads. They are matched the way layer names are
(:mod:`modules.cad.vocabulary`):

* a Latin-script word is a whole word, accents folded: ``BAD`` is a German
  bathroom and ``BADGE`` is nothing;
* a German or Dutch compound may end in its room: ``GÄSTEZIMMER``, ``SLAAPKAMER``;
* scripts written without spaces are searched anywhere, longest name first.

A word that means different rooms in two languages is left out unless a second
word settles it. ``CAMERA`` is an Italian bedroom and also a camera on a wall.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Dict, List, Tuple

#: Canonical room type (as in ``cad.text``) -> names, separated by ``|``.
_NAMES: Dict[str, str] = {
    "bathroom": (
        "ATT T|ATT TOI|TOI|TLT|C TOI|A TOI|C BATH|POWDER|HAMMAM|"
        "BANO|BANOS|ASEO|ASEOS|SERVICIO HIGIENICO|SSHH|SS HH|SANITARIO|SANITARIOS|"
        "BANHEIRO|BANHO|LAVABO|LAVATORIO|WC|SALLE DE BAIN|SALLE DE BAINS|SDB|SALLE D EAU|"
        "BAGNO|SERVIZI|BAD|BADEZIMMER|GASTE WC|DUSE|DUSCHBAD|BADKAMER|DOUCHE|"
        "LAZIENKA|TOALETA|BANYO|TUVALET|KAMAR MANDI|TOILET|PHONG TAM|NHA VE SINH|"
        "ВАННАЯ|САНУЗЕЛ|С У|ТУАЛЕТ|ДУШЕВАЯ|卫生间|浴室|洗手间|厕所|主卫|公卫|客卫|"
        "トイレ|洗面室|洗面所|浴|便所|욕실|화장실|حمام|دورة مياه|SHAUCHALAYA|SNANGHAR"),
    "kitchen": (
        "KITCH|MODULAR KITCHEN|DRY KITCHEN|WET KITCHEN|COCINA|COZINHA|CUISINE|CUCINA|"
        "KUCHE|KOCHEN|KEUKEN|KUCHNIA|MUTFAK|DAPUR|BEP|PHONG BEP|КУХНЯ|厨房|キッチン|台所|"
        "주방|부엌|مطبخ|RASOI"),
    "dining_room": (
        "DIN|DINNING|COMEDOR|SALA DE JANTAR|SALLE A MANGER|SALA DA PRANZO|PRANZO|"
        "ESSZIMMER|ESSEN|EETKAMER|JADALNIA|YEMEK ODASI|RUANG MAKAN|PHONG AN|СТОЛОВАЯ|"
        "餐厅|ダイニング|食堂|식당|غرفة طعام|غرفة الطعام"),
    "master_bedroom": (
        "MBR|M BR|M B R|MASTER BR|DORMITORIO PRINCIPAL|HABITACION PRINCIPAL|RECAMARA PRINCIPAL|"
        "SUITE MASTER|CHAMBRE PARENTALE|ELTERNSCHLAFZIMMER|主卧|主卧室|主寝室|안방"),
    "bedroom": (
        "BED|BR|B R|SERVANT|SERVANT ROOM|SERVANTS ROOM|MAID|MAID ROOM|MAIDS ROOM|MAID S ROOM|"
        "GUEST|DORMITORIO|DORMITORIOS|DORM|HABITACION|RECAMARA|ALCOBA|CUARTO|QUARTO|"
        "DORMITORIO|SUITE|CHAMBRE|CAMERA DA LETTO|CAMERA MATRIMONIALE|CAMERA SINGOLA|"
        "SCHLAFZIMMER|SCHLAFENERZIMMER|KIND|GASTEZIMMER|SLAAPKAMER|SYPIALNIA|"
        "YATAK ODASI|COCUK ODASI|KAMAR TIDUR|PHONG NGU|СПАЛЬНЯ|ДЕТСКАЯ|卧室|次卧|儿童房|"
        "寝室|洋室|和室|子供部屋|침실|غرفة نوم|غرفة النوم"),
    "living_room": (
        "DRAWING|DRG|DRG ROOM|DRAWING HALL|LIVING HALL|FAMILY|FAMILY LOUNGE|MAJLIS|"
        "HOME THEATRE|HOME THEATER|MEDIA ROOM|TV ROOM|SALA|SALA DE ESTAR|ESTAR|SALON|"
        "SALA ESTAR|LIVING COMEDOR|SEJOUR|SOGGIORNO|SALOTTO|WOHNZIMMER|WOHNEN|WOONKAMER|"
        "SALON|POKOJ DZIENNY|OTURMA ODASI|RUANG TAMU|RUANG KELUARGA|PHONG KHACH|ГОСТИНАЯ|"
        "ЗАЛ|客厅|起居室|リビング|居間|LDK|거실|غرفة معيشة|غرفة المعيشة|صالة|مجلس|BAITHAK"),
    "office": (
        "ESTUDIO|DESPACHO|OFICINA|ESCRITORIO|BUREAU|STUDIO DI LAVORO|UFFICIO|"
        "ARBEITSZIMMER|ARBEITEN|BURO|WERKKAMER|STUDEERKAMER|GABINET|CALISMA ODASI|"
        "RUANG KERJA|PHONG LAM VIEC|КАБИНЕТ|书房|書斎|서재|مكتب"),
    "hallway": (
        "WAITING|COMMON PASSAGE|PASILLO|HALL DE ENTRADA|VESTIBULO|RECIBIDOR|ENTRADA|"
        "ACCESO|DISTRIBUIDOR|CORREDOR|CIRCULACAO|CIRCULACION|COULOIR|ENTREE|DEGAGEMENT|"
        "CORRIDOIO|INGRESSO|DISIMPEGNO|FLUR|DIELE|EINGANG|OVERLOOP|KORYTARZ|"
        "PRZEDPOKOJ|KORIDOR|HOL|ANTRE|HANH LANG|КОРИДОР|ПРИХОЖАЯ|ХОЛЛ|走廊|玄关|玄関|廊下|"
        "ホール|현관|복도|ممر|مدخل"),
    "staircase": (
        "ESCALERA|ESCALERAS|ESCADA|ESCADAS|ESCALIER|ESCALIERS|TREPPE|TREPPENHAUS|"
        "TRAPPENHUIS|KLATKA SCHODOWA|MERDIVEN|TANGGA|CAU THANG|ЛЕСТНИЦА|楼梯|楼梯间|階段|"
        "계단|درج|سلم"),
    "utility": (
        "WASH|WASH AREA|WASHING|UTILITY WASH|DHOBI|LAVADERO|LAVANDERIA|AREA DE SERVICO|"
        "BUANDERIE|LAVANDERIA|HAUSWIRTSCHAFTSRAUM|HWR|WASCHKUCHE|BIJKEUKEN|PRALNIA|"
        "CAMASIR ODASI|ПОСТИРОЧНАЯ|洗衣房|家政间|세탁실|غرفة غسيل"),
    "store": (
        "DRESS|DRESSING|DRESSING ROOM|DRESSER|DRESS ROOM|WARDROBE|WALK IN CLOSET|"
        "VESTIDOR|CLOSET|DESPENSA|TRASTERO|BODEGA|ALMACEN|DEPOSITO|CELLIER|PLACARD|"
        "DRESSING|RANGEMENT|RIPOSTIGLIO|CABINA ARMADIO|DISPENSA|ABSTELLRAUM|ABSTELLKAMMER|"
        "ANKLEIDE|KELLER|BERGING|GARDEROBA|KILER|GUDANG|КЛАДОВАЯ|ГАРДЕРОБ|ГАРДЕРОБНАЯ|"
        "衣帽间|储藏室|収納|納戸|드레스룸|창고|مخزن"),
    "garage": (
        "COCHERA|GARAJE|GARAGEM|ESTACIONAMIENTO|ESTACIONAMENTO|AUTORIMESSA|STELLPLATZ|"
        "GARAZ|GARAJ|GARASI|ГАРАЖ|车库|車庫|차고|مرآب|كراج"),
    "balcony": (
        "SITOUT|SIT OUT|BALCON|BALCONES|TERRAZA|VARANDA|SACADA|TERRACO|TERRASSE|BALCONE|"
        "TERRAZZO|BALKON|TERRAS|TARAS|TERAS|BALKONY|BAN CONG|БАЛКОН|ЛОДЖИЯ|ТЕРРАСА|阳台|"
        "露台|バルコニー|ベランダ|발코니|베란다|شرفة|بلكونة|JARDIN|GIARDINO|GARTEN"),
}

#: Names that are also everyday words on a sheet (``DRAWING NO. 4``, ``WASH
#: BASIN``, ``CUARTO DE MAQUINAS``). They name a room only standing alone, or
#: beside another room name: ``DRAWING / DINING``.
_ALONE = frozenset(
    "DRAWING DRG WASH WASHING FAMILY GUEST WAITING BED BR DIN DRESS DRESSER DORM SUITE SALA "
    "CUARTO DEPOSITO ESTAR ENTRADA ACCESO SERVANT MAID HOL ANTRE".split())

#: Germanic endings that name the room whatever stands before them.
_ENDINGS: Tuple[Tuple[str, str], ...] = (
    ("SCHLAFZIMMER", "bedroom"), ("KINDERZIMMER", "bedroom"), ("SLAAPKAMER", "bedroom"),
    ("WOHNZIMMER", "living_room"), ("WOONKAMER", "living_room"), ("KUCHE", "kitchen"),
    ("KEUKEN", "kitchen"), ("BADEZIMMER", "bathroom"), ("BADKAMER", "bathroom"),
    ("TREPPENHAUS", "staircase"), ("ABSTELLRAUM", "store"), ("TERRASSE", "balcony"),
)

_WORDS = re.compile(r"[^\W\d_]+")


def _fold(text: str) -> str:
    """Upper case, without Latin or Cyrillic accents; other scripts untouched."""
    out: List[str] = []
    for ch in text.upper():
        base = unicodedata.normalize("NFD", ch)
        # Dakuten and hamza carry meaning, and Й is its own letter.
        out.append(base[0] if len(base) > 1 and ord(base[0]) < 0x250 else ch)
    return "".join(out).replace("ß", "SS").replace("Đ", "D").replace("Ł", "L").replace("İ", "I").replace("ı", "I")


def _spaceless(name: str) -> bool:
    """Whether the script runs its words together (Chinese, Japanese, Korean)."""
    return any(0x3040 <= ord(c) <= 0x30FF or 0x3400 <= ord(c) <= 0x9FFF
               or 0xAC00 <= ord(c) <= 0xD7AF for c in name)


@lru_cache(maxsize=1)
def _table() -> Tuple[Dict[Tuple[str, ...], str], List[Tuple[str, str]]]:
    phrases: Dict[Tuple[str, ...], str] = {}
    runs: List[Tuple[str, str]] = []
    for kind, names in _NAMES.items():
        for name in names.split("|"):
            if _spaceless(name):
                runs.append((name, kind))
            else:
                phrases.setdefault(tuple(_WORDS.findall(_fold(name))), kind)
    runs.sort(key=lambda r: (-len(r[0]), r[0]))
    return phrases, runs


@lru_cache(maxsize=4096)
def room_type_named(text: str) -> Tuple[str, str]:
    """``(canonical type, the words that said so)``, or two empty strings.

    The longest phrase wins, so ``SALA DE JANTAR`` is where one eats, and of two
    as long the first, so ``SALA / COMEDOR`` is the living room.

    >>> room_type_named("Dormitorio 2")
    ('bedroom', 'DORMITORIO')
    >>> room_type_named("BADGE OFFICE LEVEL")
    ('', '')
    """
    folded = _fold(text or "")
    phrases, runs = _table()
    for name, kind in runs:
        if name in folded:
            return kind, name
    words = _WORDS.findall(folded)
    for size in range(min(4, len(words)), 0, -1):
        for i in range(len(words) - size + 1):
            kind = phrases.get(tuple(words[i:i + size]))
            if kind and size == 1 and words[i] in _ALONE and \
                    any((w,) not in phrases for w in words):
                continue
            if kind:
                return kind, " ".join(words[i:i + size])
    for word in words:
        for ending, kind in _ENDINGS:
            if word.endswith(ending):
                return kind, word
    return "", ""
