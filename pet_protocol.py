"""Aion 2 pet soul protocol: passive capture, decoding and progress tracking.

Adapted from elkaida/AION2-pet-tracker (MIT, see LICENSE). Only the parts the
overlay needs are kept: TCP stream reassembly, frame decoding and the two pet
opcodes. Read-only: nothing is ever sent to the game or its servers.

Wire format (server -> client):
    frame  = varint(len) + opcode(2) + payload, where len = opcode + payload + 4
    0xFFFF = LZ4 bundle: uint32 uncompressed size + raw LZ4 block of more frames
    0x0090 = full pet state, sent on entering the world (levels + points)
    0x0D90 = souls gained on a kill (pet id + amount, no running total)
"""
import json
import hashlib
import os
import struct
import sys
import threading
import time

FROZEN = getattr(sys, "frozen", False)  # running as the PyInstaller exe
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))  # bundled read-only files


def _app_dir():
    """Next to the exe/scripts; falls back to %LOCALAPPDATA% if that folder isn't writable."""
    here = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
    try:
        probe = os.path.join(here, ".write_test")
        open(probe, "w").close()
        os.remove(probe)
        return here
    except OSError:
        fallback = os.path.join(os.environ.get("LOCALAPPDATA", here), "Aion2PetOverlay")
        os.makedirs(fallback, exist_ok=True)
        return fallback


APP_DIR = _app_dir()
if sys.stderr is None:  # windowed exe / pythonw: libraries still print warnings
    sys.stderr = sys.stdout = open(os.devnull, "w")
STATE_FILE = os.path.join(APP_DIR, "pet_state.json")
LEGACY_STATE_FILE = os.path.join(APP_DIR, "aion2_pet_tracker_state.json")
LOG_FILE = os.path.join(APP_DIR, "pet_overlay.log")
PROFESSION_TRACE_FILE = os.path.join(APP_DIR, "profession_trace.log")
INVENTORY_STATE_FILE = os.path.join(APP_DIR, "inventory_state.json")


def _load_boss_catalog():
    """Load NPC id -> boss name without making capture depend on the catalog."""
    for base in (APP_DIR, RES_DIR):
        try:
            with open(os.path.join(base, "boss_nomes.json"), "r", encoding="utf-8") as f:
                bosses = json.load(f).get("bosses", {})
            return {int(npc_id): info["name"] for npc_id, info in bosses.items()
                    if info.get("name")}
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return {}


BOSS_NAMES_BY_NPC_ID = _load_boss_catalog()
# Últimos chefes na ordem do catálogo local de DGs.
DUNGEON_FINAL_BOSSES = {
    # Eternal Ludra
    2301014: "Abyssal Forge: Ludra",
    # Gargaum
    2300475: "Abyssal Horn Den",
    2300493: "Abyssal Horn Den",
    2300529: "Abyssal Horn Den",
    2300546: "Abyssal Horn Den",
    # Awakened Alturadon
    2300188: "Azure Breath Island",
    2300200: "Azure Breath Island",
    2300243: "Azure Breath Island",
    # Kaldrix
    2301060: "Chalice of Muspel",
    2301061: "Chalice of Muspel",
    2301090: "Chalice of Muspel",
    2301091: "Chalice of Muspel",
    # Basilus the False
    2301603: "Citadel of the Fallen Daeva",
    2301703: "Citadel of the Fallen Daeva",
    2301723: "Citadel of the Fallen Daeva",
    # Prideful Atiel
    2300407: "Consumed Deus Research Base",
    2300481: "Consumed Deus Research Base",
    2301748: "Consumed Deus Research Base",
    # Terminator Bargott
    2301208: "Corroded Decontamination Facility",
    # Solemn Valkan
    2301303: "Cradle of Nihility",
    2311303: "Cradle of Nihility",
    2321303: "Cradle of Nihility",
    # Atiel
    2300601: "Deus Research Base",
    2310601: "Deus Research Base",
    2320601: "Deus Research Base",
    2330601: "Deus Research Base",
    2340601: "Deus Research Base",
    2341601: "Deus Research Base",
    2342601: "Deus Research Base",
    2343601: "Deus Research Base",
    2344601: "Deus Research Base",
    2345601: "Deus Research Base",
    2346601: "Deus Research Base",
    2347601: "Deus Research Base",
    # Transcendent Bakarma
    2300471: "Draupnir",
    2310471: "Draupnir",
    2320471: "Draupnir",
    2330424: "Draupnir",
    # Decaying Durvati
    2300155: "Dying Dramata's Nest",
    2300509: "Dying Dramata's Nest",
    2310509: "Dying Dramata's Nest",
    2320509: "Dying Dramata's Nest",
    2321509: "Dying Dramata's Nest",
    2322509: "Dying Dramata's Nest",
    2323509: "Dying Dramata's Nest",
    2324509: "Dying Dramata's Nest",
    2325509: "Dying Dramata's Nest",
    2326509: "Dying Dramata's Nest",
    2327509: "Dying Dramata's Nest",
    2328509: "Dying Dramata's Nest",
    2329509: "Dying Dramata's Nest",
    # Ferocious Horn Nuakum
    2300910: "Ferocious Horn Den",
    2310910: "Ferocious Horn Den",
    2320910: "Ferocious Horn Den",
    # Kromede's Desire
    2300371: "Fire Temple",
    2310371: "Fire Temple",
    2320371: "Fire Temple",
    2330371: "Fire Temple",
    # Nathara
    2301403: "Hall of Illusion",
    2311403: "Hall of Illusion",
    2321403: "Hall of Illusion",
    # Ultimate Berk
    2300171: "Krao Cave",
    2300172: "Krao Cave",
    2300173: "Krao Cave",
    2300174: "Krao Cave",
    2300178: "Krao Cave",
    2310171: "Krao Cave",
    2310172: "Krao Cave",
    2310173: "Krao Cave",
    2310174: "Krao Cave",
    2310178: "Krao Cave",
    2320171: "Krao Cave",
    2320172: "Krao Cave",
    2320173: "Krao Cave",
    2320174: "Krao Cave",
    2320178: "Krao Cave",
    2330171: "Krao Cave",
    # Kromede's Desolation
    2300261: "Mirror of Scarlet Desire",
    2300317: "Mirror of Scarlet Desire",
    2300336: "Mirror of Scarlet Desire",
    2300355: "Mirror of Scarlet Desire",
    # Askran
    2300436: "Noiran's Hidden Legacy",
    2300439: "Noiran's Hidden Legacy",
    2300442: "Noiran's Hidden Legacy",
    2300445: "Noiran's Hidden Legacy",
    # Talisra of the Void
    2300709: "Shattered Arkanis",
    2330709: "Shattered Arkanis",
    2340709: "Shattered Arkanis",
    2350709: "Shattered Arkanis",
    2351709: "Shattered Arkanis",
    2352709: "Shattered Arkanis",
    2353709: "Shattered Arkanis",
    2354709: "Shattered Arkanis",
    2355709: "Shattered Arkanis",
    2356709: "Shattered Arkanis",
    2357709: "Shattered Arkanis",
    # Singing Ellyde
    2300002: "Submerged Life Temple",
    2300017: "Submerged Life Temple",
    2300032: "Submerged Life Temple",
    2300047: "Submerged Life Temple",
    2300062: "Submerged Life Temple",
    2300077: "Submerged Life Temple",
    2300092: "Submerged Life Temple",
    2300118: "Submerged Life Temple",
    2300133: "Submerged Life Temple",
    2301503: "Submerged Life Temple",
    # Divine Auldor
    2300218: "Urugugu Canyon",
    2310218: "Urugugu Canyon",
    2320218: "Urugugu Canyon",
    2330218: "Urugugu Canyon",
    # Vakron
    2300582: "Vakron Sky Island",
    2300812: "Vakron Sky Island",
    2310812: "Vakron Sky Island",
    2320812: "Vakron Sky Island",
}

REQ = [5, 25, 75]  # souls needed for levels 1, 2 and 3 (counter resets each level)
MAX_LEVEL = len(REQ)

OP_STATE = b"\x00\x90"
OP_GAIN = b"\x0d\x90"
OP_ABYSS_PROGRESS = b"\x84\x56"
OP_ABYSS_SNAPSHOT = b"\x83\x56"
OP_INVENTORY_CHANGE = b"\x1b\x56"
OP_ITEM_ACQUIRED = b"\x33\x8d"
OP_GROUND_DROP = b"\x1e\x56"
OP_LOOT_PICKUP = b"\x21\x56"
# Limites diários: o primeiro de cada par chega ao entrar, o segundo a cada ganho.
DAILY_LIMIT_OPS = {b"\xa5\xff": "kina", b"\xa6\xff": "kina",
                   b"\xa7\xff": "gathering", b"\xa8\xff": "gathering"}
ABYSS_POINT_ACHIEVEMENT = 230111500
KINAH_ITEM_ID = 930100001
KINAH_ITEM_IDS = {KINAH_ITEM_ID, 930100031}
ABYSS_CURRENCY_ID = 930100003
ITEM_ACQUIRED_WINDOW = 2.0  # segundos entre o 0x1b56 e o 0x338d da mesma coleta

OD_ITEM_TYPES = {
    610610013: "OD",
    610610014: "OD Fino",
    610610015: "OD Puro",
    610610016: "OD Radiante",
}
# IDs de materiais de coleta do catálogo do jogo. O nome permanece em inglês
# quando é assim que a base de itens o identifica.
GATHER_ITEM_TYPES = {}
for _item, _name in enumerate(("Orichalcum Ore", "Fine Orichalcum Ore",
                               "Pure Orichalcum Ore", "Radiant Orichalcum Ore"), 610620013):
    GATHER_ITEM_TYPES[_item] = ("Ore", _name)
for _item, _name in enumerate(("Sapphire Gemstone", "Diamond Gemstone", "Ruby Gemstone",
                               "Fine Sapphire Gemstone", "Fine Diamond Gemstone",
                               "Fine Ruby Gemstone", "Pure Sapphire Gemstone",
                               "Pure Diamond Gemstone", "Pure Ruby Gemstone",
                               "Radiant Sapphire Gemstone", "Radiant Diamond Gemstone",
                               "Radiant Ruby Gemstone"), 610660025):
    GATHER_ITEM_TYPES[_item] = ("Gem", _name)
for _item, _name in zip((610650011, 610650012, 610650013, 610650014,
                         610650015, 610650016, 610650017, 610650018),
                        ("Yggdrasil Log", "Asvata Log", "Fine Yggdrasil Log",
                         "Fine Asvata Log", "Pure Yggdrasil Log", "Pure Asvata Log",
                         "Radiant Yggdrasil Log", "Radiant Asvata Log")):
    GATHER_ITEM_TYPES[_item] = ("Log", _name)
for _item, _name in enumerate(("Aria", "Targena", "Azpha", "Calendula",
                               "Fresh Aria", "Fresh Targena", "Fresh Azpha",
                               "Fresh Calendula"), 610670041):
    GATHER_ITEM_TYPES[_item] = ("Herb", _name)
GATHER_ITEM_TYPES.update({
    610680043: ("Ingredient", "Coriolus"),
    610680044: ("Ingredient", "Kukuru"),
    610680045: ("Ingredient", "Mela"),
    610680047: ("Ingredient", "Inina"),
    610680048: ("Ingredient", "Cypri"),
    610680049: ("Ingredient", "Morfa"),
    610680050: ("Ingredient", "Ohkra"),
    610680051: ("Ingredient", "Raydam"),
    610680053: ("Ingredient", "Conide"),
    610680054: ("Ingredient", "Pujery"),
})
HEAL_SKILL_BASES = {
    10000000, 11110000, 11120000, 11260000, 11270000, 11380000, 11720000,
    11730000, 12110000, 12230000, 12250000, 12260000, 12320000, 12720000,
    13080000, 13260000, 13710000, 13790000, 14710000, 14790000,
    15240000, 15410000, 15790000, 16190000, 16200000, 16270000, 16750000,
    16770000, 16790000, 16990000, 17090000, 17100000, 17120000, 17160000,
    17240000, 17270000, 17290000, 17320000, 17390000, 17720000, 17800000,
    18120000, 18140000, 18160000, 18170000, 18200000, 18240000, 18420000,
    18440000, 18720000, 19350000, 19360000, 19450000, 19710000, 19790000,
}
OP_NICKNAME = b"\x33\x36"
OP_ZONE = b"\x21\x36"
OP_NPC_SPAWN = b"\x41\x36"
OP_NPC_REMOVE = b"\x42\x36"
OP_LOCAL_POSITION = b"\x3c\x37"
OP_EFFECT = b"\x2a\x38"
OP_EFFECT_RENEWED = b"\x2b\x38"
OP_DAMAGE = b"\x04\x38"
OP_DOT = b"\x05\x38"
OP_REMAIN_HP = b"\x00\x8d"
OP_PLAYER_NICKNAME = b"\x45\x36"
OP_PARTY_ROSTER = b"\x02\x97"
OP_LZ4 = b"\xff\xff"
OP_COUNTERS_FULL = b"\x0b\x61"
CUBE_KEY_ITEM_IDS = frozenset((600900001, 600900002, 600900003, 610900001, 630900003, 660900003))
OP_COUNTER_UPDATE = b"\x0c\x61"
ODYLE_ENERGY_ID = 60_000_001
OP_MARKET_STOCK = b"\x91\x56"
OP_MARKET_CLOSE = b"\x93\x56"

# Opcodes seen in the stream. Used to find the next frame boundary after a lost
# segment; grows as new opcodes show up.
KNOWN_OPS = {bytes.fromhex(h) for h in (
    "0036 1d37 1c37 0438 008d 0238 0638 1a37 1b37 4b36 0338 0138 3b38 3d38 2a37 0191 2937 8356 8456 "
    "2a38 218d ffff 2b38 2c38 1b56 3538 4738 4136 1838 1938 0336 3438 3138 1f56 4a36 3436 4236 "
    "1e56 4736 1f37 2156 2037 0d90 3237 048d 2237 3536 0090 3336 2136 3c37 4236").split()}
KNOWN_OPS.update((OP_DAMAGE, OP_DOT, OP_PLAYER_NICKNAME, OP_PARTY_ROSTER, OP_ITEM_ACQUIRED))
KNOWN_OPS.update((OP_GROUND_DROP, OP_LOOT_PICKUP))
KNOWN_OPS.update(DAILY_LIMIT_OPS)
KNOWN_OPS.update((OP_COUNTERS_FULL, OP_COUNTER_UPDATE, OP_MARKET_STOCK, OP_MARKET_CLOSE))
KNOWN_OPS.add(b"\x57\x8d")
KNOWN_OPS.add(b"\x73\xe2")


def _parse_counter_entry(payload, at):
    """Decodifica uma entrada do contador genérico do jogo."""
    if at + 5 > len(payload):
        return None
    flags = payload[at]
    if flags & ~0x0F:
        return None
    counter_id = int.from_bytes(payload[at + 1:at + 5], "little")
    at += 5
    values = [0, 0]
    for slot, flag in ((0, 0x01), (1, 0x02)):
        if flags & flag:
            if at + 8 > len(payload):
                return None
            values[slot] = int.from_bytes(payload[at:at + 8], "little")
            at += 8
    for slot, flag in ((0, 0x04), (1, 0x08)):
        if flags & flag:
            try:
                values[slot], at = read_varint(payload, at)
            except IndexError:
                return None
            if values[slot] > 1_000_000_000:
                return None
    return counter_id, values[0], values[1], at


def parse_game_counters(opcode, payload):
    """Retorna {id: (valor normal, valor bônus)} para 0B61/0C61 válidos."""
    if opcode == OP_COUNTER_UPDATE:
        if len(payload) < 7 or payload[0] > 1:
            return None
        found = _parse_counter_entry(payload, 1)
        if found is None or len(payload) - found[3] != (5 if payload[0] else 1):
            return None
        return {found[0]: (found[1], found[2])}
    if opcode != OP_COUNTERS_FULL:
        return None
    try:
        count, at = read_varint(payload, 0)
    except IndexError:
        return None
    if not 1 <= count <= 1024:
        return None
    counters = {}
    for _ in range(count):
        found = _parse_counter_entry(payload, at)
        if found is None:
            return None
        counter_id, normal, bonus, at = found
        counters[counter_id] = (normal, bonus)
    return counters if at == len(payload) else None


def _load_market_items():
    for base in (APP_DIR, RES_DIR):
        try:
            with open(os.path.join(base, "market_pet_items.json"), encoding="utf-8") as f:
                rows = json.load(f)
            return {int(row["ItemId"]): int(row["PetId"]) for row in rows}
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return {}


MARKET_PET_ITEMS = _load_market_items()


def recent_market_purchases(offer_items, expiry_ms, trace_file=None):
    """Recupera compras da oferta atual após reiniciar o aplicativo."""
    from datetime import datetime
    offer_items = set(offer_items)
    gains = {}
    purchases = {}
    try:
        with open(trace_file or PROFESSION_TRACE_FILE, encoding="ascii", errors="ignore") as trace:
            for line in trace:
                fields = line.split()
                if len(fields) < 5 or fields[2] not in ("0d90", "1b56"):
                    continue
                try:
                    when = datetime.strptime(fields[0] + " " + fields[1],
                                             "%Y-%m-%d %H:%M:%S").timestamp() * 1000
                    if not expiry_ms - 3_600_000 <= when <= expiry_ms:
                        continue
                    payload = bytes.fromhex(fields[4])
                except (ValueError, OverflowError):
                    continue
                if fields[2] == "0d90":
                    for pet_id, amount in parse_gain(payload):
                        if 0 < amount <= 100:
                            gains[pet_id] = (amount, when)
                else:
                    change = parse_inventory_change(payload)
                    if not change:
                        continue
                    kind, instance, item, quantity = change
                    pet_id = MARKET_PET_ITEMS.get(item)
                    gain = gains.get(pet_id)
                    if (kind == 2 and item in offer_items and gain
                            and 0 <= when - gain[1] <= 5000):
                        purchases[item] = purchases.get(item, 0) + gain[0]
                        gains.pop(pet_id, None)
    except OSError:
        pass
    return purchases


def parse_market_stock(payload, now=None):
    """Estoque observado nas abas Special (101) e Pets (104)."""
    now = time.time() if now is None else float(now)
    # Em algumas sessões o jogo identifica as mesmas abas como 201/204.
    # Os três bytes entre os blocos de ofertas também mudam a cada resposta.
    aba = {101: 101, 104: 104, 201: 101, 204: 104}.get(payload[0]) if payload else None
    if (len(payload) != 357 or aba is None or payload[1] != 10 or
            payload[310] != 5 or
            int.from_bytes(payload[353:357], "little", signed=True) != 0):
        return None
    expiry_ms = int.from_bytes(payload[345:353], "little", signed=True)
    if not now * 1000 < expiry_ms <= (now + 7200) * 1000:
        return None
    offers, offer_ids = [], set()
    offset = 2
    discounts = {0: 90, 1: 80, 2: 70, 3: 50}
    for index in range(10):
        if index in (1, 5, 9):
            offset += 1
        entry = payload[offset:offset + 34]
        offset += 34
        offer_id = int.from_bytes(entry[0:4], "little", signed=True)
        item_id = int.from_bytes(entry[4:8], "little", signed=True)
        quantity = int.from_bytes(entry[8:16], "little", signed=True)
        original = int.from_bytes(entry[18:26], "little", signed=True)
        price = int.from_bytes(entry[26:34], "little", signed=True)
        discount = discounts.get(entry[16])
        if (offer_id <= 0 or item_id <= 0 or offer_id in offer_ids or quantity != 1 or
                entry[17] != 0x5D or not discount or not 0 < original <= 1_000_000_000 or
                price <= 0 or price != original * discount // 100):
            return None
        offer_ids.add(offer_id)
        pet_id = MARKET_PET_ITEMS.get(item_id)
        if pet_id is not None:
            offers.append((pet_id, item_id, price))
    return aba, expiry_ms, offers


def parse_rank_points_live(payload):
    if len(payload) == 9 and payload[0] == 0:
        return struct.unpack_from("<Q", payload, 1)[0]
    return None


def parse_abyss_rank(payload):
    """Registro individual de ranking (578d), observado no painel Rank."""
    try:
        name_len = payload[16]
        end = 17 + name_len
        name = payload[17:end].decode("utf-8")
        guild_len = payload[end]
        points_at = end + 1 + guild_len + 11
        points = struct.unpack_from("<Q", payload, points_at)[0]
        # O registro normal traz a posição na lista (ex.: 78). O registro
        # destacado "Meu Rank" (tipo 04) traz o rank real (ex.: 8).
        if payload[3] != 4:
            return None
        rank = struct.unpack_from("<I", payload, 4)[0]
        if not name or points > 10**12:
            return None
        return name, rank, points
    except (IndexError, UnicodeDecodeError, struct.error):
        return None


def recent_abyss_rank(name):
    """Último 'Meu Rank' registrado hoje, caso o portal não reenvie o painel."""
    today = time.strftime("%Y-%m-%d")
    latest = None
    try:
        with open(PROFESSION_TRACE_FILE, "r", encoding="ascii", errors="ignore") as trace:
            for line in trace:
                fields = line.split()
                if len(fields) < 5 or fields[0] != today or fields[2] != "578d":
                    continue
                try:
                    rank = parse_abyss_rank(bytes.fromhex(fields[4]))
                except ValueError:
                    continue
                if rank and rank[0].casefold() == name.casefold():
                    latest = rank + (fields[1][:5],)
    except OSError:
        pass
    return latest


def log(*parts):
    try:
        if os.path.getsize(LOG_FILE) > 4 * 1024 * 1024:
            with open(LOG_FILE, "rb") as previous:
                previous.seek(-1024 * 1024, os.SEEK_END)
                previous.readline()
                recent = previous.read()
            with open(LOG_FILE, "wb") as current:
                current.write(recent)
    except OSError:
        pass
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + " ".join(map(str, parts)) + "\n")


def npcap_installed():
    npcap_dir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Npcap")
    return os.path.isfile(os.path.join(npcap_dir, "wpcap.dll"))


# ---------------------------------------------------------------- decoding

def read_varint(buf, i):
    value = shift = 0
    while True:
        if i >= len(buf):
            raise IndexError
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, i


def split_frames(buf):
    """Cuts a buffer into frames. Returns (frames, rest), or (frames, None) on garbage."""
    i, frames = 0, []
    while i < len(buf):
        try:
            n, j = read_varint(buf, i)
        except IndexError:
            break
        total = n - 4 + (j - i)
        if total < (j - i) + 2 or total > 4_000_000:
            return frames, None
        if i + total > len(buf):
            break
        frames.append(buf[i:i + total])
        i += total
    return frames, buf[i:]


def frame_op(frame):
    _, j = read_varint(frame, 0)
    if j < len(frame) and 0xF0 <= frame[j] < 0xFF:
        j += 1
    return frame[j:j + 2]


def decompress_lz4_block(data, expected_size):
    """Decodifica um bloco LZ4 sem depender de extensoes C do Python."""
    if not 0 <= expected_size <= 4_000_000:
        raise ValueError("invalid LZ4 size")
    out = bytearray()
    i = 0
    while i < len(data):
        token = data[i]
        i += 1
        literal_count = token >> 4
        if literal_count == 15:
            while True:
                extra = data[i]
                i += 1
                literal_count += extra
                if extra != 255:
                    break
        if i + literal_count > len(data):
            raise ValueError("truncated LZ4 literals")
        out.extend(data[i:i + literal_count])
        i += literal_count
        if i == len(data):
            break
        if i + 2 > len(data):
            raise ValueError("truncated LZ4 offset")
        offset = data[i] | data[i + 1] << 8
        i += 2
        if not 1 <= offset <= len(out):
            raise ValueError("invalid LZ4 offset")
        match_count = (token & 15) + 4
        if token & 15 == 15:
            while True:
                extra = data[i]
                i += 1
                match_count += extra
                if extra != 255:
                    break
        for _ in range(match_count):
            out.append(out[-offset])
        if len(out) > expected_size:
            raise ValueError("LZ4 output larger than declared")
    if len(out) != expected_size:
        raise ValueError("LZ4 output size mismatch")
    return bytes(out)


def unpack(frame):
    """Yields (opcode, payload), expanding compressed bundles."""
    _, j = read_varint(frame, 0)
    if j < len(frame) and 0xF0 <= frame[j] < 0xFF:
        j += 1
    op, body = frame[j:j + 2], frame[j + 2:]
    if op != OP_LZ4:
        yield op, body
        return
    size = int.from_bytes(body[:4], "little")
    try:
        raw = decompress_lz4_block(body[4:], size)
    except Exception as e:
        log("lz4:", e)
        return
    inner, _ = split_frames(raw)
    for f in inner:
        yield from unpack(f)


def parse_state(payload):
    i = 4  # uint32 header, meaning unknown
    count, i = read_varint(payload, i)
    levels = {}
    for _ in range(count):
        pid, pid2, level = struct.unpack_from("<III", payload, i)
        i += 12
        if pid != pid2 or level > 10:
            raise ValueError("unexpected level entry")
        levels[pid] = level
    count, i = read_varint(payload, i)
    points = {}
    for _ in range(count):
        pid, pts = struct.unpack_from("<II", payload, i)
        i += 8
        points[pid] = pts
    return levels, points


def parse_gain(payload):
    count = payload[0]
    if not 1 <= count <= 100 or len(payload) < 1 + count * 8:
        raise ValueError("invalid soul gain payload")
    return [struct.unpack_from("<II", payload, 1 + i * 8)
            for i in range(count)]


def parse_abyss_progress(payload):
    """Retorna o total atual de AP do evento de conquista GetItem (0x8456)."""
    if not payload:
        return None
    count = payload[0]
    if len(payload) != 1 + count * 17:
        return None
    for i in range(count):
        offset = 1 + i * 17
        achievement, total = struct.unpack_from("<II", payload, offset)
        if achievement == ABYSS_POINT_ACHIEVEMENT:
            return total
    return None


def parse_abyss_snapshot(payload):
    """Total já acumulado no snapshot de conquistas enviado ao entrar no jogo."""
    try:
        count, offset = read_varint(payload, 0)
    except IndexError:
        return None
    if count > 100_000 or len(payload) != offset + count * 17:
        return None
    for i in range(count):
        record = offset + i * 17
        achievement, total = struct.unpack_from("<II", payload, record)
        if achievement == ABYSS_POINT_ACHIEVEMENT:
            return total
    return None


def parse_inventory_change(payload):
    """Extrai o item, tipo de alteração, instância e quantidade do 0x1b56."""
    # marcador, kind u8, instância u32, item u32, quantidade u64
    if len(payload) < 23 or payload[0] != 1 or payload[1] not in (0, 1, 2):
        return None
    item = struct.unpack_from("<I", payload, 11)[0]
    instance = struct.unpack_from("<I", payload, 3)[0]
    quantity = struct.unpack_from("<Q", payload, 15)[0]
    return payload[1], instance, item, quantity


def is_pet_soul_item(item):
    return 534660000 <= int(item) < 534661000


def parse_item_acquired(payload):
    """Item e quantidade recebidos no 0x338d, enviado logo após o 0x1b56."""
    # índice u8, tipo u8, origem varint, item u32, quantidade u32, bônus u32
    try:
        _, p = read_varint(payload, 2)
        item, base, bonus = struct.unpack_from("<III", payload, p)
        return item, base + bonus
    except (IndexError, struct.error):
        return None


def parse_daily_limit(payload):
    """Valor atual de um limite diário: valor u64 e horário do servidor u64."""
    return struct.unpack_from("<Q", payload, 0)[0] if len(payload) == 16 else None


def parse_damage(payload):
    """Dano direto: alvo, flags, atacante, skill e quantidade variável."""
    try:
        target, p = read_varint(payload, 0)
        if p + 2 > len(payload):
            return None
        flags = payload[p]
        p += 2
        if not flags & 0x04:
            return None
        actor, p = read_varint(payload, p)
        if p + 6 > len(payload):
            return None
        skill = struct.unpack_from("<I", payload, p)[0]
        p += 4
        marker = next((i for i in range(p + 2, len(payload) - 3)
                       if 1 <= payload[i] <= 9 and payload[i + 1:i + 4] == b"\0\0\0"), -1)
        if marker < 0:
            return None
        q = marker + 4
        _, q = read_varint(payload, q)
        amount, q = read_varint(payload, q)
        if not (0 < actor < 10_000_000 and 0 < target < 10_000_000 and
                0 < skill < 300_000_000 and 0 < amount <= 10_000_000_000):
            return None
        return actor, target, amount, skill
    except (IndexError, struct.error, ValueError):
        return None


def parse_dot_damage(payload):
    """Tick de dano contínuo. Ticks com flag de cura não entram no DPS."""
    try:
        target, p = read_varint(payload, 0)
        flags = payload[p]
        p += 1
        if flags & 0x01 or flags & 0x0a != 0x0a:
            return None
        actor, p = read_varint(payload, p)
        _, p = read_varint(payload, p)
        if p + 4 > len(payload):
            return None
        p += 4
        amount, p = read_varint(payload, p)
        if len(payload) != p + 4 or not (0 < actor < 10_000_000 and
                                         0 < target < 10_000_000 and
                                         0 < amount <= 10_000_000_000):
            return None
        skill = struct.unpack_from("<I", payload, p)[0]
        return actor, target, amount, skill
    except (IndexError, struct.error, ValueError):
        return None


def _network_name(payload, start, minimum=2):
    if not 0 <= start < len(payload):
        return None
    size = payload[start]
    if not minimum <= size <= 24 or start + 1 + size > len(payload):
        return None
    try:
        name = payload[start + 1:start + 1 + size].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return name if all(c.isalnum() for c in name) else None


def parse_player_nickname(payload):
    try:
        entity, p = read_varint(payload, 0)
        curto = None
        for at in range(p, min(len(payload) - 2, p + 24)):
            name = _network_name(payload, at, 2)
            if name and len(name) >= 3:
                return entity, name
            curto = curto or name
        if curto:  # nomes de 2 letras existem, mas perdem para um nome maior
            return entity, curto
    except IndexError:
        pass
    return None


def parse_player_health(payload, name):
    """HP explícito do perfil remoto, com as duas variantes de cabeçalho."""
    try:
        encoded = name.encode("utf-8")
        marker = bytes((len(encoded),)) + encoded
        start = payload.find(marker)
        if start < 0:
            return None
        after = start + len(marker)
        code = struct.unpack_from("<I", payload, after)[0]
        if not 5 <= code <= 36 or payload[after + 4] not in (1, 2):
            return None
        matches = []
        for at in (after + 6, after + 7):
            if at + 20 > len(payload):
                continue
            flags = struct.unpack_from("<H", payload, at)[0]
            if flags & ~63:
                continue
            p = at + 20
            for bit, size in ((1, 12), (2, 4), (4, 2), (8, 12), (16, 12), (32, 4)):
                if flags & bit:
                    p += size
            if p >= len(payload) or payload[p] > 3:
                continue
            p += 1
            current, p = read_varint(payload, p)
            maximum, p = read_varint(payload, p)
            if 0 < maximum <= 1_000_000_000 and current <= maximum and p + 52 <= len(payload):
                mp, mp_max = struct.unpack_from("<II", payload, p)
                if 0 < mp_max <= 10_000_000 and mp <= mp_max:
                    matches.append((current, maximum))
        return matches[0] if len(matches) == 1 else None
    except (IndexError, ValueError, struct.error):
        return None


CLASS_NAMES = {
    1: "Gladiator", 2: "Templar", 3: "Ranger", 4: "Assassin",
    5: "Elementalist", 6: "Sorcerer", 7: "Cleric", 8: "Chanter", 9: "Brawler",
}


def class_from_wire(value):
    ranges = ((5, 8), (9, 12), (13, 16), (17, 20), (21, 24),
              (25, 28), (29, 32), (33, 36), (45, 48))
    for number, (low, high) in enumerate(ranges, 1):
        if low <= value <= high:
            return CLASS_NAMES[number]
    return ""


def parse_party_roster_details(payload):
    """Retorna (nome, classe) do roster; classe vazia se desconhecida."""
    try:
        p = 4
        party_name = payload[p]
        p += 1 + party_name
        if not 1 <= payload[p] <= 12:
            raise ValueError
        p += 18
        count, p = read_varint(payload, p)
        if not 1 <= count <= 12:
            raise ValueError
        members = []
        for index in range(count):
            if p + 11 > len(payload):
                break
            mask = payload[p]
            slot = payload[p + 1]
            server = struct.unpack_from("<H", payload, p + 8)[0]
            size = payload[p + 10]
            if not size:
                break
            if not server or server > 9999 or size > 40 or p + 11 + size + 12 > len(payload):
                break
            name = payload[p + 11:p + 11 + size].decode("utf-8")
            p += 11 + size
            cls = class_from_wire(struct.unpack_from("<I", payload, p)[0])
            level = struct.unpack_from("<I", payload, p + 4)[0]
            gear = struct.unpack_from("<I", payload, p + 8)[0]
            if not 1 <= level <= 200:
                break
            p += 12
            if mask & 0x01 and gear < 100 and p + 4 <= len(payload):
                shifted = struct.unpack_from("<I", payload, p)[0]
                if 100 <= shifted <= 50_000:
                    gear = shifted
                    p += 4
            anchor = next((at for at in range(p, min(p + 11, len(payload) - 1))
                           if struct.unpack_from("<H", payload, at)[0] == server), -1)
            power = 0
            if anchor >= 0 and anchor + 13 <= len(payload):
                power = struct.unpack_from("<Q", payload, anchor + 5)[0]
                if power > 10_000_000:
                    power = 0
                p = anchor + 13
            members.append((name, cls, gear if 1 <= gear <= 50_000 else 0, power))
            if index + 1 == count:
                break
            found = -1
            for at in range(p, min(p + 33, len(payload) - 11)):
                next_server = struct.unpack_from("<H", payload, at + 8)[0]
                next_size = payload[at + 10]
                if (payload[at + 1] == slot + 1 and 0 < next_server <= 9999 and
                        0 < next_size <= 40 and at + 11 + next_size <= len(payload)):
                    try:
                        payload[at + 11:at + 11 + next_size].decode("utf-8")
                        found = at
                        break
                    except UnicodeDecodeError:
                        pass
            if found < 0:
                break
            p = found
        if members:
            return members
    except (IndexError, UnicodeDecodeError, ValueError, struct.error):
        pass
    # Compatibilidade com a forma curta observada em builds anteriores.
    members = []
    i = 0
    while i + 1 < len(payload):
        name = _network_name(payload, i, 2)
        if not name:
            i += 1
            continue
        after = i + 1 + payload[i]
        if (after + 8 <= len(payload) and payload[after] != 0 and
                payload[after + 1:after + 4] == b"\0\0\0" and
                1 <= payload[after + 4] <= 60 and
                payload[after + 5:after + 8] == b"\0\0\0"):
            members.append((name, "", 0, 0))
            i = after + 8
        else:
            i += 1
    return list(dict.fromkeys(members))


def parse_party_roster(payload):
    return [detail[0] for detail in parse_party_roster_details(payload)]


def parse_summon_owner(payload):
    try:
        entity, p = read_varint(payload, 0)
        owner_name = _network_name(payload, p + 3, 2) if p + 2 < len(payload) and payload[p + 2] == 1 else None
        marker = payload.find(b"\xff" * 8, p + 4)
        owner_id = None
        if marker >= 0:
            q = marker + 16
            owner, _ = read_varint(payload, q)
            if owner > 0 and owner != entity:
                owner_id = owner
        return entity, owner_id, owner_name
    except (IndexError, ValueError):
        return None


# Slot order and spawn coordinates from SkeeveAN/Aion-DPS-Meter field_bosses.json.
FIELD_BOSS_MAPS = {'altgard': (1110,
             [('Melted Danar', -79655, -74913),
              ('Black Warrior Aed', -152945, -113071),
              ('Faithful Rajit', -170253, -17688),
              ('Berserker Vargor', -179952, -4813),
              ('Predator Garsan', -3697, 41042),
              ('Blood Warrior Lannar', -34000, 41050),
              ('Deceiver Trid', 18965, -33343),
              ('Blue Wave Kelpina', 22380, -70980),
              ('High Overseer Nutah', 62629, -144426),
              ('Advisor Resana', 65036, -180552),
              ('Special Operations Leader Linx', 142792, -111184),
              ('Desecrator Newbold', 198909, -117642),
              ('Specter Archon Axios', 164579, -63932),
              ('Addicted Hardirun', 126913, 32185),
              ('Executioner Barthien', 123597, 96521),
              ('Drakan Battalion Weapon Guruta', 180791, 117339),
              ('Veteran Shujakan', 108458, 161280),
              ('Visionary Karuka', 69841, 157163),
              ('Dark Shadow Vishwada', -5096, 157792),
              ('Sharp Shylak', 148455, 177722),
              ('Immortal Gartua', -199307, 227277),
              ('High Commander Lagta', -24415, 156144),
              ('Soul Ruler Kashapa', 147735, 72495),
              ('Silent Dartan', 119635, -108526)]),
 'chaotic lower reshanta': (0,
                            [('Argo, the Spirit King', 61218, 29738),
                             ('Guardian Lord Nahma', 3055, 2881),
                             ('Watcher Kaira', 32625, -11726),
                             ('Guardian Lord Nahma', -13863, 35374),
                             ('Guardian Lord Nahma', 20235, -41189),
                             ('Executor Tamasa', 3477, -3049),
                             ('Executor Argo', 23900, 36440),
                             ('Executor Kaira', -17728, -30749)]),
 'chaotic middle reshanta': (0,
                             [('Enraged Guardian Lord Nahma', 16545, -47627),
                              ('Enraged Guardian Lord Nahma', -16581, 44157),
                              ('Executioner Dramos', 2374, 1821),
                              ('Turncoat Ducal', -4535, 53621),
                              ('Ravager Marakha', 4180, -50454)]),
 'eltnen': (0,
            [('Agglomerated Verenom', -95467, -116438),
             ('Old Boss Vigor', -93574, -158021),
             ('Severed Wings Zvein', -106981, -69450),
             ('Gluttonous Egetis', -5579, -99183),
             ('Superbia, Sacred Beast of Life', -12157, -74827),
             ('Rotten Root Meltlim', -75038, -7095),
             ('Rabid Nihogg', 48427, -19241),
             ("First Test Subject K'tima", 80568, -23411),
             ('Three-Horned Mino', -38554, -49965),
             ('Lamphus of Agony', -14990, -9929),
             ('Third Unit Captain Karkoti', 47722, -116523),
             ('Deputy Commander Vivajra', 67082, 6307)]),
 'morheim': (0,
             [('Edgewalker Pargon', -63789, -179754),
              ('Predator Colossus Balakh', -107347, -172345),
              ('Crimson Blizzard Renulf', -121738, -135097),
              ('Frostarmor Harkhan', -128042, -95515),
              ('Azure Tear Glacia', -167365, -106702),
              ('Wings of Hellfire Fios', -9854, -93971),
              ('Lava Heart Batu', 31128, -71915),
              ('Elite Inquisitor Verant', 18425, -95214),
              ('Mad Watcher Bulagan', 35301, -35946),
              ('Vulcanarch Grymnir', -24144, -11314),
              ('Third Unit Captain Minasara', -193415, -43855),
              ('Deputy Commander Sarvakha', -47039, -120972)]),
 'verteron': (1010,
              [('Neikel of the East', -57517, -85173),
               ('Rotten Kutar', -27290, -80782),
               ('Kernon of the West', -94204, -43535),
               ('Kusan the Mad Gladiator', -18107, -10451),
               ('Ritualist Garshim', -27017, 19935),
               ('Bodyguard Teegant', 18601, -205),
               ('Blooming Korin', -34622, -36461),
               ('Furious Saursus', -57863, 82629),
               ('Bloodfang Pnyn', -58488, 55832),
               ('Heretic Layla', 18723, 95025),
               ('Black Tentacle Lawa', 98412, 74390),
               ('Phantasm Kasia', 84130, 178452),
               ('Centurion Demiros', 124957, 11064),
               ('Divine Ansas', 143395, 35371),
               ('Harvest Manager Moshav', 117274, -96444),
               ("Sentinel K'nash", 130818, -78338),
               ('Scholar Aulla', -46187, 99792),
               ('Forest Warrior Aullamu', -25718, 132156),
               ('Chaser Taulo', -63800, 118621),
               ('Researcher Setram', 159231, -130981),
               ('Eternal Gartua', -219621, 243711),
               ('Silent Dartan', 14627, 141980),
               ('Soul Ruler Kashapa', 138089, 71986),
               ('High Commander Lagta', 72491, -66806)])}


def parse_field_boss_board(payload):
    """Decode a complete map snapshot; an unrecognised slot layout is ignored."""
    if len(payload) < 7 or payload[:2] != bytes(2):
        return None
    map_id, count = struct.unpack_from("<IB", payload, 2)
    if not 1 <= count <= 99:
        return None
    def header(pos):
        if pos >= len(payload) or payload[pos] not in (0, 1):
            return None
        place, after = read_varint(payload, pos + 1)
        slot = place - map_id * 100
        if 1 <= slot <= 99:
            return slot, bool(payload[pos]), after
    pos = 7
    slots = {}
    try:
        for index in range(count):
            record = header(pos)
            if not record:
                return None
            slot, alive, pos = record
            if slot in slots:
                return None
            xy = None
            if alive:
                xy = struct.unpack_from("<ff", payload, pos)
                pos += 12
            for padding in (0, 1):
                start = pos + padding
                end = start + 8
                if end > len(payload):
                    continue
                stamp = struct.unpack_from("<q", payload, start)[0]
                if not 946684800000 <= stamp < 4102444800000:
                    continue
                # A quantidade cobre apenas os bosses. Ao entrar no mapa,
                # o jogo pode anexar outros dados depois do ultimo registro.
                fits = index + 1 == count or header(end) is not None
                if fits:
                    slots[slot] = (alive, stamp / 1000, xy)
                    pos = end
                    break
            else:
                return None
    except (IndexError, struct.error):
        return None
    matches = []
    for zone, (known_id, bosses) in FIELD_BOSS_MAPS.items():
        if known_id and known_id != map_id or max(slots) > len(bosses):
            continue
        if not known_id:
            positions = [(bosses[i-1], xy) for i, (_, _, xy) in slots.items() if xy]
            if len(bosses) != count or not positions or not all(
                    (b[1]-xy[0])**2 + (b[2]-xy[1])**2 < 1000**2 for b, xy in positions):
                continue
        matches.append((zone,bosses))
        if known_id == map_id:
            matches = [(zone,bosses)]
            break
    if len(matches) != 1:
        return None
    zone, bosses = matches[0]
    board = {}
    for i,(alive,stamp,_) in slots.items():
        key = zone + "/" + bosses[i-1][0]
        old = board.get(key)
        if old is None or alive and not old[0] or alive == old[0] and stamp < old[1]:
            board[key] = (alive, stamp)
    return board


def parse_character_identity(payload):
    """Nome do personagem local em 0x3336; ignora outras formas desse opcode."""
    try:
        entity, i = read_varint(payload, 0)
        if not 0 < entity < 1_000_000 or i + 5 >= len(payload):
            return None
        i += 5  # preambulo da ficha do proprio personagem
        tamanho, i = read_varint(payload, i)
        if not 1 <= tamanho <= 71 or i + tamanho + 3 > len(payload):
            return None
        nome = payload[i:i + tamanho].decode("utf-8")
        if not (1 <= len(nome) <= 40 and any(c.isalpha() for c in nome) and
                all(c.isalnum() or c in "_-" for c in nome)):
            return None
        i += tamanho
        servidor = struct.unpack_from("<H", payload, i)[0]
        classe = payload[i + 2]
        if not servidor or classe > 48:  # 48 é o limite de class_from_wire
            return None
        return nome, servidor
    except (IndexError, UnicodeDecodeError, ValueError, struct.error):
        return None


def parse_nickname(payload):
    identity = parse_character_identity(payload)
    return identity[0] if identity else None


def parse_flight_points(payload):
    """Campos 6 (voo atual) e 13 (máximo) do recurso 0x008d."""
    try:
        actor, p = read_varint(payload, 0)
        flags = payload[p]
        p += 1
        if flags > 3:
            return None
        current = maximum = None
        for width, enabled in ((4, flags & 1), (8, flags & 2)):
            if not enabled:
                continue
            count, p = read_varint(payload, p)
            if count > (len(payload) - p) // (width + 1):
                return None
            for _ in range(count):
                kind = payload[p]
                p += 1
                value = int.from_bytes(payload[p:p + width], "little", signed=True)
                p += width
                if width == 4 and kind == 6 and 0 <= value <= 100_000_000:
                    current = value
                elif width == 4 and kind == 13 and 0 < value <= 100_000_000:
                    maximum = value
        return (actor, current, maximum) if p == len(payload) else None
    except (IndexError, ValueError):
        return None


def parse_resource_health(payload):
    """HP atual/máximo identificado pelos tipos 0/7 de 64 bits no 0x008d."""
    try:
        actor, p = read_varint(payload, 0)
        flags = payload[p]
        p += 1
        if flags > 3:
            return None
        current = maximum = None
        for width, enabled in ((4, flags & 1), (8, flags & 2)):
            if not enabled:
                continue
            count, p = read_varint(payload, p)
            if count > (len(payload) - p) // (width + 1):
                return None
            for _ in range(count):
                kind = payload[p]
                p += 1
                value = int.from_bytes(payload[p:p + width], "little", signed=True)
                p += width
                if width == 8 and kind == 0 and 0 <= value <= 1_000_000_000:
                    current = value
                elif width == 8 and kind == 7 and 0 < value <= 1_000_000_000:
                    maximum = value
        return (actor, current, maximum) if p == len(payload) else None
    except (IndexError, ValueError):
        return None


def parse_profile_flight(payload, name):
    """Lê o par atual/máximo no bloco de recursos validado do perfil próprio."""
    try:
        encoded = name.encode("utf-8")
        marker = bytes((len(encoded),)) + encoded
        at = payload.find(marker)
        if at < 0:
            return None
        after = at + len(marker) + 2
        code = struct.unpack_from("<I", payload, after)[0]
        if not 5 <= code <= 36 or payload[after + 4] not in (1, 2):
            return None
        for state_at in (after + 160, after + 161):
            if state_at + 20 >= len(payload):
                continue
            flags = struct.unpack_from("<H", payload, state_at)[0]
            if flags & ~63:
                continue
            p = state_at + 20
            for bit, size in ((1, 12), (2, 4), (4, 2), (8, 12), (16, 12), (32, 4)):
                if flags & bit:
                    p += size
            if p >= len(payload) or payload[p] > 3:
                continue
            p += 1
            hp, p = read_varint(payload, p)
            hp_max, p = read_varint(payload, p)
            if not 0 < hp_max <= 1_000_000_000 or hp > hp_max or p + 52 > len(payload):
                continue
            mp, mp_max = struct.unpack_from("<II", payload, p)
            if not 0 < mp_max <= 10_000_000 or mp > mp_max:
                continue
            current, maximum = struct.unpack_from("<II", payload, p + 44)
            if 0 < maximum <= 100_000_000 and current <= maximum:
                return current, maximum
    except (IndexError, ValueError, struct.error):
        pass
    return None


def parse_zone(payload):
    """Zona e posição de chegada; coordenadas do jogo têm 100 unidades por metro."""
    if len(payload) < 24:
        return None
    zone = struct.unpack_from("<I", payload, 4)[0]
    x, y = struct.unpack_from("<ff", payload, 16)
    if zone <= 0 or not all(-500_000 < v < 500_000 for v in (x, y)):
        return None
    return zone, x, y


def parse_npc_spawn(payload):
    """Aparição de monstro: instância, tipo e posição observada pelo jogo."""
    import math
    try:
        entity, p = read_varint(payload, 0)
        if not 0 < entity < 1_000_000 or len(payload) < p + 17:
            return None
        if payload[p + 2] == 1:
            size = payload[p + 3]
            if not 1 <= size <= 100 or p + 4 + size + 14 > len(payload):
                return None
            p += 1 + size
        p += 3
        npc = struct.unpack_from("<I", payload, p)[0]
        x, y = struct.unpack_from("<ff", payload, p + 6)
        if not 0 < npc < 10_000_000 or not all(math.isfinite(v) and abs(v) < 500_000
                                                for v in (x, y)):
            return None
        return entity, npc, x, y
    except (IndexError, struct.error, ValueError):
        return None


def parse_npc_spawn_name(payload):
    """Nome opcional enviado junto ao surgimento do NPC."""
    try:
        _, p = read_varint(payload, 0)
        if len(payload) < p + 4 or payload[p + 2] != 1:
            return ""
        size = payload[p + 3]
        if not 1 <= size <= 100 or p + 4 + size > len(payload):
            return ""
        nome = payload[p + 4:p + 4 + size].decode("utf-8", "ignore").strip(" \0")
        return nome if len(nome) >= 2 and sum(c.isprintable() for c in nome) == len(nome) else ""
    except (IndexError, ValueError):
        return ""


def parse_npc_spawn_code(payload):
    """Instância e código do NPC no 0x4136.

    O formato é entity(varint), três bytes de tipo e npc_id(uint32 LE). Quando
    o terceiro byte vale 1, há antes do npc_id um nome com tamanho em um byte.
    """
    try:
        entity, p = read_varint(payload, 0)
        if not 0 < entity < 10_000_000 or p + 7 > len(payload):
            return None
        if payload[p + 2] == 1:
            tamanho = payload[p + 3]
            if not 1 <= tamanho <= 100 or p + 4 + tamanho + 4 > len(payload):
                return None
            p += 1 + tamanho
        p += 3
        codigo = struct.unpack_from("<I", payload, p)[0]
        return (entity, codigo) if 0 < codigo < 10_000_000 else None
    except (IndexError, struct.error, ValueError):
        return None


def parse_remain_hp(payload):
    """Vida atual enviada no 0x008d: alvo + três varints + uint32 LE."""
    try:
        target, p = read_varint(payload, 0)
        if not 0 < target < 10_000_000:
            return None
        for _ in range(3):
            _, p = read_varint(payload, p)
        if p + 4 > len(payload):
            return None
        hp = struct.unpack_from("<I", payload, p)[0]
        return (target, hp) if hp <= 1_000_000_000 else None
    except (IndexError, struct.error, ValueError):
        return None


def parse_spawn_health(payload):
    """Vida atual e máxima anunciadas no spawn do monstro."""
    trailer = b"\x64\0\0\0\x64\0\0\0"
    try:
        _, p = read_varint(payload, 0)
        if len(payload) < p + 7:
            return None
        if payload[p + 2] == 1:
            size = payload[p + 3]
            if not 1 <= size <= 100 or p + 4 + size + 7 > len(payload):
                return None
            p += 1 + size
        p += 3
        after_code = p + 4
        for skip in (21, 33):
            q = after_code + skip
            if q >= len(payload):
                continue
            current, q = read_varint(payload, q)
            maximum, q = read_varint(payload, q)
            if (0 <= current <= maximum and maximum > 0 and
                    q + 8 <= len(payload) and payload[q:q + 8] == trailer):
                return current, maximum
    except (IndexError, ValueError):
        pass
    return None


def parse_spawn_max_hp(payload):
    health = parse_spawn_health(payload)
    return health[1] if health else None


def parse_npc_remove(payload):
    try:
        entity, p = read_varint(payload, 0)
        return entity if 0 < entity < 1_000_000 and len(payload) == p + 2 else None
    except IndexError:
        return None


def parse_local_position(payload, own_entity):
    import math
    if own_entity is None:
        return None
    try:
        entity, p = read_varint(payload, 0)
        if entity != own_entity or len(payload) < p + 9 or payload[p] != 3:
            return None
        x, y = struct.unpack_from("<ff", payload, p + 1)
        return (x, y) if all(math.isfinite(v) and abs(v) < 500_000 for v in (x, y)) else None
    except (IndexError, struct.error):
        return None


def parse_effect_position(payload, own_entity, renewed=False):
    """Posição do próprio personagem no fim de um efeito que ele lançou."""
    import math
    if own_entity is None:
        return None
    try:
        _, p = read_varint(payload, 0)  # alvo
        if not renewed:
            if payload[p] != 1:
                return None
            p += 1
        p += 1  # tipo
        _, p = read_varint(payload, p)  # instância do efeito
        if p + 20 >= len(payload):
            return None
        efeito = struct.unpack_from("<I", payload, p)[0]
        p += 20  # efeito, duração, flag e relógio do servidor
        caster, p = read_varint(payload, p)
        if caster != own_entity or not 10 <= efeito <= 2_999_999_999 or len(payload) - 12 <= p:
            return None
        x, y, z = struct.unpack_from("<fff", payload, len(payload) - 12)
        if not all(math.isfinite(v) for v in (x, y, z)) or not 100 < abs(x) < 500_000 or not 100 < abs(y) < 500_000 or abs(z) >= 50_000:
            return None
        return x, y
    except (IndexError, struct.error):
        return None


def find_sync(buf, need=3):
    """Offset where `need` consecutive frames with known opcodes start
    (or known frames that end exactly at the end of the buffer)."""
    n = len(buf)
    for off in range(n):
        i, good = off, 0
        while good < need:
            try:
                length, j = read_varint(buf, i)
            except IndexError:
                break
            total = length - 4 + (j - i)
            op_off = j + (1 if j < n and 0xF0 <= buf[j] < 0xFF else 0)
            if total < (op_off - i) + 2 or buf[op_off:op_off + 2] not in KNOWN_OPS:
                good = -1
                break
            if i + total > n:
                break
            i += total
            good += 1
        if good >= need or (good > 0 and i == n):
            return off
    return None


class Stream:
    """Reassembles one server->client TCP stream, tolerating retransmits and reordering."""
    MASK, HALF = 0xFFFFFFFF, 0x80000000

    def __init__(self):
        self.next = None
        self.pending = {}
        self.buf = b""
        self.resync = True  # capture may have started mid-frame

    def add(self, seq, data):
        if self.next is None:
            self.next = seq
        if len(data) > len(self.pending.get(seq, b"")):
            self.pending[seq] = data
        out = bytearray()
        moved = True
        while moved:
            moved = False
            for s in list(self.pending):
                d = (s - self.next) & self.MASK
                if d != 0 and d < self.HALF:
                    continue  # still in the future
                chunk = self.pending.pop(s)
                skip = 0 if d == 0 else (self.next - s) & self.MASK
                if skip < len(chunk):
                    out += chunk[skip:]
                    self.next = (self.next + len(chunk) - skip) & self.MASK
                    moved = True
        if len(self.pending) > 8:  # a segment was lost by the capture: jump the hole
            log("gap, resync")
            self.buf, self.resync = b"", True
            self.next = min(self.pending, key=lambda s: (s - self.next) & self.MASK)
            return self.add(self.next, self.pending.pop(self.next))
        self.buf += bytes(out)
        if self.resync:
            off = find_sync(self.buf)
            if off is None:
                if len(self.buf) > 65536:
                    self.buf = b""
                return []
            self.buf, self.resync = self.buf[off:], False
        frames, rest = split_frames(self.buf)
        if rest is None:
            self.buf, self.resync = b"", True
            return frames
        self.buf = rest
        for f in frames:
            KNOWN_OPS.add(frame_op(f))
        return frames


class Decoder:
    """Raw TCP segments -> soul, collection and own-character events."""

    def __init__(self, emit, inventory_state_file=None):
        self.emit = emit
        self.streams = {}
        self.ready = False
        self.own_entity = None
        self.pending_field_board = None
        self.identity_port = None
        self.zone_id = None
        self.abyss_progress = None
        self.abyss_rewards = []
        self.entity_names = {}
        self.party_names = set()
        self.party_unconfirmed = False
        self.summon_owners = {}
        self.own_name = None
        self.boss_entities = set()
        self.boss_health = {}
        self.boss_names = {}
        self.mob_codes = {}
        self.recent_monster_sources = {}
        self.current_boss = None
        self.dungeon_bosses_engaged = set()
        self.market_offer_items = set()
        self.recent_market_gains = {}
        self.inventory_state_file = inventory_state_file
        self.inventory_instances = {}
        # O arquivo persistido pode estar desatualizado quando materiais foram
        # usados com o contador fechado. Se a primeira atualização da sessão
        # voltar à mesma quantidade salva, ainda deve contar a coleta recebida.
        self.inventory_seen_session = set()
        # O total salvo não basta nessa primeira atualização: o que já foi
        # contado fica aqui até o 0x338d informar a quantidade recebida.
        self.inventory_first_gain = {}
        self.ground_drops = {}
        self.recent_farm_events = []
        self.last_monster_combat = 0.0
        if inventory_state_file:
            try:
                with open(inventory_state_file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.inventory_instances = {
                    int(instance): (int(values[0]), int(values[1]))
                    for instance, values in saved.items()
                    if isinstance(values, list) and len(values) == 2
                }
            except (OSError, ValueError, TypeError):
                pass

    def _save_inventory(self):
        if not self.inventory_state_file:
            return
        try:
            temporary = self.inventory_state_file + ".tmp"
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump({str(k): list(v) for k, v in self.inventory_instances.items()}, f)
            os.replace(temporary, self.inventory_state_file)
        except OSError as e:
            log("inventory state save:", type(e).__name__)

    def reset_connection(self):
        """O SYN da próxima conexão pode chegar antes de a porta entrar no filtro."""
        self.pending_field_board = None
        self.ready = False
        self.streams.clear()
        self.dungeon_bosses_engaged.clear()
        self.ground_drops.clear()
        self.recent_farm_events.clear()
        self.abyss_progress = None
        self.abyss_rewards.clear()

    def _emit_abyss_reward(self, amount, source):
        # A mesma recompensa pode chegar pelo saldo e pela conquista,
        # em qualquer ordem. Uma fonte não desativa a outra.
        now = time.monotonic()
        pending = []
        duplicate = False
        for previous_source, previous_amount, seen in self.abyss_rewards:
            if now - seen > 2:
                continue
            if not duplicate and previous_source != source and previous_amount == amount:
                duplicate = True
                continue
            pending.append((previous_source, previous_amount, seen))
        if not duplicate:
            pending.append((source, amount, now))
            self.emit(("abyss_points", amount))
            log("abyss reward", self.zone_id, source, amount)
        self.abyss_rewards = pending

    def _farm_drop(self, conn, source, item, amount, opcode):
        if (amount <= 0 or is_pet_soul_item(item) or item in KINAH_ITEM_IDS or item == ABYSS_CURRENCY_ID
                or item in OD_ITEM_TYPES or item in GATHER_ITEM_TYPES):
            return
        now = time.monotonic()
        key = (conn, source, item, amount)
        self.recent_farm_events = [event for event in self.recent_farm_events
                                   if now - event[0] <= ITEM_ACQUIRED_WINDOW]
        for i, (_, previous_key, previous_op) in enumerate(self.recent_farm_events):
            if key == previous_key and opcode != previous_op:
                self.recent_farm_events.pop(i)
                return
        self.recent_farm_events.append((now, key, opcode))
        self.emit(("farm_gain", item, amount))

    def _emit_collection(self, item, ganho):
        if item in OD_ITEM_TYPES:
            self.emit(("od_gain", OD_ITEM_TYPES[item], ganho))
        else:
            self.emit(("gather_gain", item, ganho))

    def segment(self, conn, seq, data):
        stream = self.streams.setdefault(conn, Stream())
        for frame in stream.add(seq, data):
            if not self.ready:
                self.ready = True
                self.emit(("ready",))
            try:
                for op, payload in unpack(frame):
                    # Amostras curtas para identificar os pacotes de XP de profissões.
                    # Limite por opcode evita crescimento contínuo durante o jogo.
                    if not hasattr(self, "_profession_trace_counts"):
                        self._profession_trace_counts = {}
                    trace_count = self._profession_trace_counts.get(op, 0)
                    limite = 2000 if op in (OP_ABYSS_PROGRESS, OP_INVENTORY_CHANGE) else 40
                    # Janela de diagnóstico renovável para capturar variações PvP
                    # mesmo após longas sessões; dano e HP continuam excluídos abaixo.
                    agora_trace = time.monotonic()
                    if agora_trace - getattr(self, "_trace_window", 0) >= 60:
                        self._profession_trace_counts = {}
                        self._trace_window = agora_trace
                        trace_count = 0
                    if trace_count < limite and op not in (OP_DAMAGE, OP_DOT, OP_REMAIN_HP):
                        self._profession_trace_counts[op] = trace_count + 1
                        try:
                            if os.path.getsize(PROFESSION_TRACE_FILE) > 8 * 1024 * 1024:
                                with open(PROFESSION_TRACE_FILE, "rb") as previous:
                                    previous.seek(-2 * 1024 * 1024, os.SEEK_END)
                                    previous.readline()
                                    recent = previous.read()
                                with open(PROFESSION_TRACE_FILE, "wb") as current:
                                    current.write(recent)
                        except OSError:
                            pass
                        with open(PROFESSION_TRACE_FILE, "a", encoding="ascii") as trace:
                            trace.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} "
                                        f"{op.hex()} {len(payload)} {payload[:4096].hex()}\n")
                    if op == b"\x73\xe2":
                        total = parse_rank_points_live(payload)
                        if total is not None:
                            self.emit(("rank_points_live", total))
                    elif op in (OP_COUNTERS_FULL, OP_COUNTER_UPDATE):
                        counters = parse_game_counters(op, payload)
                        if counters and ODYLE_ENERGY_ID in counters:
                            self.emit(("energy",) + counters[ODYLE_ENERGY_ID])
                    elif op == b"\x01\x91":
                        board = parse_field_boss_board(payload)
                        if board:
                            if self.own_name and self.identity_port is not None:
                                self.emit(("field_boss_board", self.field_server, board))
                            else:
                                self.pending_field_board = (time.monotonic(), board)
                    elif op == OP_MARKET_STOCK:
                        stock = parse_market_stock(payload)
                        if stock is not None:
                            self.market_offer_items.update(item for pet, item, price in stock[2])
                            self.emit(("market_stock",) + stock)
                    elif op == OP_MARKET_CLOSE:
                        self.emit(("market_close",))
                    elif op == b"\x57\x8d":
                        rank = parse_abyss_rank(payload)
                        if rank:
                            self.latest_abyss_ranks = getattr(self, "latest_abyss_ranks", {})
                            self.latest_abyss_ranks[rank[0].casefold()] = rank
                            if self.own_name and rank[0].casefold() == self.own_name.casefold():
                                self.emit(("abyss_rank",) + rank)
                    elif op == OP_GAIN:
                        for pid, amount in parse_gain(payload):
                            if 0 < amount <= 100:
                                self.recent_market_gains[pid] = (amount, time.monotonic())
                                self.emit(("gain", pid, amount))
                    elif op == OP_STATE:
                        try:
                            levels, points = parse_state(payload)
                            log("state decoded", "levels", len(levels),
                                "points", len(points))
                            self.emit(("state", levels, points))
                        except Exception as e:
                            log("state parse:", type(e).__name__)
                    elif op == OP_ABYSS_PROGRESS:
                        total = parse_abyss_progress(payload)
                        if total is not None:
                            previous = self.abyss_progress
                            self.abyss_progress = total
                            if previous is not None and total > previous:
                                self._emit_abyss_reward(total - previous, "achievement")
                    elif op == OP_ABYSS_SNAPSHOT:
                        total = parse_abyss_snapshot(payload)
                        if total is not None:
                            self.abyss_progress = total
                    elif op == OP_INVENTORY_CHANGE:
                        change = parse_inventory_change(payload)
                        if change:
                            kind, instance, item, quantity = change
                            previous = self.inventory_instances.get(instance)
                            cube_key_changed = item in CUBE_KEY_ITEM_IDS or (previous and previous[0] in CUBE_KEY_ITEM_IDS)
                            seen_session = instance in self.inventory_seen_session
                            if kind == 2 or quantity == 0:
                                self.inventory_instances.pop(instance, None)
                                self.inventory_seen_session.discard(instance)
                                self._save_inventory()
                                pet_id = MARKET_PET_ITEMS.get(item)
                                ganho_recente = self.recent_market_gains.get(pet_id)
                                if (item in self.market_offer_items and ganho_recente
                                        and time.monotonic() - ganho_recente[1] <= 5):
                                    self.recent_market_gains.pop(pet_id, None)
                                    self.emit(("market_pet_acquired", item))
                                    self.emit(("market_pet_quantity", item, ganho_recente[0]))
                            else:
                                self.inventory_instances[instance] = (item, quantity)
                                self.inventory_seen_session.add(instance)
                                if item in CUBE_KEY_ITEM_IDS:
                                    self._save_inventory()
                                if (item in MARKET_PET_ITEMS and self.own_name and
                                        kind == 0 and previous is None and quantity > 0):
                                    self.emit(("market_pet_acquired", item))
                                if item in OD_ITEM_TYPES or item in GATHER_ITEM_TYPES:
                                    self._save_inventory()
                                old_quantity = previous[1] if previous and previous[0] == item else None
                                tracked_collection = item in OD_ITEM_TYPES or item in GATHER_ITEM_TYPES
                                ganho = quantity if kind == 0 else (
                                    quantity - old_quantity if old_quantity is not None else (
                                        1 if kind == 1 and tracked_collection else 0))
                                if tracked_collection and kind == 1 and not seen_session:
                                    if ganho <= 0:
                                        ganho = 1
                                    self.inventory_first_gain[item] = (ganho, time.monotonic())
                                if item == ABYSS_CURRENCY_ID:
                                    if ganho > 0:
                                        self._emit_abyss_reward(ganho, "currency")
                                if item in KINAH_ITEM_IDS and ganho > 0:
                                    self.emit(("kinah_gain", ganho))
                                elif tracked_collection and ganho > 0:
                                    self._emit_collection(item, ganho)
                            if cube_key_changed:
                                total = sum(qty for instance_id, (key_item, qty) in self.inventory_instances.items()
                                            if instance_id in self.inventory_seen_session
                                            and key_item in CUBE_KEY_ITEM_IDS)
                                self.emit(("cube_keys", total))
                    elif op in DAILY_LIMIT_OPS:
                        valor = parse_daily_limit(payload)
                        if valor is not None:
                            self.emit(("daily_limit", DAILY_LIMIT_OPS[op], valor))
                    elif op == OP_GROUND_DROP and len(payload) == 65 and payload[0] == 1:
                        # O anúncio do chão também inclui itens de outros jogadores.
                        source = struct.unpack_from("<I", payload, 1)[0]
                        recipient, drop_id, item, amount = struct.unpack_from("<IIII", payload, 29)
                        key = (conn, recipient, drop_id)
                        self.ground_drops[key] = (time.monotonic(), source, item, amount)
                        if len(self.ground_drops) > 4096:
                            del self.ground_drops[next(iter(self.ground_drops))]
                    elif (op == OP_LOOT_PICKUP and len(payload) == 11
                          and payload[:2] == b"\x00\x00" and payload[-1] == 1):
                        recipient, drop_id = struct.unpack_from("<II", payload, 2)
                        drop = self.ground_drops.pop((conn, recipient, drop_id), None)
                        if drop and time.monotonic() - drop[0] <= 120:
                            self._farm_drop(conn, *drop[1:], op)
                    elif op == OP_ITEM_ACQUIRED:
                        acquired = parse_item_acquired(payload)
                        if acquired and acquired[1] > 0:  # zero: aviso sem item recebido
                            item, recebido = acquired
                            if item in MARKET_PET_ITEMS and self.own_name:
                                self.emit(("market_pet_acquired", item))
                                self.emit(("market_pet_quantity", item, recebido))
                            if payload[1] == 0x3A:
                                # O aviso de loot identifica a entidade que originou o item.
                                # Inventário isolado também muda em compras e abertura de cubos.
                                source, _ = read_varint(payload, 2)
                                agora = time.monotonic()
                                self.recent_monster_sources = {
                                    entidade: limite for entidade, limite in self.recent_monster_sources.items()
                                    if limite > agora}
                                if source in self.mob_codes or source in self.recent_monster_sources:
                                    self._farm_drop(conn, source, item, recebido, op)
                            contado = self.inventory_first_gain.pop(item, None)
                            if (contado and recebido > contado[0] and
                                    time.monotonic() - contado[1] < ITEM_ACQUIRED_WINDOW):
                                self._emit_collection(item, recebido - contado[0])
                    elif op == OP_NICKNAME:
                        identity = parse_character_identity(payload)
                        if identity:
                            nome, server = identity
                            if (self.own_name, getattr(self, "field_server", None)) != identity:
                                self.market_offer_items.clear()
                                self.recent_market_gains.clear()
                                self.ground_drops.clear()
                                self.recent_farm_events.clear()
                            self.field_server = server
                            self.emit(("agenda_server", nome, server))
                            self.own_entity, _ = read_varint(payload, 0)
                            self.identity_port = conn[2]
                            self.own_name = nome
                            pending = self.pending_field_board
                            self.pending_field_board = None
                            if pending and time.monotonic() - pending[0] < 30:
                                self.emit(("field_boss_board", server, pending[1]))
                            rank = getattr(self, "latest_abyss_ranks", {}).get(nome.casefold())
                            if rank:
                                self.emit(("abyss_rank",) + rank)
                            elif nome.casefold() not in getattr(self, "_rank_cache_checked", set()):
                                self._rank_cache_checked = getattr(self, "_rank_cache_checked", set())
                                self._rank_cache_checked.add(nome.casefold())
                                cached = recent_abyss_rank(nome)
                                if cached:
                                    self.emit(("abyss_rank_cached",) + cached)
                            self.entity_names[self.own_entity] = nome
                            log("nickname decoded", nome)
                            self.emit(("nickname", nome))
                            flight = parse_profile_flight(payload, nome)
                            if flight:
                                self.emit(("flight_stamina", flight[0], flight[1]))
                            try:
                                _, at = read_varint(payload, 0)
                                at += 5
                                size, at = read_varint(payload, at)
                                classe = class_from_wire(payload[at + size + 2])
                                if classe:
                                    self.emit(("dps_classes", {nome: classe}))
                            except (IndexError, ValueError):
                                pass
                            if not self.party_names:
                                self.emit(("dps_party", [nome]))
                        else:
                            log("nickname ignored", "payload_len", len(payload),
                                "prefix", payload[:40].hex())
                    elif op == OP_PLAYER_NICKNAME:
                        player = parse_player_nickname(payload)
                        if player:
                            self.entity_names[player[0]] = player[1]
                            self.recent_monster_sources.pop(player[0], None)
                            self.emit(("pvp_attacker_name", player[0], player[1]))
                            health = parse_player_health(payload, player[1])
                            if health:
                                self.emit(("pvp_health", player[0], player[1], health[0], health[1]))
                            encoded_name = player[1].encode("utf-8")
                            name_marker = bytes((len(encoded_name),)) + encoded_name
                            name_at = payload.find(name_marker)
                            job_at = name_at + len(name_marker)
                            if name_at >= 0 and job_at < len(payload):
                                classe = class_from_wire(payload[job_at])
                                if classe:
                                    self.emit(("pvp_class", player[1], classe))
                            if player[0] == getattr(self, "pvp_target_pending", None):
                                self.pvp_target = player[0]
                                self.pvp_target_pending = None
                                self.emit(("pvp_target", player[1], health[0] if health else None))
                            # Layout de snapshot documentado pelo parser nickname.rs.
                            marker = payload.rfind(b"\xf4\xcb\x1f")
                            if marker >= 0:
                                for offset in range(marker + 11, len(payload) - 7):
                                    cp, trailing = struct.unpack_from("<II", payload, offset)
                                    if 1 <= cp <= 10_000_000 and trailing == 0:
                                        self.emit(("pvp_stats", player[1], cp))
                                        break
                    elif op == OP_PARTY_ROSTER:
                        details = parse_party_roster_details(payload)
                        def nome_jogador(nome):
                            texto = str(nome or "").strip()
                            if not texto or texto.upper() in {"ALL", "UNKNOWN", "NONE"}:
                                return False
                            alnum = sum(ch.isalnum() for ch in texto)
                            return alnum >= 2 and texto.count("|") < max(2, len(texto) // 2)
                        members = [detail[0] for detail in details if nome_jogador(detail[0])]
                        # Durante um teleport interno o jogo pode enviar um roster vazio ou parcial.
                        if not members:
                            # Roster vazio confirmado pelo jogo: fica solo para
                            # não continuar aceitando dano da PT anterior.
                            self.party_names = set()
                        elif len(members) == 1 and members[0] == self.own_name:
                            self.party_names = set(members)
                        elif (not self.party_names or self.party_unconfirmed or
                              len(members) >= len(self.party_names)):
                            self.party_names = set(members)
                        log("party roster", len(members), "after_tp", self.party_unconfirmed,
                            "party", len(self.party_names))
                        self.party_unconfirmed = False
                        classes = {name: classe for name, classe, _, _ in details if classe}
                        if classes:
                            self.emit(("dps_classes", classes))
                        for name, _, gear, power in details:
                            if nome_jogador(name) and (gear or power):
                                self.emit(("pvp_stats", name, power or None, gear or None))
                        shown = members
                        if self.own_name:
                            shown = [name for name in members if name.casefold() != self.own_name.casefold()]
                            shown.insert(0, self.own_name)
                        if shown:
                            self.emit(("dps_party", shown))
                    elif op in (OP_DAMAGE, OP_DOT):
                        hit = parse_damage(payload) if op == OP_DAMAGE else parse_dot_damage(payload)
                        if hit:
                            actor, target, amount, skill = hit
                            if (actor == self.own_entity and target != self.own_entity and
                                    target not in self.entity_names and
                                    skill // 10000 * 10000 not in HEAL_SKILL_BASES):
                                self.last_monster_combat = time.monotonic()
                                self.recent_monster_sources[target] = self.last_monster_combat + 30
                            # O intervalo inteiro de 2M--3M também contém golpes
                            # ofensivos. Só os prefixos confirmados como cura entram
                            # no contador de cura PvP.
                            duel_target = getattr(self, "pvp_target", None)
                            healing = skill // 10000 * 10000 in HEAL_SKILL_BASES
                            if healing:
                                if duel_target and actor == target == self.own_entity:
                                    self.emit(("pvp_duel_damage", duel_target, "cura_minha", round(amount * 0.8),
                                               self.own_name or "Você", skill))
                                elif duel_target and actor == target == duel_target:
                                    self.emit(("pvp_duel_damage", duel_target, "cura_inimiga", round(amount * 0.8),
                                               self.entity_names.get(actor, "Inimigo"), skill))
                                continue
                            if actor == self.own_entity:
                                player_name = self.entity_names.get(target, "")
                                if target != self.own_entity and target not in self.mob_codes:
                                    if player_name:
                                        self.last_pvp_combat = time.monotonic()
                                        mudou_alvo = self.pvp_target != target
                                        self.pvp_target = target
                                        self.pvp_target_pending = None
                                        if mudou_alvo:
                                            self.emit(("pvp_target", player_name, None))
                                    else:
                                        self.pvp_target_pending = target
                            duel_target = getattr(self, "pvp_target", None)
                            if target == self.own_entity and actor != self.own_entity and actor not in self.mob_codes:
                                if actor in self.entity_names:
                                    self.last_pvp_combat = time.monotonic()
                                self.emit(("pvp_attacker", actor, self.entity_names.get(actor, "")))
                                if actor in self.entity_names and not duel_target:
                                    self.pvp_target = actor
                                    duel_target = actor
                                    self.emit(("pvp_target", self.entity_names[actor], None))
                                elif actor not in self.entity_names and not duel_target:
                                    self.pvp_target_pending = actor
                            if duel_target and target == duel_target and actor == self.own_entity:
                                self.emit(("pvp_duel_damage", duel_target, "meu", amount))
                            elif duel_target and target == self.own_entity and actor == duel_target:
                                self.emit(("pvp_duel_damage", duel_target, "inimigo", amount))
                            owner = self.summon_owners.get(actor)
                            source_id = owner[0] if owner and owner[0] else actor
                            source_name = (owner[1] if owner and owner[1] else
                                           self.entity_names.get(source_id))
                            is_self = source_id == self.own_entity
                            if is_self and self.own_name:
                                source_name = self.own_name
                            golpe_da_pt = is_self or source_name in self.party_names
                            codigo_dg = self.mob_codes.get(target)
                            hp_maximo = self.boss_health.get(target, (0, 0))[1]
                            # Fire Temple pode omitir o spawn da Kromede. Nessa
                            # instância, a vida observada distingue o chefe final.
                            kromede_sem_spawn = (codigo_dg is None and self.zone_id == 600023
                                                  and target == self.current_boss
                                                  and 29_700_000 <= hp_maximo < 30_000_000)
                            if golpe_da_pt and (codigo_dg in DUNGEON_FINAL_BOSSES or kromede_sem_spawn):
                                self.dungeon_bosses_engaged.add(target)
                            if (target in self.boss_health and golpe_da_pt
                                    and target != self.own_entity and target not in self.entity_names):
                                self.boss_entities.add(target)
                            if (target in self.boss_entities and golpe_da_pt
                                    and self.current_boss not in (None, -1, target)
                                    and self.boss_health.get(self.current_boss, (0, 0))[0] <= 0
                                    and (self.mob_codes.get(target) in BOSS_NAMES_BY_NPC_ID
                                         or (target not in self.boss_health and self.current_boss not in self.boss_health))):
                                self.emit(("dps_reset",))
                                self.current_boss = target
                            if target in self.boss_entities and self.current_boss in (None, -1, target):
                                # Adds resistentes também podem ultrapassar o
                                # limite de vida de boss. Não troque de encontro
                                # a cada alvo: isso reiniciava o timer em 00:01.
                                if self.current_boss in (None, -1):
                                    if self.current_boss == -1 and \
                                            self.mob_codes.get(target) in BOSS_NAMES_BY_NPC_ID:
                                        self.emit(("dps_reset",))
                                        self.current_boss = target
                                    elif self.current_boss is None:
                                        self.current_boss = target
                                current, maximum = (self.boss_health.get(self.current_boss, (0, 0))
                                                    if target == self.current_boss else (0, 0))
                                # Sempre avisa a interface quando o alvo muda.
                                # Alguns chefes aparecem primeiro sem o pacote de
                                # vida; sem este evento o painel ficava preso no
                                # chefe anterior.
                                if maximum <= 0 and self.current_boss in self.boss_names:
                                    self.emit(("boss_health", 0, 0, self.boss_names[self.current_boss]))
                                if maximum > 0:
                                    current = max(0, current - amount)
                                    self.boss_health[self.current_boss] = (current, maximum)
                                    nome_boss = self.boss_names.get(self.current_boss, "")
                                    self.emit(("boss_health", current, maximum, nome_boss) if nome_boss else
                                              ("boss_health", current, maximum))
                            if source_name and golpe_da_pt:
                                self.emit(("dps_damage", source_name, amount))
                    elif op == OP_ZONE:
                        zone = parse_zone(payload)
                        if zone:
                            if zone[0] in (20, 23) and len(payload) >= 4:
                                self.emit(("abyss_instance", zone[0], struct.unpack_from("<I", payload)[0]))
                            if zone[0] != self.zone_id:
                                self.abyss_rewards.clear()
                                if self.zone_id is not None:
                                    self.emit(("dps_reset",))
                                self.boss_entities.clear()
                                self.dungeon_bosses_engaged.clear()
                                self.boss_health.clear()
                                self.boss_names.clear()
                                self.mob_codes.clear()
                                self.recent_monster_sources.clear()
                                self.ground_drops.clear()
                                self.recent_farm_events.clear()
                                self.current_boss = None
                                self.emit(("boss_health", 0, 0))
                                # O portal pode não reenviar o perfil local de imediato.
                                # Mantém o ator local até um novo 0x3336 substituí-lo.
                                self.entity_names = ({self.own_entity: self.own_name}
                                                     if self.own_entity is not None and self.own_name else {})
                                self.pvp_target = None
                                self.pvp_target_pending = None
                                self.emit(("pvp_target", "", None))
                            self.zone_id = zone[0]
                            # Teleport pode manter, trocar ou desfazer a PT, mas o
                            # jogo pode só reenviar o roster depois do chefe. Mantém
                            # a lista e deixa o próximo roster valer mesmo se menor.
                            self.party_unconfirmed = bool(self.party_names)
                            log("party zone", zone[0], "party", len(self.party_names))
                            if self.own_name:
                                # O jogo pode não repetir OP_NICKNAME depois de
                                # um TP. Reapresenta à interface o nome que esta
                                # conexão já confirmou.
                                self.emit(("nickname", self.own_name))
                                if not self.party_names:
                                    self.emit(("dps_party", [self.own_name]))
                            self.emit(("zone",) + zone)
                    elif op == OP_LOCAL_POSITION:
                        position = parse_local_position(payload, self.own_entity)
                        if position:
                            self.emit(("position",) + position)
                    elif op in (OP_EFFECT, OP_EFFECT_RENEWED):
                        position = parse_effect_position(payload, self.own_entity,
                                                         op == OP_EFFECT_RENEWED)
                        if position:
                            self.emit(("position",) + position)
                    elif op == OP_NPC_SPAWN:
                        owner = parse_summon_owner(payload)
                        if owner and owner[1]:
                            self.summon_owners[owner[0]] = (owner[1], owner[2])
                        mob = parse_npc_spawn(payload)
                        codigo = parse_npc_spawn_code(payload)
                        if codigo:
                            self.mob_codes[codigo[0]] = codigo[1]
                            nome = BOSS_NAMES_BY_NPC_ID.get(codigo[1])
                            if nome and codigo[0] in self.boss_entities:
                                self.boss_names[codigo[0]] = nome
                                if codigo[0] == self.current_boss:
                                    atual, maxima = self.boss_health.get(codigo[0], (0, 0))
                                    self.emit(("boss_health", atual, maxima, nome))
                        if mob:
                            self.emit(("mob_spawn",) + mob)
                    elif op == OP_REMAIN_HP:
                        flight = parse_flight_points(payload)
                        if flight and flight[0] == self.own_entity and any(v is not None for v in flight[1:]):
                            self.emit(("flight_stamina", flight[1], flight[2]))
                        resource = parse_resource_health(payload)
                        if resource and resource[0] in self.entity_names and resource[0] != self.own_entity:
                            actor_id, current_hp, maximum_hp = resource
                            if current_hp is not None or maximum_hp is not None:
                                self.emit(("pvp_resource", actor_id, self.entity_names[actor_id],
                                           current_hp, maximum_hp))
                        vida = parse_remain_hp(payload)
                        if vida:
                            target, current = vida
                            if target == self.own_entity or target == getattr(self, "pvp_target", None):
                                previous_hp = getattr(self, "_duel_hp", {}).get(target)
                                if not hasattr(self, "_duel_hp"):
                                    self._duel_hp = {}
                                self._duel_hp[target] = current
                                if (current == 0 and previous_hp is not None and previous_hp > 0
                                        and time.monotonic() - getattr(self, "last_pvp_combat", 0) < 20
                                        and (target == self.own_entity or target in self.entity_names)):
                                    self.emit(("pvp_defeated", "morte" if target == self.own_entity else "kill"))
                            if target == self.own_entity or (target in self.entity_names and target not in self.mob_codes):
                                if target == getattr(self, "pvp_target", None):
                                    self.emit(("pvp_target", self.entity_names[target], current))
                                continue
                            if current == 0 and target in self.dungeon_bosses_engaged:
                                self.dungeon_bosses_engaged.discard(target)
                                codigo = self.mob_codes.get(target)
                                dg = DUNGEON_FINAL_BOSSES.get(codigo)
                                if dg is None and codigo is None and self.zone_id == 600023:
                                    dg = "Fire Temple"
                                if dg:
                                    self.emit(("dungeon_completed", dg))
                            anterior = self.boss_health.get(target, (0, 0))
                            maximum = max(anterior[1], current)
                            # O pacote não traz o tipo de unidade. Vida alta ou
                            # o alvo atual do combate identificam o boss.
                            if current >= 500_000 or target == self.current_boss or target in self.boss_entities:
                                self.boss_health[target] = (current, maximum)
                                codigo = self.mob_codes.get(target)
                                if (codigo not in BOSS_NAMES_BY_NPC_ID and target not in self.boss_entities
                                        and target != self.current_boss):
                                    continue
                                self.boss_entities.add(target)
                                nome_boss = (BOSS_NAMES_BY_NPC_ID.get(codigo)
                                             or self.boss_names.get(target)
                                             or "")
                                self.boss_names[target] = nome_boss
                                anterior_boss = self.boss_health.get(self.current_boss, (0, 0))
                                if (self.current_boss not in (None, -1, target)
                                        and anterior_boss[0] <= 0
                                        and codigo in BOSS_NAMES_BY_NPC_ID):
                                    self.emit(("dps_reset",))
                                    self.current_boss = target
                                elif self.current_boss in (None, -1):
                                    if self.current_boss == -1 and codigo in BOSS_NAMES_BY_NPC_ID:
                                        self.emit(("dps_reset",))
                                        self.current_boss = target
                                    elif self.current_boss is None:
                                        self.current_boss = target
                                if target == self.current_boss:
                                    self.emit(("boss_health", current, maximum, nome_boss))
                                    log("boss hp", target, codigo or "?", current, maximum)
                    elif op == OP_NPC_REMOVE:
                        entity = parse_npc_remove(payload)
                        if entity is not None:
                            vida_removida = self.boss_health.get(entity)
                            self.summon_owners.pop(entity, None)
                            self.boss_entities.discard(entity)
                            self.boss_health.pop(entity, None)
                            self.boss_names.pop(entity, None)
                            if self.mob_codes.pop(entity, None) is not None:
                                self.recent_monster_sources[entity] = time.monotonic() + 30
                            self.dungeon_bosses_engaged.discard(entity)
                            if entity == self.current_boss:
                                # Só marca fim real quando a vida chegou a zero.
                                # Ao morrer/teleportar, o boss pode apenas sair
                                # do alcance do cliente e o DPS deve continuar.
                                self.current_boss = -1
                                self.emit(("boss_health", 0, 0))
                            self.emit(("mob_remove", entity))
            except Exception as e:
                log("frame:", type(e).__name__)


# ---------------------------------------------------------------- capture

def capture_filter(ports):
    filtro_portas = " or ".join(f"dst port {porta}" for porta in sorted(ports))
    return f"tcp and ({filtro_portas})" if filtro_portas else \
        "tcp and not port 443 and not port 80"


def run_sniffer(emit, stop_event=None):
    """Captures passively until stop_event is set; emits decoded events."""
    import psutil
    from scapy.all import IP, TCP, IPv6, AsyncSniffer, Raw, conf

    game_ports = set()
    decoder_ref = [None]
    connection_active = [False]
    ping_host = [None]

    def watch_game():
        while stop_event is None or not stop_event.is_set():
            try:
                pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "aion2.exe"}
                # Loopback peers are kept on purpose: ExitLag and similar boosters proxy
                # the game through 127.0.0.1, so that is where the plain stream shows up.
                conexoes = [c for c in psutil.net_connections(kind="tcp")
                            if c.pid in pids and c.raddr and c.raddr.port not in (80, 443)]
                ports = {c.laddr.port for c in conexoes}
                identidade = getattr(decoder_ref[0], "identity_port", None)
                candidatas = [c for c in conexoes if c.status == psutil.CONN_ESTABLISHED
                              and c.raddr.ip not in ("127.0.0.1", "::1")]
                principal = next((c for c in candidatas if c.laddr.port == identidade),
                                 candidatas[0] if candidatas else None)
                ping_host[0] = (principal.raddr.ip, principal.raddr.port) if principal else None
                game_ports.clear()
                game_ports.update(ports)
                connected = bool(ports)
                decoder_atual = decoder_ref[0]
                perdeu_identidade = (decoder_atual is not None and decoder_atual.own_name and
                                     (not connected or (decoder_atual.identity_port is not None and
                                                        decoder_atual.identity_port not in ports)))
                if perdeu_identidade:
                    decoder_atual.own_entity = None
                    decoder_atual.pending_field_board = None
                    decoder_atual.own_name = None
                    decoder_atual.market_offer_items.clear()
                    decoder_atual.recent_market_gains.clear()
                    decoder_atual.ground_drops.clear()
                    decoder_atual.recent_farm_events.clear()
                    decoder_atual.identity_port = None
                    decoder_atual.abyss_progress = None
                    decoder_atual.abyss_rewards.clear()
                    decoder_atual.party_names.clear()
                    decoder_atual.entity_names.clear()
                    emit(("flight_stamina", None, None))
                    emit(("identity_reset",))
                if decoder_atual is not None and not connected:
                    decoder_atual.reset_connection()
                connection_active[0] = connected
                emit(("conn", bool(ports)))
            except Exception as e:
                log("psutil:", e)
            time.sleep(2)

    threading.Thread(target=watch_game, daemon=True).start()
    def medir_ping():
        import socket
        import subprocess
        import re
        while stop_event is None or not stop_event.is_set():
            host = ping_host[0]
            valor = None
            if host:
                try:
                    cmd = ["ping", "-n", "1", "-w", "900", host[0]]
                    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    resposta = subprocess.run(cmd, capture_output=True, timeout=3,
                                              creationflags=flags)
                    texto = resposta.stdout.decode("utf-8", errors="replace")
                    match = re.search(r"[=<]\s*(\d+)\s*ms", texto, re.I)
                    if resposta.returncode == 0 and match:
                        valor = int(match.group(1))
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if valor is None:
                    inicio = time.perf_counter()
                    try:
                        with socket.create_connection(host, timeout=0.9):
                            valor = max(1, round((time.perf_counter() - inicio) * 1000))
                    except OSError:
                        pass
            if host != ping_host[0]:
                valor = None
            emit(("game_ping", valor))
            if stop_event is not None and stop_event.wait(5):
                return
            if stop_event is None:
                time.sleep(5)

    threading.Thread(target=medir_ping, daemon=True).start()
    # Aguarda a conexão do jogo antes de abrir o Npcap. Capturar todo o TCP de
    # todas as interfaces causava um pico grande ao iniciar o contador.
    limite_portas = time.monotonic() + 8.0
    while not game_ports and time.monotonic() < limite_portas:
        if stop_event is not None and stop_event.wait(0.2):
            return
        time.sleep(0.2) if stop_event is None else None
    portas_capturadas = set(game_ports)
    decoder = Decoder(emit, INVENTORY_STATE_FILE)
    decoder_ref[0] = decoder
    lock = threading.Lock()
    recent_packets = {}

    def on_packet(p):
        if TCP in p and p[TCP].dport in game_ports:
            src = p[IP].src if IP in p else p[IPv6].src if IPv6 in p else ""
            conn = (src, p[TCP].sport, p[TCP].dport)
            if int(p[TCP].flags) & 2:
                with lock:
                    decoder.streams.pop(conn, None)
                    decoder.ready = False
            if Raw not in p:
                return
            data = bytes(p[Raw].load)
            fingerprint = (src, p[TCP].sport, p[TCP].dport, p[TCP].seq,
                           hashlib.blake2b(data, digest_size=8).digest())
            with lock:
                now = time.monotonic()
                if fingerprint in recent_packets and now - recent_packets[fingerprint] < 10:
                    return  # mesma mensagem vista em duas interfaces (VPN/loopback)
                recent_packets[fingerprint] = now
                if len(recent_packets) > 4000:
                    recent_packets.clear()
                decoder.segment(conn, p[TCP].seq, data)

    # One sniffer per interface: a single multi-interface sniff polls them in turn on
    # Windows and falls far behind the game. The Npcap loopback adapter is included so
    # proxied (ExitLag) sessions are seen too.
    def abrir_sniffers(portas):
        abertos = []
        for iface in conf.ifaces.values():
            if not iface.ip:
                continue
            try:
                s = AsyncSniffer(iface=iface.network_name, filter=capture_filter(portas),
                                 prn=on_packet, store=False)
                s.start()
                abertos.append(s)
            except Exception as e:
                log("sniffer", iface.name, e)
        return abertos

    def fechar_sniffers(abertos):
        for s in abertos:
            if s.running:
                s.stop()

    sniffers = abrir_sniffers(portas_capturadas)
    if not sniffers:
        raise RuntimeError("no interface could be opened")
    try:
        while stop_event is None or not stop_event.wait(0.5):
            novas = set(game_ports) - portas_capturadas
            if novas:
                # Portais podem trocar a conexão do jogo. Os sniffers novos abrem
                # antes de fechar os antigos; on_packet descarta o que vier em dobro.
                abertos = abrir_sniffers(portas_capturadas | novas)
                if abertos:
                    portas_capturadas |= novas
                    log("capture ports", sorted(portas_capturadas))
                    antigos, sniffers = sniffers, abertos
                    threading.Thread(target=fechar_sniffers, args=(antigos,),
                                     daemon=True).start()
            if not any(s.running for s in sniffers):
                raise RuntimeError("captura Npcap parou em todas as interfaces")
    finally:
        fechar_sniffers(sniffers)


# ---------------------------------------------------------------- progress

class Tracker:
    """Per-pet level and souls toward the next level, mirroring the server.
    The server stops counting at max level, so overflow souls go to `extra`."""

    def __init__(self, path=STATE_FILE):
        self.path = path
        self.levels, self.points, self.extra = {}, {}, {}
        self.recent = []    # pet ids, most recent soul first
        self.synced = None  # time of the last full state from the server
        self.load()

    def load(self):
        for path in (self.path, LEGACY_STATE_FILE):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                break
            except (OSError, ValueError):
                continue
        else:
            return
        ints = lambda m: {int(k): v for k, v in m.items()}
        self.levels, self.points = ints(d.get("levels", {})), ints(d.get("points", {}))
        self.extra = ints(d.get("extra", {}))
        self.recent = d.get("recent", [])
        self.synced = d.get("synced")

    def save(self):
        d = {"levels": self.levels, "points": self.points, "extra": self.extra,
             "recent": self.recent, "synced": self.synced}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, self.path)

    def on_event(self, ev):
        if ev[0] == "state":
            self.levels, self.points = dict(ev[1]), dict(ev[2])
            self.synced = time.strftime("%m/%d %H:%M")
        elif ev[0] == "gain":
            _, pid, amount = ev
            self.add_points(pid, amount)
            if pid in self.recent:
                self.recent.remove(pid)
            self.recent.insert(0, pid)
            del self.recent[30:]

    def add_points(self, pid, amount):
        level = self.levels.get(pid, 0)
        if level >= MAX_LEVEL:
            self.extra[pid] = self.extra.get(pid, 0) + amount
            return
        pts = self.points.get(pid, 0) + amount
        while level < MAX_LEVEL and pts >= REQ[level]:
            pts -= REQ[level]
            level += 1
        if level >= MAX_LEVEL and pts:
            self.extra[pid] = self.extra.get(pid, 0) + pts
            pts = 0
        self.levels[pid], self.points[pid] = level, pts
