from __future__ import annotations

import functools
import math
import re
import statistics
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .analytics import compute_csi_present_value
from .models import AlertCandidate
from .stores_catalog import get_store_fulfillment_tier
from .country import COUNTRY, LOCAL_CURRENCY, money

KNOWN_BRANDS: tuple[str, ...] = (
    "samsung", "motorola", "apple", "xiaomi", "redmi", "poco", "realme", "oppo", "honor",
    "lg", "tcl", "philips", "sony", "hisense", "noblex", "philco", "bgh", "hitachi", "rca",
    "sansei", "kodak", "hyundai", "kanji", "enova", "quint", "jvc", "panasonic", "sharp",
    "lenovo", "hp", "asus", "acer", "dell", "msi", "gigabyte", "asrock", "zotac", "pny",
    "palit", "sapphire", "xfx", "powercolor", "inno3d", "galax", "amd", "intel", "nvidia",
    "nintendo", "playstation", "xbox", "valve", "jbl", "bose", "sennheiser", "audiotechnica",
    "logitech", "hyperx", "razer", "corsair", "redragon", "steelseries", "kingston", "crucial",
    "sandisk", "seagate", "toshiba", "viewsonic", "benq", "aoc", "exo", "gfast", "bangho",
    "epson", "canon", "nikon", "dji", "gopro", "insta360", "whirlpool", "drean", "patrick", "gafa",
    "midea", "carrier", "surrey", "electrolux", "atma", "liliana", "oster", "moulinex",
    "nespresso", "delonghi", "braun", "garmin", "huawei", "zte", "nubia", "infinix",
    # Electronic music, synths, drum machines, modular, MIDI, DJ & studio
    "korg", "roland", "moog", "arturia", "elektron", "behringer", "novation", "akai",
    "yamaha", "sequential", "oberheim", "nord", "teenageengineering", "ericasynths",
    "makenoise", "doepfer", "intellijel", "waldorf", "asm", "modal", "dreadbox", "soma",
    "bastl", "sonicware", "polyend", "1010music", "studiologic", "kurzweil", "casio",
    "kawai", "alesis", "maudio", "nektar", "nativeinstruments", "ableton", "pioneer",
    "denon", "numark", "reloop", "allenheath", "soundcraft", "mackie", "presonus",
    "focusrite", "universalaudio", "audient", "ssl", "motu", "rme", "steinberg", "tascam",
    "zoom", "krk", "adam", "genelec", "kali", "focal", "dynaudio", "ikmultimedia",
    "midiplus", "mvave", "cme", "donner", "avatar", "medeli", "nux", "cherub",
    # Guitar & bass pedals and multi-effects
    "boss", "strymon", "ehx", "mxr", "dunlop", "tcelectronic", "tchelicon", "walrus",
    "jhs", "eventide", "chasebliss", "earthquaker", "keeley", "line6", "neuraldsp",
    "headrush", "kemper", "fractal", "hotone", "valeton", "mooer", "joyo", "caline",
    "mosky", "flamma", "sonicake", "digitech", "dod", "wampler", "catalinbread", "meris",
    "hologram", "empress", "sourceaudio", "obne", "deathbyaudio", "redpanda", "darkglass",
    "tech21", "fulltone", "xotic", "zvex", "wayhuge", "morley", "vox", "marshall", "fender",
    "orange", "ibanez", "maxon", "proco", "carlmartin", "trex", "suhr", "friedman",
    "bogner", "revv", "blackstar", "biyang", "kokko", "rowin", "sonomatic", "dedalo",
    "maza", "cluster", "bsq", "shure", "akg", "beyerdynamic", "rode", "neumann", "samson",
    # Power tools, workshop & home improvement
    "bosch", "dewalt", "makita", "milwaukee", "stanley", "blackdecker", "einhell", "lusqtoff",
    "skil", "metabo", "hikoki", "dremel", "karcher", "stihl", "husqvarna", "bremen", "bahco",
    "crossmaster", "gamma", "dowenpagio", "hamilton", "ingco", "wokin", "daewoo", "tramontina",
    # 3D printing, watches, LEGO/collectibles, grills, ergonomic chairs, photo/lighting & skate/outdoor
    "bambulab", "creality", "anycubic", "elegoo", "prusa", "flashforge", "artillery", "qidi",
    "voron", "mingda", "hellbot", "snapmaker", "phrozen", "sovol", "flsun", "twotrees", "biqu",
    "seiko", "tissot", "citizen", "bulova", "swatch", "orient", "timex", "festina", "fossil",
    "victorinox", "tommyhilfiger", "colmi",
    "lego", "funko", "playmobil", "hasbro", "mattel", "bandai", "ravensburger", "devir",
    "tromen", "kamado", "weber", "chulengo", "erasmo", "dxracer", "cougar", "secretlab", "noblechairs",
    "godox", "ulanzi", "aputure", "amaran", "nanlite", "zhiyun", "smallrig", "manfrotto", "boya",
    "sigma", "tamron", "fujifilm", "olympus", "leica",
    "segway", "ninebot", "quiksilver", "ripcurl", "volcom", "billabong", "dcshoes", "oakley", "rayban",
    # Sports, sneakers, outdoor, bikes & watches
    "nike", "adidas", "puma", "underarmour", "asics", "fila", "topper", "newbalance", "reebok",
    "vans", "converse", "salomon", "merrell", "columbia", "thenorthface", "montagne", "skechers",
    "mizuno", "brooks", "hoka", "saucony", "diadora", "umbro", "kappa", "olympikus", "coleman",
    "contigo", "doite", "waterdog", "venzo", "raleigh", "vairo", "olmo", "topmega", "firebird",
    "slp", "nordic", "trek", "specialized", "giant", "scott", "amazfit", "polar", "suunto", "coros",
    # Tires & automotive
    "michelin", "bridgestone", "pirelli", "goodyear", "continental", "firestone", "hankook",
    "yokohama", "kumho", "fate", "bfgoodrich", "falken", "toyo", "nexen", "mirage", "westlake",
    "linglong", "triangle", "corven", "moura", "willard", "acdelco", "heliar", "varta",
    # Premium spirits & wines
    "johnniewalker", "chivas", "jackdaniels", "jameson", "ballantines", "glenfiddich", "glenlivet",
    "macallan", "singleton", "talisker", "lagavulin", "laphroaig", "ardbeg", "jimbeam",
    "makersmark", "wildturkey", "bulleit", "woodford", "buchanans", "oldparr", "dewars",
    "whitehorse", "jagermeister", "beefeater", "tanqueray", "bombay", "hendricks", "absolut",
    "greygoose", "belvedere", "smirnoff", "branca", "campari", "aperol", "catena", "rutini",
    "zuccardi", "salentein", "trumpeter", "chandon",
    # High-ticket kitchen, coffee & robot vacuums
    "kitchenaid", "peabody", "ultracomb", "smartlife", "yelmo", "roborock", "irobot", "roomba",
    "eufy", "dreame", "bissell", "dyson", "dolcegusto",
    # Budget / clone / 3P accessory brands (prevent brand hijacking by cloned model names)
    "demonfx", "synido", "syx", "dehuka", "latercase", "spigen", "cuvave", "lekato",
    "ammoon", "dolamo", "kmise", "aroma", "azorb", "tecno", "forgetech", "warmaudio",
    "fluidaudio", "argomtech", "nisuta", "noganet", "gadnic", "ranser", "nex",
)

BRAND_PHRASE_ALIASES: tuple[tuple[str, str], ...] = (
    ("electro harmonix", "ehx"),
    ("electroharmonix", "ehx"),
    ("tc electronic", "tcelectronic"),
    ("tc helicon", "tchelicon"),
    ("line 6", "line6"),
    ("neural dsp", "neuraldsp"),
    ("universal audio", "universalaudio"),
    ("teenage engineering", "teenageengineering"),
    ("erica synths", "ericasynths"),
    ("make noise", "makenoise"),
    ("native instruments", "nativeinstruments"),
    ("allen heath", "allenheath"),
    ("allen and heath", "allenheath"),
    ("solid state logic", "ssl"),
    ("ik multimedia", "ikmultimedia"),
    ("m audio", "maudio"),
    ("m vave", "mvave"),
    ("audio technica", "audiotechnica"),
    ("chase bliss", "chasebliss"),
    ("earthquaker devices", "earthquaker"),
    ("source audio", "sourceaudio"),
    ("old blood noise", "obne"),
    ("old blood", "obne"),
    ("death by audio", "deathbyaudio"),
    ("red panda", "redpanda"),
    ("way huge", "wayhuge"),
    ("carl martin", "carlmartin"),
    ("tech 21", "tech21"),
    ("pro co", "proco"),
    ("t rex", "trex"),
    ("dave smith", "sequential"),
    ("pioneer dj", "pioneer"),
    ("alphatheta", "pioneer"),
    ("jim dunlop", "dunlop"),
    ("cry baby", "dunlop"),
    ("crybaby", "dunlop"),
    ("walrus audio", "walrus"),
    ("jhs pedals", "jhs"),
    ("mosky audio", "mosky"),
    ("kali audio", "kali"),
    ("adam audio", "adam"),
    ("warm audio", "warmaudio"),
    ("fluid audio", "fluidaudio"),
    ("maza fx", "maza"),
    ("eqd", "earthquaker"),
    ("obne", "obne"),
    ("sansamp", "tech21"),
    ("ampero", "hotone"),
    # New verticals multi-word brands
    ("bambu lab", "bambulab"),
    ("tommy hilfiger", "tommyhilfiger"),
    ("rip curl", "ripcurl"),
    ("dc shoes", "dcshoes"),
    ("ray ban", "rayban"),
    ("under armour", "underarmour"),
    ("new balance", "newbalance"),
    ("the north face", "thenorthface"),
    ("black decker", "blackdecker"),
    ("black and decker", "blackdecker"),
    ("dowen pagio", "dowenpagio"),
    ("johnnie walker", "johnniewalker"),
    ("jack daniels", "jackdaniels"),
    ("jack daniel", "jackdaniels"),
    ("jim beam", "jimbeam"),
    ("makers mark", "makersmark"),
    ("wild turkey", "wildturkey"),
    ("old parr", "oldparr"),
    ("de longhi", "delonghi"),
    ("dolce gusto", "dolcegusto"),
    ("g shock", "casio"),
    ("kitchen aid", "kitchenaid"),
)

STOPWORDS: set[str] = {
    "de", "del", "la", "el", "los", "las", "para", "con", "sin", "en", "por", "un", "una",
    "y", "o", "a", "al", "tv", "smart", "led", "celular", "smartphone", "liberado", "notebook",
    "laptop", "monitor", "placa", "video", "procesador", "consola", "auricular", "auriculares",
    "negro", "blanco", "gris", "azul", "rojo", "verde", "plata", "silver", "black", "white",
    "gray", "grey", "gold", "dorado", "rosa", "violeta", "naranja", "beige", "titanio",
    "titanium", "pulgadas", "pulg", "full", "hd", "fhd", "uhd", "4k", "5g", "4g", "wifi",
    "bluetooth", "bt", "usb", "hdmi", "gaming", "gamer", "nuevo", "nueva", "original",
    "oficial", "argentina", "ar", "version", "edicion", "edition", "color", "serie", "series",
    "windows", "android", "google", "free", "dos", "ssd", "ram", "ddr4", "ddr5", "nvme",
    # Music gear generic descriptor stopwords
    "sintetizador", "sintetizadores", "sinte", "synth", "pedal", "pedales", "pedalera",
    "pedaleras", "efecto", "efectos", "guitarra", "guitarras", "bajo", "bajos", "teclado",
    "teclados", "controlador", "controladores", "caja", "maquina", "ritmo", "ritmos",
    "analogico", "analogica", "digital", "hibrido", "hibrida", "polifonico", "monofonico",
    "portatil", "portable", "estudio", "grabacion", "profesional", "musica", "musical",
    "instrumento", "instrumentos", "teclas", "notas", "preventa", "envio", "gratis",
    "cuotas", "audio", "interfaz", "interface", "sonido", "multiefecto", "multiefectos",
}

ACCESSORY_WORDS: set[str] = {
    "funda", "carcasa", "vidrio", "templado", "film", "protector", "hidrogel", "soporte",
    "brazo", "mochila", "maletin", "cable", "adaptador", "cargador", "estuche", "correa",
    "malla", "remoto", "pilas", "repuesto", "cabezal", "cuchilla", "bolsa", "pad", "mousepad",
    "sticker", "skin", "grip", "base", "cooler", "control", "joystick", "dualsense", "juego",
    "game", "volante", "kit", "instalacion", "mensula", "mensulas", "cano", "filtro",
    "burlete", "estante", "cajon", "organizador", "limpiador", "riser", "waterblock", "bloque",
    "hub", "dock", "gift", "card", "suscripcion", "garantia", "seguro", "service", "prueba",
    "test", "aro", "tripode", "lampara", "foco", "tira", "antena", "caddy", "sintonizadora",
    "sintonizador", "sodimm", "bisagra", "bateria", "auricular", "auriculares", "headset",
    "microfono", "teclado", "mouse", "parlante", "webcam", "camara", "remastered", "adventures",
    "edition", "fisico", "cover", "cubierta", "cubiertas", "silicone", "silicona", "hardshell",
    "cobertor", "deflector", "armado", "folio", "sleeve", "case", "bumper", "pouch", "tennis",
    "fever", "mario", "zelda", "fifa", "ea", "fc", "spider", "wolverine",
    "ventilador", "enfriamiento", "cooling", "latercase", "compatible",
}

USED_CONDITION_WORDS: frozenset[str] = frozenset({
    "usado", "usada", "usados", "usadas", "reacondicionado", "reacondicionada",
    "refurbished", "outlet", "exhibicion", "seminuevo", "seminueva",
})

MUSIC_ACCESSORY_WORDS: set[str] = {
    "funda", "estuche", "bolso", "mochila", "maletin", "soporte", "atril", "cable", "cables",
    "interpedal", "adaptador", "transformador", "fuente", "parche", "parches", "palillo",
    "palillos", "baqueta", "baquetas", "banqueta", "cuerda", "cuerdas", "encordado", "pua",
    "puas", "correa", "correas", "software", "licencia", "vsti", "plugin", "plugins", "manual",
    "libro", "revista", "repuesto", "pilas", "conector", "fichas", "ficha", "clamps", "clamp",
    "sordina", "llave", "escobilla", "escobillas", "cubierta", "decksaver", "cobertor",
    "case", "sleeve", "bolsa", "footswitch", "combo", "bundle",
}

MUSIC_DRUM_MODELS: tuple[str, ...] = (
    "tr 8s", "tr 6s", "tr 08", "tr 09", "tr 06", "roland tr 8", "mc 101", "mc 707", "sp 404",
    "sh 4d", "volca drum", "volca beats", "volca sample", "volca kick", "electribe",
    "drumlogue", "behringer rd 6", "behringer rd 8", "behringer rd 9", "lmdrum", "lm drum",
    "drumbrute", "digitakt", "syntakt", "analog rytm", "octatrack", "model samples",
    "model cycles", "mpc one", "mpc live", "mpc x", "mpc key", "mpc studio", "mpc sample",
    "circuit rhythm", "circuit tracks", "ep 133", "po 33", "po 12", "po 32", "lofi 12",
    "smpltrek", "polyend play", "polyend tracker", "perkons", "pulsar 23", "moog dfam",
    "maschine", "alesis sr16", "alesis sr 16", "alesis sr18", "alesis sr 18", "uno drum",
    "roland td 07", "roland td 17", "roland td 27", "nitro mesh", "nitro max",
    "surge mesh", "command mesh", "dtx402", "dtx452", "dtx6k",
)

MUSIC_SYNTH_MODELS: tuple[str, ...] = (
    "minilogue", "monologue", "korg prologue", "opsix", "wavestate", "modwave", "multipoly",
    "multi poly", "microkorg", "korg ms 20", "arp odyssey", "behringer odyssey", "nts 1", "nts 3",
    "volca keys", "volca bass", "volca fm", "volca nubass", "volca modular", "microfreak",
    "minifreak", "minibrute", "microbrute", "matrixbrute", "polybrute", "astrolab",
    "moog subsequent", "moog grandmother", "moog matriarch", "subharmonicon", "mother 32",
    "moog mavis", "moog labyrinth", "behringer td 3", "roland tb 3", "roland tb 03",
    "ju 06", "jx 08", "jp 08", "roland juno", "roland jupiter", "roland gaia",
    "roland fantom", "xps 10", "xps 30", "jd xi", "digitone", "analog four", "hydrasynth",
    "sequential prophet", "prophet 5", "prophet 6", "prophet 10", "prophet rev2",
    "take 5", "teo 5", "ob 6", "ob x8", "bass station", "novation summit", "novation peak",
    "minitaur", "behringer crave", "behringer neutron", "behringer proton", "behringer model d",
    "behringer poly d", "behringer pro 1", "behringer pro 800", "behringer kobol",
    "deepmind", "behringer ms 1", "behringer monopoly", "behringer 2600", "arp 2600",
    "behringer grind", "behringer spice", "behringer edge", "ub xa", "syncussion",
    "teenage engineering op 1", "op z", "op xy", "yamaha reface", "yamaha modx",
    "yamaha montage", "nord lead", "nord wave", "nord stage", "nord electro", "waldorf blofeld",
    "dreadbox typhon", "dreadbox nyx", "dreadbox erebus", "make noise strega", "0 coast",
    "lyra 8", "korg kronos", "korg nautilus", "korg kross", "korg krome", "kingkorg",
    "uno synth", "modal skulpt", "modal cobalt", "modal argon",
)

MUSIC_PEDAL_MODELS: tuple[str, ...] = (
    "hx stomp", "line 6 helix", "line6 helix", "hx effects", "pod go", "quad cortex",
    "nano cortex", "hotone ampero", "valeton gp 200", "valeton gp 100", "nux mg 30",
    "nux mg 300", "nux mg 400", "boss gt 1000", "boss gt 1", "boss me 90", "boss me 80",
    "boss ir 2", "boss ir 200", "boss dd 8", "boss dd 3", "boss dd 200", "boss dd 500",
    "boss rv 6", "boss rv 200", "boss rv 500", "boss rc 1", "boss rc 5", "boss rc 500",
    "boss rc 505", "boss ds 1", "boss ds 2", "boss sd 1", "boss bd 2", "boss mt 2",
    "boss hm 2", "boss ce 2w", "boss ch 1", "boss tu 3", "boss oc 5", "boss cs 3",
    "boss ns 2", "boss ge 7", "boss bf 3", "boss tr 2", "boss sy 1", "bigsky", "big sky",
    "bluesky", "blue sky", "strymon timeline", "strymon mobius", "el capistan",
    "strymon flint", "strymon deco", "strymon volante", "cloudburst", "nightsky", "zelzah",
    "strymon iridium", "big muff", "small clone", "small stone", "holy grail", "ehx canyon",
    "oceans 11", "pitch fork", "soul food", "memory man", "memory boy", "memory toy",
    "nano pog", "micro pog", "carbon copy", "phase 90", "phase 95", "dyna comp", "micro amp",
    "tubescreamer", "tube screamer", "ibanez ts9", "ts808", "hall of fame", "tc flashback",
    "ditto looper", "polytune", "eventide h90", "eventide blackhole", "microcosm",
    "chroma console", "earthquaker plumes", "dispatch master", "afterneath", "morning glory",
    "jhs packrat", "jhs bonsai", "muffuletta", "walrus julianna", "sansamp", "microtubes",
    "cry baby", "crybaby", "digitech whammy", "zoom g1x", "zoom g2x", "zoom g3n",
    "zoom ms 50g", "ms 70cdr", "headrush", "tonex", "tc plethora", "katana go",
)

MUSIC_MIDI_STUDIO_MODELS: tuple[str, ...] = (
    "keystep", "beatstep", "minilab", "keylab", "microlab", "launchkey", "launchpad",
    "launch control", "sl mkiii", "mpk mini", "mpk249", "mpk261", "apc40", "apc mini",
    "apc64", "mpd218", "mpd226", "ableton push", "push 3", "push 2", "komplete kontrol",
    "m audio oxygen", "oxygen pro", "keystation", "hammer 88", "nektar impact", "ddj flx",
    "ddj rev", "ddj 400", "ddj 200", "xdj xz", "xdj rx", "cdj 3000", "opus quad", "traktor",
    "focusrite scarlett", "scarlett solo", "scarlett 2i2", "scarlett 4i4", "scarlett 18i",
    "clarett", "universal audio volt", "volt 276", "volt 476", "apollo twin", "apollo solo",
    "audient id", "audient evo", "ssl 2", "ssl2", "rme babyface", "umc202", "umc204",
    "umc404", "umc1820", "minifuse", "audiofuse", "krk rokit", "yamaha hs5", "yamaha hs7",
    "yamaha hs8", "kali lp 6", "kali lp 8", "adam t5v", "adam t7v", "adam a7v",
    "presonus eris", "m audio bx5", "m audio bx8", "tascam model 12", "tascam model 16",
    "tascam model 24", "zoom l 8", "zoom l 12", "zoom h4n", "zoom h5", "zoom h6",
    "m vave", "mvave", "midimix", "akai lpd8", "akai lpk25",
)

MUSIC_NAMED_MODEL_TOKENS: frozenset[str] = frozenset({
    "minilogue", "monologue", "prologue", "opsix", "wavestate", "modwave", "multipoly",
    "microkorg", "microfreak", "minifreak", "minibrute", "microbrute", "matrixbrute",
    "polybrute", "astrolab", "digitakt", "digitone", "syntakt", "octatrack", "grandmother",
    "matriarch", "subharmonicon", "subsequent", "minitaur", "mavis", "labyrinth",
    "crave", "neutron", "proton", "grind", "spice", "edge", "deepmind", "odyssey",
    "hydrasynth", "prophet", "kronos", "nautilus", "kross", "krome", "kingkorg",
    "electribe", "drumlogue", "drumbrute", "maschine", "circuit", "reface", "modx",
    "montage", "blofeld", "typhon", "erebus", "strega", "perkons", "dfam", "deluge",
    "keystep", "beatstep", "minilab", "keylab", "microlab", "launchkey", "launchpad",
    "oxygen", "keystation", "scarlett", "clarett", "minifuse", "audiofuse", "rokit",
    "eris", "babyface", "traktor", "bigsky", "bluesky", "timeline", "mobius", "iridium",
    "flint", "deco", "cloudburst", "nightsky", "zelzah", "whammy", "tubescreamer",
    "polytune", "flashback", "ditto", "canyon", "microcosm", "plumes", "afterneath",
    "blackhole", "ampero", "helix", "crybaby", "bigmuff", "carboncopy", "holygrail",
    "smallclone", "smallstone", "soulfood", "pitchfork", "memoryman", "sansamp",
    "microtubes", "julianna", "packrat", "bonsai", "muffuletta", "tonex", "plethora",
    "headrush", "valeton", "juno", "jupiter", "fantom", "gaia", "summit", "peak",
    "nts", "tsmini", "grandcanyon", "tonexone", "tonexcab", "amperoone", "amperoii",
    "helixcontrol", "soulpog", "amperoswitch", "amperocontrol", "amperopress",
})

_MUSIC_KEY_COUNT_RE = re.compile(r"\b(25|32|37|49|61|73|76|88)\s*(?:teclas?|keys?|notas?)\b")
_MUSIC_MK_RE = re.compile(
    r"\b(mk\s*[234]|mk\s*ii|mk\s*iii|mk\s*iv|v[234]|gen\s*[234]|2nd|3rd|4th|2da|3ra|4ta)\b"
)
_MUSIC_TWO_TOKEN_PREFIXES: frozenset[str] = frozenset({
    "tr", "mc", "sp", "sh", "td", "tb", "rd", "ju", "jx", "jp", "jd", "ms", "ds", "dd",
    "rv", "rc", "sd", "bd", "mt", "hm", "ce", "ch", "tu", "oc", "cs", "ns", "ge", "bf",
    "mg", "gp", "gt", "me", "ir", "hx", "ts", "op", "ep", "po", "nts", "xps", "pro",
    "ub", "ddj", "xdj", "cdj", "mpk", "mpc", "apc", "mpd", "volca", "scarlett", "volt",
    "minilab", "keylab", "keystep", "beatstep", "launchkey", "launchpad", "rokit",
    "umc", "evo", "id", "ssl", "lp", "hs", "bx", "cr", "sr", "pm", "g1x", "g2x", "ms",
    "phase", "oceans", "h", "model", "poly", "mother", "take", "teo", "ob", "rev",
    "smk", "emp", "lpd", "lpk", "pod", "push", "nano", "quad", "ampero", "katana",
    "mp", "fs", "gcb", "db", "jh", "ec", "rp", "tonex", "eris", "clarett",
})

_MODEL_CODE_RE = re.compile(r"^(?=.*[a-z])(?=.*\d)[a-z0-9]{2,}$")
_UNIT_TOKEN_RE = re.compile(
    r"^(?:\d+(?:gb|tb|hz|khz|mhz|ghz|mah|mp|kg|gr|g|cm|mm|w|watts?|v|va|btu|lts?|ml|cc|rpm|db|ohm|hs|h|frig)"
    r"|g?ddr\d+[a-z]?|pcie\d+|usb\d+[a-z]?|wifi\d+[a-z]?|bt\d+|hdmi\d+|dp\d+|gen\d+|[248]k|[345]g)$"
)
_CLONE_CLAUSE_RE = re.compile(
    r"\b(?:basado\s+en|inspirado\s+en|clon(?:\s+de|\s+del)?|clone(?:\s+of)?|copia\s+de|replica\s+de|imitacion\s+de)\b.*$"
)
_CASE_SUFFIX_RE = re.compile(r"\b[a-z]{3,}case\b")
_GPU_NUM_RE = re.compile(r"\b(rtx|gtx|rx)\s*(\d{3,4})\s*(ti|super|xt|xtx)?\b")
_CPU_MODEL_RE = re.compile(
    r"\b(?:ryzen\s*[3579]|core\s*(?:i[3579]|ultra\s*[579]))\s*(\d{4,5}[a-z0-9]{0,3})\b"
)
_TV_INCH_RE = re.compile(
    r"(?<!hz\s)(?<!\dhz)\b(22|23|24|25|27|28|29|32|34|38|40|42|43|45|48|49|50|55|58|60|65|70|75|77|83|85|86|97|98|100)\b(?!\s*(?:hz|khz|mhz|w|watts?|gb|tb|mm|cm|l|lt|lts|ml|cc|kg|v|va|a|hs|h|cuotas?))"
)
_TV_INCH_ANCHORED_RE = re.compile(
    r"\b(22|23|24|25|27|28|29|32|34|38|40|42|43|45|48|49|50|55|58|60|65|70|75|77|83|85|86|97|98|100)\s*(?:pulgadas|pulg|inches|inch|in|''|\")"
)
_CAPACITY_RE = re.compile(r"\b(\d{1,4})\s*(gb|tb|ssd)\b")
_PHONE_CAP_SLASH_A_RE = re.compile(r"\b(32|64|128|256|512)\s*[/+]\s*(2|3|4|6|8|12|16)\s*(?:gb)?\b")
_PHONE_CAP_SLASH_B_RE = re.compile(r"\b(2|3|4|6|8|12|16)\s*[/+]\s*(32|64|128|256|512)\s*(?:gb)?\b")
_CLARETT_PRE_RE = re.compile(r"\b(2|4|8|octo)\s*pre\b")
_ERIS_MODEL_RE = re.compile(r"\beris\s+(studio|pro|sub|e)?\s*(3\s*5|4\s*5|[345678]|10)\b")
_MONITOR_PAIR_RE = re.compile(r"\b(?:el\s+par|por\s+par|par\s+de|par|x\s*2|2\s*x)\b")
_MONITOR_UNIT_RE = re.compile(r"\b(?:por\s+unidad|x\s+unidad|unidad|individual|c\s*u)\b")

# New verticals extractors (strictly prevent cross-size / cross-variant false positives)
_LEGO_SET_RE = re.compile(r"\b((?:10|21|31|40|41|42|43|60|71|75|76|77)\d{3})\b")
_LENS_FOCAL_RE = re.compile(r"\b(\d{2,3}(?:\s*-\s*\d{2,3})?)\s*mm\b")
_SPIRITS_ML_RE = re.compile(r"\b(200|350|375|500|700|750|1000|1500|1750)\s*(?:ml|cc)\b|\b(1|1\s*5|1\s*75)\s*(?:l|lt|lts|litro|litros)\b")
_SPIRITS_AGE_RE = re.compile(r"\b(8|10|12|13|14|15|16|18|21|25|30)\s*(?:anos|years|yo|yr)\b")
_TIRE_SPEC_RE = re.compile(r"\b(1[4-9]5|2[0-9]5|3[0-3]5)\s*/?\s*(\d{2})\s*[zr]*\s*r?\s*(1[2-9]|2[0-3])c?\b")
_TOOL_VOLT_RE = re.compile(r"\b(10\s*8|12|14\s*4|18|20|36|40|60|220)\s*v\b")
_WATCH_MM_RE = re.compile(r"\b(38|40|41|42|43|44|45|46|47|48|49|50|51)\s*mm\b")
_WS_RE = re.compile(r"\s+")
_COMBO_OR_PACK_RE = re.compile(r"\b(?:combo|pack\s*x\s*[2-9]|x\s*[2-9]\s*unidades?|2\s*unidades|4\s*unidades|juego\s*de\s*[24])\b")
_BRAND_CANON_MAP: dict[str, str] = {
    "playstation": "sony",
    "ps5": "sony",
    "ps4": "sony",
    "redmi": "xiaomi",
    "poco": "xiaomi",
    "roomba": "irobot",
    "ninebot": "segway",
    "soundcore": "anker",
    "rog": "asus",
    "tuf": "asus",
    "omen": "hp",
    "legion": "lenovo",
    "thinkpad": "lenovo",
    "ideapad": "lenovo",
    "predator": "acer",
    "alienware": "dell",
}
_LAPTOP_OEM_BRANDS: frozenset[str] = frozenset(
    {"lenovo", "hp", "asus", "acer", "dell", "msi", "samsung", "apple", "exo", "philco", "bangho", "noblex", "gfast", "huawei", "lg"}
)
_BIKE_RODADO_RE = re.compile(r"\b(?:rodado|rod|r)\s*(12|14|16|20|24|26|27\s*5|28|29)\b")
_TERMO_VOL_RE = re.compile(r"\b(350|473|500|590|700|710|750|887|946|950|1000|1180|1200|1300|1400|1900|2300)\s*ml\b|\b(1|1\s*[12349]|2\s*3)\s*(?:l|lt|lts|litro|litros)\b")
_CONSERVADORA_L_RE = re.compile(r"\b(1[5-9]|[2-9]\d|1\d{2})\s*(?:l|lt|lts|litro|litros)\b")
_PACK_QTY_RE = re.compile(r"\b(?:caja\s*x|pack\s*x|kit\s*x|x\s*)(2|3|4|6|12)\b|\b(2|4)\s*(?:neumaticos|cubiertas|unidades)\b|\b(?:juego\s*de\s*4|combo\s*x?\s*[24])\b")

_GRILL_NAMED_MODELS: frozenset[str] = frozenset({
    "malbec", "cabernet", "chardonnay", "gaucha", "angus", "pampa", "patagonia", "federal",
    "austral", "criolla", "hummer", "duomo", "pehuen", "calafate", "chalten", "tronador",
    "arauco", "andes", "glaciar", "merlot", "syrah", "chulengo", "kamado", "weber",
})
_CHAIR_NAMED_MODELS: frozenset[str] = frozenset({
    "spring", "fox", "snow", "focus", "futura", "zen", "nova", "titan", "armor", "ergopro",
    "x5", "citiz", "rolic", "cool", "baires",
})

_SHOE_NAMED_MODELS: frozenset[str] = frozenset({
    "airforce1", "airmax", "pegasus", "vomero", "dunk", "ultraboost", "superstar",
    "stansmith", "samba", "gazelle", "campus", "forum", "duramo", "response", "nimbus",
    "kayano", "cumulus", "novablast", "gt1000", "gt2000", "hovr", "charged", "suede",
    "speedcross", "clifton", "bondi", "wave", "kinvara", "ride", "triumph", "ghost",
    "adrenaline", "cortez", "blazer", "metcon", "vaporfly", "alphafly", "invincible",
})
_COFFEE_NAMED_MODELS: frozenset[str] = frozenset({
    "artisan", "dedica", "magnifica", "dinamica", "primalatte", "essenza", "inissia",
    "pixie", "citiz", "vertuo", "lattissima", "genios", "piccolo", "lattego", "roomba",
    "roborock", "perfectbrew", "specialista",
})
_WATCH_NAMED_MODELS: frozenset[str] = frozenset({
    "forerunner", "fenix", "instinct", "venu", "epix", "vivoactive", "enduro", "tactix",
    "approach", "marq", "amazfit", "bip", "gts", "gtr", "trex", "cheetah", "balance",
})


_TYPO_MAP: dict[str, str] = {
    "xiami": "xiaomi",
    "xiaom": "xiaomi",
    "samsug": "samsung",
    "samsng": "samsung",
    "samsumg": "samsung",
    "motorla": "motorola",
    "motrola": "motorola",
    "noteboock": "notebook",
    "notebok": "notebook",
    "playstaton": "playstation",
    "playstion": "playstation",
    "nintend": "nintendo",
    "lenov": "lenovo",
    "televisor": "tv",
}


def normalize_str(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    ascii_only = ascii_only.lower()
    # Strip regional suffix like Philips "/77" or "/59" before splitting "/" so it never mimics screen inches
    ascii_only = re.sub(r"\b([a-z0-9]{5,})/(?:55|58|59|77|78)\b", r"\1", ascii_only)
    # Preserve trailing "+" on alphanumeric model codes (e.g. "Tab A11+", "S25+" -> "a11 plus", "s25 plus")
    ascii_only = re.sub(r"\b([a-z]+\d+)\+(?!\d)", r"\1 plus", ascii_only)
    ascii_only = re.sub(r"[\"''´`°º]", " ", ascii_only)
    ascii_only = re.sub(r"[^a-z0-9]+", " ", ascii_only)
    # Split common glued tokens like "note17", "17pro", "s26ultra", "55qled", "tsmini"
    ascii_only = re.sub(r"\b(note|edge|moto|redmi|iphone|galaxy|ryzen)(\d+)", r"\1 \2", ascii_only)
    ascii_only = re.sub(r"\b(\d+)(pro|ultra|plus|max|lite|oled|qled|mini)\b", r"\1 \2", ascii_only)
    ascii_only = re.sub(
        r"\b(ts|wah|crybaby|tubescreamer|bigmuff|polytune|ditto|flashback|hof|spark|vortex|corona|shaker|tuner|pitchblack)(mini|micro|nano)\b",
        r"\1 \2",
        ascii_only,
    )
    words = [_TYPO_MAP.get(w, w) for w in ascii_only.split()]
    return " ".join(words).strip()


def _strip_clone_clause(title_norm: str) -> str:
    cleaned = _CLONE_CLAUSE_RE.sub("", title_norm).strip()
    return cleaned or title_norm


def _extract_storage_cap(raw_title: str, title_norm: str, pclass: str) -> str:
    raw_low = (raw_title or "").lower()
    if pclass in ("phone", "tablet", "notebook"):
        m_a = _PHONE_CAP_SLASH_A_RE.search(raw_low)
        if m_a:
            return f"{m_a.group(1)}gb"
        m_b = _PHONE_CAP_SLASH_B_RE.search(raw_low)
        if m_b:
            return f"{m_b.group(2)}gb"
    caps = []
    for m in _CAPACITY_RE.finditer(title_norm):
        num = int(m.group(1))
        unit = "gb" if m.group(2) == "ssd" else m.group(2)
        caps.append(f"{num}{unit}")
    if pclass in ("phone", "tablet", "notebook"):
        storage_caps = [
            c for c in caps
            if c.endswith("tb") or int(re.match(r"\d+", c).group(0)) >= 32
        ]
        caps = storage_caps
    if not caps:
        return ""
    return max(caps, key=lambda c: int(re.match(r"\d+", c).group(0)) * (1024 if c.endswith("tb") else 1))


def _extract_ram_cap(title_norm: str, pclass: str) -> str:
    if pclass not in ("phone", "tablet", "notebook"):
        return ""
    m_a = _PHONE_CAP_SLASH_A_RE.search(title_norm)
    if m_a:
        return f"{m_a.group(2)}gb"
    m_b = _PHONE_CAP_SLASH_B_RE.search(title_norm)
    if m_b:
        return f"{m_b.group(1)}gb"
    m_ram = re.search(r"\b(2|3|4|6|8|12|16|24|32|48|64)\s*gb\s*(?:ram|ddr[45]|lpddr)\b", title_norm)
    if m_ram:
        return f"{m_ram.group(1)}gb"
    ram_cands = [int(m.group(1)) for m in _CAPACITY_RE.finditer(title_norm) if m.group(2) == "gb" and int(m.group(1)) in (2, 3, 4, 6, 8, 12, 16, 24, 32)]
    if pclass == "notebook" and ram_cands:
        return f"{min(ram_cands)}gb"
    return ""


@dataclass(frozen=True)
class ProductSignature:
    product_class: str
    brand: str
    tokens: frozenset[str]
    model_codes: frozenset[str]
    size_tag: str
    cap_tag: str
    is_accessory: bool
    ram_tag: str = ""
    is_bundle: bool = False


_RX_GPU_RE = re.compile(r"\brx\s*\d{3,4}\b")
_OLED_WORD_RE = re.compile(r"\boled\b")
_MOTHERBOARD_RE = re.compile(
    r"\b(?:motherboard|mother|placa\s*madre|mainboard)\b|\b(?:a520|a620|b450|b550|b650|b850|x570|x670|x870|h410|h510|h610|h810|b460|b560|b660|b760|b860|z690|z790|z890)[a-z0-9]*\b"
)


def classify_product(title_norm: str, cat_norm: str) -> tuple[str, bool]:
    words = set(title_norm.split())
    is_used = bool(words & USED_CONDITION_WORDS) or any(
        k in title_norm for k in ("usado en evento", "caja abierta", "open box")
    )
    has_rx_gpu = bool(_RX_GPU_RE.search(title_norm))
    has_radeon_standalone = "radeon" in words and not any(
        k in title_norm for k in ("ryzen", "procesador", "apu", "athlon")
    )
    has_main_device = any(
        k in title_norm
        for k in (
            "celular", "smartphone", "iphone", "galaxy s", "galaxy a", "galaxy z",
            "moto g", "moto e", "motorola edge", "redmi", "poco ", "zte ",
            "smart tv", "televisor", "notebook", "macbook", "laptop",
            "rtx ", "gtx ", "geforce", "placa de video",
            "monitor gamer", "monitor led", "monitor ips", "monitor oled", "monitor curvo",
            "144hz", "165hz", "180hz", "240hz", "360hz",
        )
    ) or has_rx_gpu or has_radeon_standalone

    # PlayStation Portal remote player (must NEVER collide with PS5 home consoles!)
    is_ps_portal = (
        "playstation portal" in title_norm
        or "ps portal" in title_norm
        or ("portal" in words and ("ps5" in words or "playstation" in title_norm) and any(k in title_norm for k in ("reproductor", "remoto", "portatil", "sony")))
    )
    if is_ps_portal:
        portal_acc = is_used or bool(
            words & {"funda", "estuche", "vidrio", "templado", "protector", "carcasa", "cover", "case", "grip", "bolso", "mochila", "film", "hidrogel", "cargador", "soporte", "base"}
        ) or bool(_CASE_SUFFIX_RE.search(title_norm))
        return "handheld", portal_acc

    # --- Electronic Music, Synths, Drum Machines, MIDI/DJ/Studio & Guitar Pedals ---
    has_standalone_case_word = bool(_CASE_SUFFIX_RE.search(title_norm)) and not any(
        k in title_norm for k in ("tablet", "ipad", "celular", "smartphone", "notebook", "laptop", "macbook")
    )
    is_music_acc = (
        is_used
        or bool(words & MUSIC_ACCESSORY_WORDS)
        or has_standalone_case_word
        or any(
            k in title_norm
            for k in (
                "pedal de bombo", "pedal bombo", "pedal de sustain", "pedal sustain",
                "hi hat", "hihat", "doble pedal", "pedal simple", "bolso pedalboard",
                "funda pedalboard", "fuente 9v", "fuente para pedal", "fuente multiple",
                "foot switch", "pedal switch", "ampero switch", "ampero press",
                "kit grabacion", "kit de grabacion", "kit studio", "hardware plug",
            )
        )
    )
    is_sim_racing_pedal = (
        ("volante" in words and "strymon" not in words)
        or any(k in title_norm for k in ("simulador", "logitech g29", "logitech g923", "thrustmaster"))
    )

    if not has_main_device and not is_sim_racing_pedal:
        # 1. Drum machines, grooveboxes, hardware samplers, sequencers & e-drums
        is_drum_machine = (
            any(
                k in title_norm
                for k in (
                    "caja de ritmo", "cajas de ritmo", "maquina de ritmo", "maquinas de ritmo",
                    "drum machine", "groovebox", "sampler", "secuenciador", "sequencer",
                    "bateria electronica", "bateria electrica", "modulo de bateria",
                )
            )
            or any(m in title_norm for m in MUSIC_DRUM_MODELS)
            or "maquinas de ritmo" in cat_norm
            or "secuenciadores" in cat_norm
        )
        if is_drum_machine:
            # Exclude acoustic drum parts like snare/cymbal/kick pedal
            if any(k in words for k in ("bombo", "redoblante", "platillo", "platillos", "parche", "parches", "acustica")):
                return "other", True
            return "drum_machine", is_music_acc

        # 2. Guitar & bass effects pedals, multi-effects & loopers (exclude FRFR amp cabs)
        is_amp_cab = any(
            k in title_norm for k in ("caja potenciada", "frfr", "amplificador caja", "baffle", "gabinete guitarra")
        ) and not any(k in title_norm for k in ("pedalera", "amp modeler", "simulador de amplificador"))
        is_pedal = (
            not is_amp_cab
            and (
                any(
                    k in title_norm
                    for k in (
                        "pedalera", "multiefecto", "multi efecto", "stompbox", "overdrive",
                        "distorsion", "distortion", "fuzz", "chorus", "flanger", "phaser",
                        "tremolo", "vibrato", "octavador", "octaver", "pitch shifter", "harmonizer",
                        "wah wah", "looper", "reverb", "delay", "cab sim", "ir loader",
                        "noise gate", "pedal de efecto", "pedal efecto", "pedal guitarra",
                        "pedal para guitarra", "pedal de guitarra", "pedal bajo", "pedal para bajo",
                        "pedal de expresion", "pedal expresion", "pedal de volumen", "pedal volumen",
                        "afinador pedal", "pedal afinador", "pedales de efecto",
                    )
                )
                or any(m in title_norm for m in MUSIC_PEDAL_MODELS)
                or (
                    ("pedal" in words or "pedales" in words)
                    and any(k in cat_norm for k in ("pedal", "efecto", "looper", "guitarra", "bajo"))
                )
                or (
                    any(k in cat_norm for k in ("pedales", "pedaleras", "efectos", "looper"))
                    and not any(k in title_norm for k in ("bombo", "sustain", "hi hat", "bateria", "dj"))
                )
            )
        )
        if is_pedal:
            return "pedal", is_music_acc

        # 3. Synthesizers, Eurorack / Modular & Workstations
        is_synth = (
            any(
                k in title_norm
                for k in (
                    "sintetizador", "sintetizadores", "eurorack", "semimodular",
                    "semi modular", "sistema modular", "modulo modular",
                    "vocoder", "theremin", "keytar",
                )
            )
            or ("workstation" in words and not any(k in title_norm for k in ("mini pc", "pc ", "nvidia", "xeon", "dell", "lenovo", "hp ", "gigabyte")))
            or "synth" in words
            or "sinte" in words
            or any(m in title_norm for m in MUSIC_SYNTH_MODELS)
            or any(k in cat_norm for k in ("sintetizador", "eurorack", "modular", "workstation"))
        )
        if is_synth:
            return "synth", is_music_acc

        # 4. MIDI controllers, DJ controllers/mixers, audio interfaces & studio monitors
        is_midi_studio = (
            any(
                k in title_norm
                for k in (
                    "controlador midi", "controladores midi", "teclado midi", "teclado controlador",
                    "pad midi", "pads midi", "interfaz midi", "interface midi",
                    "controlador dj", "controladora dj", "controladores dj", "mixer dj",
                    "interfaz de audio", "interface de audio", "placa de audio",
                    "monitor de estudio", "monitores de estudio", "monitor activo",
                    "procesador de efectos", "consola de sonido", "consola mezcladora",
                )
            )
            or any(m in title_norm for m in MUSIC_MIDI_STUDIO_MODELS)
            or any(
                k in cat_norm
                for k in (
                    "controladores midi", "controlador midi", "pads midi", "interfaces midi",
                    "interfaces de audio", "placas de audio", "placa de audio", "monitores de estudio",
                    "controladores dj", "controladoras dj", "equipos de dj", "mixers dj",
                    "produccion electronica", "instrumentos midi",
                )
            )
        )
        if is_midi_studio:
            return "midi_studio", is_music_acc

    # Projectors must be checked BEFORE audio so "Proyector con Parlante" doesn't land in audio
    if "proyector" in title_norm and "soporte" not in words and "pantalla" not in title_norm[:12]:
        return "camera", is_used or bool(words & {"soporte", "funda", "estuche", "pantalla", "bolso", "lampara", "repuesto"})

    # Peripheral / audio / parts check first ONLY when not a phone/TV/notebook bundle ("Celular + Auriculares")
    if not has_main_device and any(
        k in title_norm for k in ("auricular", "headphone", "headset", "earbud", "airpods", "buds", "parlante", "soundbar", "tocadiscos", "giradiscos")
    ):
        head_words = set(title_norm.split()[:3])
        audio_acc = is_used or bool(
            head_words & {"funda", "estuche", "carcasa", "almohadilla", "almohadillas", "repuesto", "cable", "adaptador", "soporte", "pua", "puas", "aguja"}
        ) or ("para " in title_norm and bool(words & {"funda", "estuche", "almohadilla", "repuesto", "cable"})) or bool(_CASE_SUFFIX_RE.search(title_norm))
        return "audio", audio_acc
    if not has_main_device and any(
        k in words for k in ("caddy", "sintonizadora", "sintonizador", "teclado", "mouse", "webcam", "microfono", "gabinete", "fuente")
    ):
        return "other", True

    head_tokens = set(title_norm.split()[:3])
    strict_acc_tokens = ACCESSORY_WORDS - {
        "auricular", "auriculares", "headset", "parlante", "edition",
        "teclado", "camara", "bateria", "cooler", "control", "dualsense", "juego", "game", "combo",
    }
    has_head_acc = bool(head_tokens & (strict_acc_tokens | {"teclado", "camara", "bateria", "cooler", "cargador", "estuche", "funda"}))
    is_acc = (
        is_used
        or has_head_acc
        or bool(words & {"repuesto", "hidrogel", "vidrio", "templado", "sodimm", "caddy", "bisagra", "sintonizadora", "riser", "waterblock", "latercase"})
        or has_standalone_case_word
        or any(
            k in title_norm
            for k in (
                "compatible con", "para consola", "para ps5", "para nintendo switch",
                "para xbox", "para notebook", "para laptop", "para macbook",
                "para celular", "para iphone", "para galaxy", "repuesto para",
                "kit accesorios", "funda para", "carcasa para", "protector para",
                "estuche para", "bolso para", "cargador para", "bateria para",
            )
        )
    )
    if "combo" in words and not any(k in title_norm for k in ("celular", "smartphone", "moto g", "tcl ", "smart tv", "notebook", "bambu")):
        is_acc = True

    is_full_pc = title_norm.startswith("pc ") or any(
        k in title_norm
        for k in ("pc armada", "pc oficina", "pc gamer", "pc powered", "computadora", "desktop", "all in one", "mini pc", "notebook", "laptop", "macbook", "gabinete")
    )

    # Smartwatches BEFORE phone/category heuristics ("Smartwatch" listed inside "Celulares" category!)
    if (
        any(k in title_norm for k in ("smartwatch", "reloj inteligente", "apple watch", "galaxy watch", "huawei watch", "xiaomi watch", "garmin ", "forerunner", "fenix ", "instinct ", "amazfit"))
        and "celular" not in words
    ):
        watch_acc = is_used or bool(head_tokens & {"malla", "correa", "cargador", "vidrio", "templado", "protector", "funda", "film", "hidrogel", "cable", "estuche"})
        return "watch", watch_acc

    # Phone/tablet checked BEFORE tv so AMOLED/pOLED phones/tablets are NEVER misclassified as TVs!
    if any(k in title_norm for k in ("celular", "smartphone", "iphone", "galaxy s", "galaxy a", "galaxy z", "moto g", "moto e", "motorola edge", "razr", "redmi", "poco ")):
        return "phone", is_acc
    if any(k in title_norm for k in ("tablet", "ipad", "galaxy tab")):
        return "tablet", is_acc

    # Consoles require explicit console markers (avoids PS5/Switch video games!)
    is_console_hardware = (
        ("consola" in words and any(k in title_norm for k in ("playstation 5", "ps5", "xbox", "nintendo switch", "switch")))
        or any(k in title_norm for k in ("ps5 slim", "ps5 pro", "ps5 bundle", "playstation 5 slim", "playstation 5 pro", "playstation 5 edicion", "xbox series x", "xbox series s", "nintendo switch oled", "nintendo switch lite", "nintendo switch 2", "steam deck", "rog ally"))
    )
    if is_console_hardware:
        return "console", is_acc

    is_notebook_part = (
        any(k in title_norm for k in ("para notebook", "de notebook", "para laptop", "para macbook"))
        or bool(head_tokens & {"sodimm", "caddy", "sintonizadora", "sintonizador", "bisagra", "bolso", "mochila", "funda", "maletin", "base", "cooler", "soporte", "memoria", "disco", "ssd", "hdd", "bateria", "cargador", "pantalla", "display", "teclado", "fuente", "adaptador"})
    )
    if (any(k in title_norm for k in ("notebook", "macbook", "chromebook", "ultrabook", "laptop", "galaxy book", "ideapad", "thinkpad", "thinkbook")) and not is_notebook_part):
        return "notebook", is_acc

    # Motherboard BEFORE ram/storage ("Mother ASUS ... DDR5 M.2")
    if not is_full_pc and _MOTHERBOARD_RE.search(title_norm) and "notebook" not in words and "laptop" not in words:
        return "motherboard", is_acc

    if not is_full_pc and any(k in title_norm for k in ("procesador", "ryzen ", "core i3", "core i5", "core i7", "core i9", "core ultra", "celeron", "pentium")):
        return "cpu", is_acc

    if (
        not is_full_pc
        and (any(k in title_norm for k in ("rtx ", "gtx ", "geforce", "placa de video")) or has_rx_gpu or has_radeon_standalone)
    ):
        return "gpu", is_acc

    is_tv_oled = bool(_OLED_WORD_RE.search(title_norm)) and not any(
        k in title_norm for k in ("monitor", "cooler", "watercooler", "celular", "smartphone", "iphone", "galaxy", "tablet", "watch", "switch", "laptop", "notebook")
    )
    if (
        any(k in title_norm for k in ("smart tv", "televisor", "tv led", "tv qled", "tv oled", "tv 4k", "tv uhd", "qled", "nanocell", "miniled", "android tv", "google tv"))
        or is_tv_oled
    ) and "monitor" not in words and "stick" not in words and "box" not in words and "sintonizadora" not in words:
        return "tv", is_acc
    if "monitor" in title_norm and "soporte" not in title_norm and "brazo" not in title_norm:
        return "monitor", is_acc
    if "celulares" in cat_norm and "smartwatch" not in title_norm and "reloj" not in words:
        return "phone", is_acc
    if "aire acondicionado" in title_norm or ("split" in title_norm and "frigorias" in title_norm):
        return "ac", is_acc
    if "heladera" in title_norm and not any(w in title_norm for w in ("mini", "portatil", "camping", "conservadora")):
        return "fridge", is_acc
    if not is_full_pc and any(k in title_norm for k in ("ssd", "nvme", "disco solido", "m 2")):
        return "storage", is_acc
    if not is_full_pc and any(k in title_norm for k in ("memoria ram", "ddr4", "ddr5")) and "notebook" not in title_norm and "celular" not in title_norm:
        return "ram", is_acc

    # --- Expanded Low-Cancellation Verticals (3D Printing, LEGO, Grills, Chairs, Tools, Shoes, Tires, Spirits, Watches, Cameras, Coffee, Outdoor) ---
    if not has_main_device:
        # 1. 3D Printers (strictly separate printers from filaments, resins, nozzles, hotends & spares)
        is_printer3d = (
            any(
                k in title_norm
                for k in (
                    "impresora 3d", "impresoras 3d", "bambu lab", "creality ender", "creality k1",
                    "creality k2", "creality hi", "creality halot", "anycubic kobra", "anycubic photon",
                    "elegoo neptune", "elegoo saturn", "elegoo mars", "elegoo centauri",
                    "flashforge adventurer", "flashforge creator", "artillery sidewinder",
                    "artillery hornet", "hellbot magna", "prusa mk", "prusa mini", "prusa xl",
                    "mingda ", "qidi ", "snapmaker ", "phrozen ", "sovol ", "flsun ",
                )
            )
            or any(k in cat_norm for k in ("impresoras 3d", "impresion 3d"))
        )
        if is_printer3d:
            p3d_part_words = {
                "filamento", "filamentos", "pla", "petg", "abs", "tpu", "resina", "pico", "picos",
                "nozzle", "boquilla", "boquillas", "hotend", "extrusor", "cama", "placa", "lamina",
                "pei", "correa", "motor", "ventilador", "sensor", "termistor", "cartucho", "repuesto",
                "repuestos", "adhesivo", "magigoo", "secador", "analizador", "cabezal", "pantalla",
                "fep", "modulo", "cubierta", "funda", "kit", "enclosure", "tubo", "ptfe", "rollo",
            }
            # Allow "resina" only if explicitly "impresora 3d ... resina" (not bottle of resin!)
            p3d_acc = is_used or (
                bool(words & (p3d_part_words - {"resina"}))
                or ("resina" in words and "impresora" not in title_norm and not any(k in title_norm for k in ("saturn", "mars", "photon", "halot", "sonic")))
                or ("ams" in words and not any(k in title_norm for k in ("combo", "impresora", "a1", "p1s", "p1p", "x1", "h2d", "a2l")))
            )
            return "printer3d", p3d_acc

        # 2. LEGO Sets (strictly exclude keychains, bags, books, lighting kits & clones)
        is_lego = "lego" in words or "lego" in cat_norm
        if is_lego:
            lego_acc = is_used or bool(
                words & {
                    "llavero", "bolsa", "libro", "revista", "mochila", "cartuchera", "botella",
                    "lunchera", "vitrina", "display", "luz", "luces", "led", "compatible", "remera",
                    "gorra", "peluche", "funda", "estuche",
                }
            )
            return "lego", lego_acc

        # 3. Grills, Wood/Gas Ovens, Kamados & Firepits (MUST run BEFORE spirits so Tromen Malbec/Cabernet never match wine!)
        is_grill = (
            any(
                k in title_norm
                for k in (
                    "parrilla", "kamado", "fogonero", "duomo", "horno a lena", "horno tromen",
                    "horno pizzero", "chulengo", "calefactor a lena", "salamandra", "tromen ",
                )
            )
            or any(k in cat_norm for k in ("parrillas", "fogoneros", "calefactores a lena", "hornos"))
        )
        if is_grill and not any(k in title_norm for k in ("microondas", "horno electrico empotrable", "horno de pan")):
            grill_acc = (
                is_used
                or bool(
                    words & {
                        "funda", "tabla", "tablas", "pala", "atizador", "cepillo", "pinza", "cano",
                        "canos", "sombrerete", "repuesto", "ladrillo", "vidrio", "accesorio",
                        "accesorios", "delantal", "guante", "cuchillo", "tenedor", "carro",
                        "kit", "bolsa", "carbon", "lena", "briquetas", "encendedor", "termometro",
                    }
                )
                and not any(k in title_norm for k in ("parrilla a carbon", "parrilla carbon", "parrilla a lena", "horno a lena", "calefactor a lena", "parrilla carro", "parrilla con carro"))
            )
            # Always treat pure covers, kits, tools & replacement parts as accessory
            if is_used or any(
                k in title_norm
                for k in ("funda ", "kit instalacion", "kit de instalacion", "juego de asador", "set asado", "tabla de ", "pala y atizador", "sombrerete", "repuesto ")
            ):
                grill_acc = True
            return "grill", grill_acc

        # 4. Ergonomic & Gaming Chairs / Desks
        is_chair = (
            any(
                k in title_norm
                for k in (
                    "silla ergonomica", "silla gamer", "sillon gerencial", "silla operativa",
                    "silla de oficina", "silla escritorio", "escritorio elevable", "standing desk",
                    "erasmo ",
                )
            )
            or any(k in cat_norm for k in ("sillas ergonomicas", "sillas gamer", "sillones gerenciales", "high performance"))
        )
        if is_chair:
            chair_acc = is_used or bool(
                words & {"rueda", "ruedas", "apoyabrazos", "piston", "almohadon", "alfombra", "funda", "repuesto", "kit", "base"}
            )
            return "chair", chair_acc

        # 5. Tires / Neumáticos
        is_tire = (
            any(k in title_norm for k in ("neumatico", "neumaticos", "cubierta auto", "cubierta camioneta"))
            or (any(k in words for k in ("cubierta", "cubiertas")) and bool(_TIRE_SPEC_RE.search(title_norm)))
            or ("neumatico" in cat_norm and bool(_TIRE_SPEC_RE.search(title_norm)))
        )
        if is_tire and not any(k in title_norm for k in ("bicicleta", "bici ", "moto ", "alineacion", "balanceo", "valvula", "camara ", "llanta", "taza")):
            tire_acc = is_used or any(k in title_norm for k in ("servicio", "alineacion", "balanceo", "montaje"))
            return "tire", tire_acc

        # 6. Power Tools & Workshop Equipment
        is_tool = (
            any(
                k in title_norm
                for k in (
                    "taladro", "atornillador", "amoladora", "sierra circular", "sierra caladora",
                    "sierra sable", "ingletadora", "rotomartillo", "lijadora", "fresadora",
                    "hidrolavadora", "compresor", "soldadora", "motosierra", "electrosierra",
                    "desmalezadora", "sopladora", "llave de impacto", "minitorno", "dremel",
                    "pistola de calor", "clavadora", "engrampadora", "crique", "cortadora de cesped",
                )
            )
            or any(k in cat_norm for k in ("herramientas electricas", "taladros", "amoladoras", "sierras", "ingletadoras", "neumaticas"))
        )
        if is_tool:
            tool_part_starts = (
                "bateria ", "cargador ", "disco ", "mecha ", "mechas ", "broca ", "brocas ",
                "punta ", "puntas ", "hoja ", "hojas ", "lija ", "lijas ", "mandril ",
                "fresa ", "fresas ", "cincel ", "accesorio ", "repuesto ", "filtro ",
                "boquilla ", "manguera ", "cepillo ", "caja ", "bolso ", "maletin ", "cinturon ",
            )
            tool_acc = (
                is_used
                or title_norm.startswith(tool_part_starts)
                or any(k in title_norm for k in ("para taladro", "para amoladora", "para sierra", "para hidrolavadora", "para compresor", "accesorios para"))
            )
            return "tools", tool_acc

        # 7. Sneakers & Sports Footwear
        is_shoe = (
            any(k in words for k in ("zapatilla", "zapatillas", "botin", "botines"))
            or any(k in cat_norm for k in ("zapatillas", "calzado"))
        )
        if is_shoe:
            shoe_acc = (
                is_used
                or bool(
                    words & {
                        "ojota", "ojotas", "chinela", "chinelas", "sandalia", "sandalias", "alpargata",
                        "alpargatas", "zueco", "zuecos", "media", "medias", "plantilla", "plantillas",
                        "cordon", "cordones", "limpiador", "pomada", "infantil", "nino", "ninos",
                        "nina", "ninas", "bebe", "bebes", "kids", "kid", "junior", "jr", "juvenil",
                        "td", "ps", "gs", "escolar", "rinonera", "mochila", "gorra", "billetera",
                        "bolso", "remera", "buzo", "pantalon", "bermuda", "short",
                    }
                )
            )
            return "shoes", shoe_acc

        # 8. Premium Spirits & Wines
        is_spirits = (
            any(k in words for k in ("whisky", "whiskey", "scotch", "bourbon", "gin", "vodka", "tequila", "cognac", "malbec", "cabernet"))
            or any(k in title_norm for k in ("single malt", "vino tinto", "vino blanco", "espumante"))
            or any(k in cat_norm for k in ("whisky", "whiskys", "vinos", "destilados", "spirits"))
        )
        if is_spirits and not any(k in title_norm for k in ("cava ", "heladera", "copa ", "vaso ", "decantador", "parrilla", "horno", "tromen")):
            sp_acc = (
                is_used
                or bool(_PACK_QTY_RE.search(title_norm))
                or bool(words & {"caja", "pack", "combo", "estuche", "vaso", "vasos", "copa", "copas", "miniatura", "petaca", "lata", "latas"})
            )
            return "spirits", sp_acc

        # 9. Watches & Smartwatches (G-Shock, Seiko, Tissot, Citizen, Bulova, Garmin, Apple/Galaxy/Xiaomi Watch)
        is_watch = (
            any(
                k in title_norm
                for k in (
                    "smartwatch", "reloj ", "g shock", "gshock", "apple watch", "galaxy watch",
                    "huawei watch", "xiaomi watch", "garmin ", "forerunner", "fenix ", "instinct ", "amazfit",
                )
            )
            or any(k in cat_norm for k in ("smartwatch", "relojes", "g-shock", "g shock", "casio", "citizen", "bulova"))
        )
        if is_watch and not any(k in title_norm for k in ("radio reloj", "despertador", "de pared", "de mesa", "reloj pared", "cuadro")):
            watch_acc = is_used or bool(
                words & {
                    "malla", "correa", "cargador", "vidrio", "templado", "protector", "funda", "film",
                    "hidrogel", "cable", "pila", "estuche", "infantil", "nino", "ninos", "nina", "kids",
                    "charm", "pulsera", "anillo", "collar", "aros", "dije",
                }
            )
            return "watch", watch_acc

        # 10. Cameras, Lenses, Action Cams, Drones, Pro Lighting & Projectors
        is_camera = (
            any(
                k in title_norm
                for k in (
                    "drone", "dron ", "gopro", "insta360", "osmo pocket", "osmo action", "dji mini",
                    "dji air", "dji mavic", "dji avata", "camara deportiva", "camara de accion",
                    "camara fotografica", "camara mirrorless", "camara reflex", "camara de cine",
                    "canon eos", "sony alpha", "sony fx", "nikon z", "lente sony", "lente canon",
                    "lente nikon", "lente sigma", "lente tamron", "proyector", "flash godox",
                    "luz led godox", "luz led ulanzi", "panel led",
                )
            )
            or any(k in cat_norm for k in ("drones", "camaras", "fotografia", "lentes sony", "lentes de camara", "proyectores", "iluminacion led", "flashes"))
        )
        if is_camera and "seguridad" not in title_norm and "web" not in words and "webcam" not in words and "lentes de sol" not in title_norm and "anteojos" not in title_norm:
            cam_acc = is_used or bool(
                words & {
                    "funda", "estuche", "bateria", "cargador", "helice", "helices", "filtro", "filtros",
                    "tripode", "soporte", "memoria", "microsd", "correa", "bolso", "mochila", "protector",
                    "carcasa", "softbox", "reflector", "monopie", "rotula", "papel", "tapa", "parasol",
                    "pantalla", "repuesto", "cable", "adaptador",
                }
            )
            return "camera", cam_acc

        # 11. Coffee Machines, Stand Mixers & Robot Vacuums
        is_coffee_app = any(
            k in title_norm
            for k in (
                "cafetera", "nespresso", "dolce gusto", "prima latte", "lattego", "delonghi",
                "batidora planetaria", "batidora de pie", "kitchenaid", "aspiradora robot",
                "roborock", "roomba", "aspiradora",
            )
        )
        if is_coffee_app:
            app_acc = (
                is_used
                or bool(
                    words & {
                        "capsula", "capsulas", "filtro", "filtros", "bolsa", "bolsas", "repuesto",
                        "aditamento", "accesorio", "accesorios", "jarra", "descalcificador", "mopa", "pano", "cepillo",
                    }
                )
                or any(k in title_norm for k in ("cafe molido", "cafe en grano", "para cafetera", "para aspiradora", "para batidora"))
            )
            return "coffee", app_acc

        # 12. Outdoor / Bikes / Electric Scooters / Premium Thermoses & Coolers
        is_outdoor = (
            any(k in words for k in ("bicicleta", "bicicletas", "termo", "quencher", "conservadora", "carpa"))
            or any(k in title_norm for k in ("monopatin electrico", "scooter electrico", "electric scooter", "ninebot", "segway"))
            or ("stanley" in words and any(k in title_norm for k in ("termo", "vaso", "botella", "mate", "quencher")))
            or any(k in cat_norm for k in ("monopatines electricos", "scooters electricos", "bicicletas electricas"))
        )
        if is_outdoor and "termotanque" not in title_norm and "termico" not in title_norm:
            out_acc = is_used or bool(
                words & {
                    "tapon", "bombilla", "repuesto", "funda", "casco", "inflador", "candado", "luz",
                    "luces", "sillin", "camara", "cubierta", "infantil", "nino", "ninos", "nina",
                    "kids", "triciclo", "pata", "camicleta",
                }
            )
            return "outdoor", out_acc

    return "other", is_acc


def extract_brand(title_norm: str, brand_raw: str) -> str:
    b_raw = normalize_str(brand_raw)
    b = _BRAND_CANON_MAP.get(b_raw, b_raw)
    clean_norm = _strip_clone_clause(title_norm)
    title_padded = f" {clean_norm} "

    # Prefer explicit brand in the title over possibly corrupted store brand_raw metadata
    best_pos = -1
    best_canon = ""
    for phrase, canon in BRAND_PHRASE_ALIASES:
        pos = title_padded.find(f" {phrase} ")
        if pos != -1 and (best_pos == -1 or pos < best_pos):
            best_pos = pos
            best_canon = _BRAND_CANON_MAP.get(canon, canon)
    if best_canon:
        return best_canon

    words = clean_norm.split()
    is_laptop = any(k in clean_norm for k in ("notebook", "laptop", "ultrabook", "chromebook", "galaxy book", "ideapad", "thinkpad", "thinkbook"))
    if is_laptop:
        for w in words:
            canon_w = _BRAND_CANON_MAP.get(w, w)
            if canon_w in _LAPTOP_OEM_BRANDS:
                return canon_w

    for w in words:
        canon_w = _BRAND_CANON_MAP.get(w, w)
        if canon_w in KNOWN_BRANDS:
            if is_laptop and canon_w in ("intel", "amd", "nvidia"):
                continue
            return canon_w

    if "moto" in words and any(x in clean_norm for x in ("moto g", "moto e", "moto edge")):
        return "motorola"
    if "iphone" in words or "ipad" in words or "macbook" in words or "airpods" in words:
        return "apple"
    if "galaxy" in words:
        return "samsung"
    if (
        ("playstation" in words or "ps5" in words or "dualsense" in words)
        and not any(k in clean_norm for k in ("para ps5", "compatible con ps5", "switch ps5"))
    ):
        return "sony"
    if ("ryzen" in words or "radeon" in words) and not is_laptop:
        return "amd"
    if ("geforce" in words or "rtx" in words) and not is_laptop:
        return "nvidia"
    if any(k in clean_norm for k in ("minilogue", "monologue", "volca ", "microkorg", "opsix", "wavestate", "modwave", "nts 1")):
        return "korg"
    if any(k in clean_norm for k in ("microfreak", "minifreak", "minibrute", "drumbrute", "keystep", "beatstep", "minilab", "keylab", "minifuse")):
        return "arturia"
    if any(k in clean_norm for k in ("digitakt", "digitone", "syntakt", "octatrack")):
        return "elektron"
    if any(k in clean_norm for k in ("scarlett", "clarett")):
        return "focusrite"
    if any(k in clean_norm for k in ("launchkey", "launchpad", "circuit rhythm", "circuit tracks")):
        return "novation"
    if any(k in clean_norm for k in ("mpc one", "mpc live", "mpk mini", "apc mini")):
        return "akai"
    if any(k in clean_norm for k in ("bigsky", "bluesky", "el capistan", "cloudburst", "nightsky")):
        return "strymon"
    if any(k in clean_norm for k in ("hx stomp", "pod go")):
        return "line6"
    if any(k in clean_norm for k in ("big muff", "holy grail", "small clone", "oceans 11", "soul food")):
        return "ehx"
    if any(k in clean_norm for k in ("carbon copy", "phase 90", "dyna comp")):
        return "mxr"
    if "tubescreamer" in clean_norm or "tube screamer" in clean_norm:
        return "ibanez"

    if b in KNOWN_BRANDS:
        return b
    b_first = b.split()[0] if b else ""
    return _BRAND_CANON_MAP.get(b_first, b_first)


@functools.lru_cache(maxsize=65536)
def _build_signature_cached(title: str, brand_raw: str, category_raw: str) -> ProductSignature:
    title_norm = normalize_str(title)
    clean_norm = _strip_clone_clause(title_norm)
    cat_norm = normalize_str(category_raw)
    pclass, is_acc = classify_product(title_norm, cat_norm)
    brand = extract_brand(clean_norm, brand_raw)
    is_bundle = bool(_COMBO_OR_PACK_RE.search(title_norm))

    # Canonicalize GPU model tokens (e.g. "rtx 4070 ti" -> "rtx4070ti")
    model_codes: set[str] = set()
    for m in _GPU_NUM_RE.finditer(clean_norm):
        gpu_tok = f"{m.group(1)}{m.group(2)}{m.group(3) or ''}"
        model_codes.add(gpu_tok)

    # Canonicalize numeric CPU model SKUs (prevents Core i5 10400 matching Core i5 14600!)
    if pclass in ("cpu", "notebook"):
        for m_cpu in _CPU_MODEL_RE.finditer(clean_norm):
            model_codes.add(f"cpu{m_cpu.group(1)}")

    # Canonicalize storage and RAM capacities
    cap_tag = _extract_storage_cap(title, clean_norm, pclass)
    ram_tag = _extract_ram_cap(clean_norm, pclass)

    # TV/Monitor inch size or Music gear key count / edition discriminator
    size_tags: list[str] = []
    if pclass in ("tv", "monitor"):
        m_sz = _TV_INCH_ANCHORED_RE.search(title.lower()) or _TV_INCH_RE.search(clean_norm)
        if m_sz:
            size_tags.append(f"{m_sz.group(1)}in")
    elif pclass in ("synth", "drum_machine", "midi_studio", "pedal"):
        m_keys = _MUSIC_KEY_COUNT_RE.search(clean_norm)
        if m_keys:
            size_tags.append(f"{m_keys.group(1)}k")
    elif pclass == "printer3d":
        for ed in ("combo", "ams", "pro", "plus", "max", "mini", "se", "ke", "ultra", "v2", "v3", "s1", "neo", "lite", "carbon", "c", "resina", "fdm"):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append(ed)
    elif pclass == "lego":
        m_ls = _LEGO_SET_RE.search(clean_norm)
        if m_ls:
            model_codes.add(f"lego{m_ls.group(1)}")
    elif pclass == "grill":
        if "sin base" in clean_norm:
            size_tags.append("sinbase")
        elif "con base" in clean_norm:
            size_tags.append("conbase")
        for ed in ("gas", "carbon", "lena", "electrica", "movil", "embutir", "chica", "mediana", "grande", "xl", "xxl", "black", "inox", "mini", "jr", "pro", "horno", "fogonero", "duomo", "calefactor", "salamandra"):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append(ed)
    elif pclass == "chair":
        for ed in ("pro", "plus", "max", "xl", "high", "low", "mid", "cabezal", "apoyacabezas", "cuero", "mesh", "red", "rgb", "gamer", "gerencial", "escritorio"):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append(ed)
    elif pclass == "tire":
        m_tire = _TIRE_SPEC_RE.search(clean_norm)
        if m_tire:
            model_codes.add(f"{m_tire.group(1)}{m_tire.group(2)}r{m_tire.group(3)}")
        m_pk = _PACK_QTY_RE.search(clean_norm)
        if m_pk:
            qty = m_pk.group(1) or m_pk.group(2) or ("4" if "4" in m_pk.group(0) else "2")
            size_tags.append(f"pack{qty}")
        for tf in ("runflat", "xl", "at", "mt", "ht"):
            if tf in clean_norm.split():
                size_tags.append(tf)
    elif pclass == "tools":
        m_v = _TOOL_VOLT_RE.search(clean_norm)
        if m_v:
            volt_clean = _WS_RE.sub("", m_v.group(1))
            size_tags.append(f"{volt_clean}v")
        if "brushless" in clean_norm or "sin carbones" in clean_norm:
            size_tags.append("brushless")
        if any(k in clean_norm for k in ("sin bateria", "sin bat", "solo herramienta", "solo cuerpo", "bare")):
            size_tags.append("bare")
        elif any(k in clean_norm for k in ("con bateria", "2 baterias", "1 bateria", "con cargador", "bateria y cargador")):
            size_tags.append("withbat")
        if any(k in clean_norm for k in ("inalambric", "cordless")):
            size_tags.append("cordless")
        if "percutor" in clean_norm:
            size_tags.append("percutor")
    elif pclass == "spirits":
        m_sm = _SPIRITS_ML_RE.search(clean_norm)
        if m_sm:
            if m_sm.group(1):
                size_tags.append(f"{m_sm.group(1)}ml")
            elif m_sm.group(2):
                lv = _WS_RE.sub("", m_sm.group(2))
                if lv == "1":
                    size_tags.append("1000ml")
                elif lv == "15":
                    size_tags.append("1500ml")
                elif lv == "175":
                    size_tags.append("1750ml")
                else:
                    size_tags.append(f"{lv}l")
        m_age = _SPIRITS_AGE_RE.search(clean_norm)
        if m_age:
            size_tags.append(f"{m_age.group(1)}y")
        for ed in (
            "red", "black", "double", "green", "gold", "blue", "platinum", "reserve", "reserva",
            "gran", "single", "malt", "honey", "fire", "apple", "spiced", "anejo", "reposado",
            "blanco", "brut", "nature", "gentleman", "blackberry", "barrel", "extra",
        ):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append(ed)
    elif pclass == "watch":
        m_mm = _WATCH_MM_RE.search(clean_norm)
        if m_mm:
            size_tags.append(f"{m_mm.group(1)}mm")
        for ed in (
            "pro", "solar", "sapphire", "zafiro", "music", "ultra", "lte", "classic", "mini",
            "active", "se", "amoled", "automatic", "automatico", "chrono", "cronografo",
            "titanium", "titanio", "bluetooth", "tough", "mudmaster", "rangeman", "gsteel",
        ):
            if ed in clean_norm.split():
                canon_ed = {"zafiro": "sapphire", "automatico": "automatic", "cronografo": "chrono", "titanio": "titanium"}.get(ed, ed)
                if canon_ed not in size_tags:
                    size_tags.append(canon_ed)
    elif pclass == "camera":
        if "fly more" in clean_norm:
            size_tags.append("flymore")
        if "lente" in clean_norm.split() or "objetivo" in clean_norm.split():
            size_tags.append("lente")
            m_lf = _LENS_FOCAL_RE.search(clean_norm)
            if m_lf:
                size_tags.append(re.sub(r"\s+", "", m_lf.group(1)) + "mm")
        if "proyector" in clean_norm.split():
            size_tags.append("proyector")
        if "flash" in clean_norm.split():
            size_tags.append("flash")
        for ed in ("combo", "creator", "pro", "plus", "max", "mini", "body", "kit", "rc", "rc2", "4k", "laser", "gm", "fe"):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append(ed)
    elif pclass == "shoes":
        for ed in ("low", "mid", "high", "gtx", "goretex", "trail", "pro", "elite", "max", "plus", "se", "wide", "xl", "retro"):
            if ed in clean_norm.split() and ed not in size_tags:
                size_tags.append("gtx" if ed == "goretex" else ed)
    elif pclass == "outdoor":
        m_rod = _BIKE_RODADO_RE.search(clean_norm)
        if m_rod:
            rod_clean = _WS_RE.sub("", m_rod.group(1))
            size_tags.append(f"r{rod_clean}")
        m_tv = _TERMO_VOL_RE.search(clean_norm)
        if m_tv:
            val = _WS_RE.sub("", m_tv.group(1) or m_tv.group(2))
            if m_tv.group(1):
                size_tags.append(f"{val}ml")
            else:
                ml_map = {"1": "1000", "11": "1100", "12": "1200", "13": "1300", "14": "1400", "19": "1900", "23": "2300"}
                size_tags.append(f"{ml_map.get(val, val + '000')}ml")
        if "conservadora" in clean_norm:
            m_cl = _CONSERVADORA_L_RE.search(clean_norm)
            if m_cl:
                size_tags.append(f"{m_cl.group(1)}l")
        for ed in ("termo", "vaso", "quencher", "botella", "mate", "electrica", "electrico", "scooter", "monopatin", "fija", "plegable", "conservadora", "carpa", "pro", "lite", "max"):
            if ed in clean_norm.split():
                canon_o = {"electrico": "electrica", "scooter": "monopatin"}.get(ed, ed)
                if canon_o not in size_tags:
                    size_tags.append(canon_o)
    elif pclass == "ac":
        if "inverter" in clean_norm:
            size_tags.append("inverter")
        m_frig = re.search(r"\b(2\d{3}|3\d{3}|4\d{3}|5\d{3}|6\d{3}|7\d{3}|8\d{3})\s*(frig|fg|w|watts?)\b", clean_norm)
        if m_frig:
            raw_cap = int(m_frig.group(1))
            unit = m_frig.group(2)
            # Convert electrical/thermal Watts to frigorias (~0.86) so 3500W == 3000fg
            frig_val = int(round(raw_cap * 0.86)) if unit.startswith("w") else raw_cap
            bucket_k = int(round(frig_val / 500.0) * 500)
            size_tags.append(f"{bucket_k}cap")

    raw_tokens = clean_norm.split()
    tokens: set[str] = set()
    is_music_class = pclass in ("synth", "drum_machine", "midi_studio", "pedal")
    for tok in raw_tokens:
        if len(tok) < 2 or tok in STOPWORDS or tok == brand:
            continue
        tokens.add(tok)
        if _MODEL_CODE_RE.match(tok) and not _UNIT_TOKEN_RE.match(tok):
            model_codes.add(tok)
        elif is_music_class and tok in MUSIC_NAMED_MODEL_TOKENS:
            model_codes.add(tok)
        elif pclass == "shoes" and tok in _SHOE_NAMED_MODELS:
            model_codes.add(tok)
        elif pclass == "coffee" and tok in _COFFEE_NAMED_MODELS:
            model_codes.add(tok)
        elif pclass == "watch" and tok in _WATCH_NAMED_MODELS:
            model_codes.add(tok)
        elif pclass == "grill" and tok in _GRILL_NAMED_MODELS:
            model_codes.add(tok)
        elif pclass == "chair" and tok in _CHAIR_NAMED_MODELS:
            model_codes.add(tok)

    # Multi-word named models for shoes, watches, cameras & coffee
    if pclass == "shoes":
        for phrase, code in (("air force 1", "airforce1"), ("stan smith", "stansmith"), ("gt 1000", "gt1000"), ("gt 2000", "gt2000")):
            if phrase in clean_norm:
                model_codes.add(code)
        m_am = re.search(r"\bair\s+max\s+([a-z0-9]{2,10})\b", clean_norm)
        if m_am and m_am.group(1) not in ("hombre", "mujer", "unisex", "negro", "blanco", "nike"):
            model_codes.add(f"airmax{m_am.group(1)}")
    elif pclass == "coffee":
        for phrase, code in (("prima latte", "primalatte"), ("perfect brew", "perfectbrew"), ("genio s", "genios"), ("essenza mini", "essenza"), ("la specialista", "specialista")):
            if phrase in clean_norm:
                model_codes.add(code)
    elif pclass == "camera":
        for phrase, code in (
            ("hero 11", "hero11"), ("hero 12", "hero12"), ("hero 13", "hero13"),
            ("mini 3", "djimini3"), ("mini 4", "djimini4"), ("air 3", "djiair3"), ("avata 2", "avata2"),
            ("osmo pocket 3", "osmopocket3"), ("osmo action 4", "osmoaction4"), ("osmo action 5", "osmoaction5"),
            ("ace pro", "acepro"), ("go 3s", "go3s"), ("eos r50", "eosr50"), ("eos r10", "eosr10"), ("eos r100", "eosr100"),
        ):
            if phrase in clean_norm:
                model_codes.add(code)
    elif pclass == "watch":
        for m_w in re.finditer(r"\b(forerunner|fenix|instinct|venu|epix|vivoactive|series|watch|ultra|gts|gtr|bip)\s*(\d+[a-z]?)\b", clean_norm):
            model_codes.add(f"{m_w.group(1)}{m_w.group(2)}")
        # Casio / G-Shock / Citizen / Seiko hyphen-split codes ("ga 2100", "ga b2100", "gbd 200", "dw 5600", "gm 2100")
        for m_gw in re.finditer(r"\b(ga|gm|dw|gw|gg|gst|gmw|gbd|gba|gd|gr|prg|prw|ae|efv|efb|eqb|snk|srpd|spb|prx)\s*(b?\d{3,4}[a-z0-9]*)\b", clean_norm):
            model_codes.add(f"{m_gw.group(1)}{m_gw.group(2)}")
    elif pclass == "printer3d":
        for m_p3 in re.finditer(r"\b(ender|kobra|neptune|saturn|mars|photon|adventurer|creator|magna|sidewinder|prusa|centauri)\s*(\d+[a-z0-9]*)\b", clean_norm):
            model_codes.add(f"{m_p3.group(1)}{m_p3.group(2)}")
        for m_bl in re.finditer(r"\b(a1|a2l|p1s|p1p|x1c|x1e|h2d|k1c|k1|k2|ad5m|ad5x)\b", clean_norm):
            model_codes.add(m_bl.group(1))
    elif pclass == "spirits":
        for phrase, code in (
            ("johnnie walker", "johnniewalker"), ("chivas regal", "chivasregal"),
            ("jack daniels", "jackdaniels"), ("jameson", "jameson"), ("ballantines", "ballantines"),
            ("glenfiddich", "glenfiddich"), ("glenlivet", "glenlivet"), ("macallan", "macallan"),
            ("singleton", "singleton"), ("old parr", "oldparr"), ("buchanans", "buchanans"),
            ("wild turkey", "wildturkey"), ("makers mark", "makersmark"), ("jim beam", "jimbeam"),
            ("bulleit", "bulleit"), ("woodford", "woodford"), ("beefeater", "beefeater"),
            ("tanqueray", "tanqueray"), ("bombay sapphire", "bombaysapphire"), ("hendricks", "hendricks"),
            ("grey goose", "greygoose"), ("belvedere", "belvedere"), ("jagermeister", "jagermeister"),
        ):
            if phrase in clean_norm:
                model_codes.add(code)

    # Merge common 2-token phone/console/cpu model identifiers (e.g., "s 26", "g 15", "edge 70", "iphone 16", "ryzen 7")
    for a, b in zip(raw_tokens, raw_tokens[1:]):
        if a in ("iphone", "galaxy", "edge", "razr", "note", "redmi", "poco", "moto", "tab", "ipad", "switch", "ryzen", "core"):
            if re.match(r"^[a-z]?\d+[a-z0-9]*$", b):
                model_codes.add(f"{a}{b}")
        elif is_music_class and a in _MUSIC_TWO_TOKEN_PREFIXES:
            # Prevent "pro ts808" from merging into "prots808" — "pro" only combines with pure numeric models ("pro 1", "pro 800")
            if a == "pro" and not re.match(r"^\d+[a-z]?$", b):
                continue
            if re.match(r"^[a-z0-9]{1,8}$", b) and b not in STOPWORDS and (
                any(ch.isdigit() for ch in b)
                or b in (
                    "stomp", "one", "live", "drum", "beats", "keys", "bass", "fm", "sample",
                    "kick", "solo", "mini", "micro", "pro", "plus", "play", "muff", "baby",
                    "copy", "grail", "clone", "stone", "food", "man", "flx", "rev", "d", "xd",
                    "go", "ii", "iii", "cab", "switch", "control", "press", "stage", "x",
                )
            ):
                model_codes.add(f"{a}{b}")

    if is_music_class:
        for pair_phrase, pair_code in (
            ("big muff", "bigmuff"),
            ("cry baby", "crybaby"),
            ("tube screamer", "tubescreamer"),
            ("ts mini", "tsmini"),
            ("tube screamer mini", "tsmini"),
            ("tubescreamer mini", "tsmini"),
            ("nu tube screamer", "nts"),
            ("tube screamer nu", "nts"),
            ("tube screamer nts", "nts"),
            ("grand canyon", "grandcanyon"),
            ("tonex one", "tonexone"),
            ("tonex cab", "tonexcab"),
            ("helix control", "helixcontrol"),
            ("soul pog", "soulpog"),
            ("ampero ii", "amperoii"),
            ("ampero 2", "amperoii"),
            ("ampero one", "amperoone"),
            ("ampero switch", "amperoswitch"),
            ("ampero control", "amperocontrol"),
            ("ampero press", "amperopress"),
            ("carbon copy", "carboncopy"),
            ("holy grail", "holygrail"),
            ("small clone", "smallclone"),
            ("small stone", "smallstone"),
            ("soul food", "soulfood"),
            ("pitch fork", "pitchfork"),
            ("memory man", "memoryman"),
            ("hall of fame", "halloffame"),
            ("el capistan", "elcapistan"),
            ("big sky", "bigsky"),
            ("blue sky", "bluesky"),
            ("hx stomp", "hxstomp"),
            ("hx effects", "hxeffects"),
            ("hx one", "hxone"),
            ("helix lt", "helixlt"),
            ("helix floor", "helixfloor"),
            ("pod go", "podgo"),
            ("quad cortex", "quadcortex"),
            ("nano cortex", "nanocortex"),
            ("bass station", "bassstation"),
            ("circuit rhythm", "circuitrhythm"),
            ("circuit tracks", "circuittracks"),
            ("multi poly", "multipoly"),
            ("analog rytm", "analogrytm"),
            ("analog four", "analogfour"),
            ("model samples", "modelsamples"),
            ("model cycles", "modelcycles"),
        ):
            if pair_phrase in clean_norm:
                model_codes.add(pair_code)

        # Focusrite Clarett channel counts (2 Pre / 4 Pre / 8 Pre / Octo Pre)
        if "clarett" in clean_norm:
            for m_pre in _CLARETT_PRE_RE.finditer(clean_norm):
                model_codes.add(f"{m_pre.group(1)}pre")

        # PreSonus Eris exact speaker model (E3.5 / Studio 4/5/8 / Pro 4/6/8 / Sub 10)
        if "eris" in clean_norm:
            m_er = _ERIS_MODEL_RE.search(clean_norm)
            if m_er:
                sub_line = (m_er.group(1) or "").strip()
                sz_num = re.sub(r"\s+", "", m_er.group(2))
                model_codes.add(f"eris{sub_line}{sz_num}")

        # Prune generic family codes when a specific submodel code is present
        if "hxeffects" in model_codes or "hxstomp" in model_codes or "hxone" in model_codes or "helixcontrol" in model_codes:
            model_codes.discard("helix")
        if any(c in model_codes for c in ("tsmini", "nts")) or any(re.match(r"^ts\d", c) for c in model_codes):
            model_codes.discard("tubescreamer")
        if "tsmini" in model_codes and "mini" not in size_tags:
            size_tags.append("mini")
        if "grandcanyon" in model_codes:
            model_codes.discard("canyon")
        if "tonexone" in model_codes or "tonexcab" in model_codes:
            model_codes.discard("tonex")
        if "soulpog" in model_codes:
            model_codes.discard("soulfood")
        if any(
            c in model_codes
            for c in ("amperoone", "amperoii", "amperoswitch", "amperocontrol", "amperopress")
        ) or any(re.match(r"^(?:mp|fs|sp|ec)\d", c) for c in model_codes):
            model_codes.discard("ampero")
        if any(re.match(r"^(?:gcb|db|dd|jh|jp|cbm|105q)\d", c) for c in model_codes) or "105q" in model_codes:
            model_codes.discard("crybaby")
        if any(c.startswith("eris") and c != "eris" for c in model_codes):
            model_codes.discard("eris")

        # Preserve music hardware edition/generation/variant discriminators so different models never cross-match
        m_mk = _MUSIC_MK_RE.search(clean_norm)
        if m_mk:
            mk_clean = (
                re.sub(r"\s+", "", m_mk.group(1))
                .replace("mkii", "mk2")
                .replace("mkiii", "mk3")
                .replace("mkiv", "mk4")
                .replace("2da", "gen2")
                .replace("2nd", "gen2")
                .replace("3ra", "gen3")
                .replace("3rd", "gen3")
                .replace("4ta", "gen4")
                .replace("4th", "gen4")
            )
            size_tags.append(mk_clean)
        for ed in (
            "xd", "essential", "mini", "micro", "nano", "pro", "plus", "xl", "noir", "waza",
            "bass", "deluxe", "russian", "wicker", "little", "stereo", "neo", "max",
            "ricochet", "drop", "dt", "lt", "floor", "solo", "rack", "desktop", "module",
            "grand", "germanium", "stage", "nutube", "handwired", "turbo",
            "thunderbolt", "cab", "control",
        ):
            if ed in raw_tokens and ed != brand and ed not in size_tags:
                size_tags.append(ed)
        # Focusrite Scarlett Studio bundle (interface + mic + headphones) vs standalone interface
        if "scarlett" in clean_norm and "studio" in raw_tokens and "studiokit" not in size_tags:
            size_tags.append("studiokit")
        # Studio monitors sold as a pair ("Par") must never compare against single units
        if pclass == "midi_studio" and (
            any(k in clean_norm for k in ("monitor", "monitores", "rokit", "eris", "hs5", "hs7", "hs8", "msp3"))
        ):
            if _MONITOR_PAIR_RE.search(clean_norm) and not _MONITOR_UNIT_RE.search(clean_norm):
                if "par" not in size_tags:
                    size_tags.append("par")

    if pclass == "handheld":
        model_codes.add("psportal")
    elif "ps5" in raw_tokens or "playstation 5" in clean_norm:
        model_codes.add("ps5")
        if "digital" in raw_tokens:
            model_codes.add("ps5digital")
        elif "pro" in raw_tokens:
            model_codes.add("ps5pro")
    if "switch" in raw_tokens and "oled" in raw_tokens:
        model_codes.add("switcholed")
    if "ultra" in raw_tokens:
        model_codes.add("ultra")
    if "pro" in raw_tokens and pclass in ("phone", "console", "tablet", "notebook"):
        model_codes.add("pro")
    if "fe" in raw_tokens and brand == "samsung":
        model_codes.add("fe")

    # Preserve strict tier discriminators for consumer electronics so Pro / Max / Plus / FE / Lite / Power never cross-match
    if pclass in ("phone", "tablet", "console", "audio"):
        tech_editions = ("pro", "max", "ultra", "plus", "fe", "lite", "mini")
        if pclass == "phone":
            tech_editions = (*tech_editions, "power")
        elif pclass == "console":
            tech_editions = (*tech_editions, "digital")
        elif pclass == "audio":
            tech_editions = (*tech_editions, "wireless")
        for ed in tech_editions:
            if ed in raw_tokens and ed != brand and ed not in size_tags:
                size_tags.append(ed)

    size_tag = "|".join(dict.fromkeys(size_tags))

    return ProductSignature(
        product_class=pclass,
        brand=brand,
        tokens=frozenset(tokens),
        model_codes=frozenset(model_codes),
        size_tag=size_tag,
        cap_tag=cap_tag,
        is_accessory=is_acc,
        ram_tag=ram_tag,
        is_bundle=is_bundle,
    )


def build_signature(title: str, brand_raw: str = "", category_raw: str = "") -> ProductSignature:
    return _build_signature_cached(title or "", brand_raw or "", category_raw or "")


_STRICT_MUSIC_VARIANTS: frozenset[str] = frozenset({
    "xd", "xl", "nano", "mini", "micro", "bass", "deluxe", "russian", "wicker",
    "little", "stereo", "neo", "max", "essential", "pro", "plus", "waza",
    "ricochet", "drop", "dt", "lt", "floor", "solo", "rack", "desktop", "module",
    "mk2", "mk3", "mk4", "grand", "germanium", "stage", "nutube",
    "handwired", "turbo", "thunderbolt", "par", "studiokit", "cab", "control",
})

_STRICT_TECH_VARIANTS: frozenset[str] = frozenset({
    "pro", "max", "ultra", "plus", "fe", "lite", "mini", "power", "digital", "wireless",
})


def similarity_score(a: ProductSignature, b: ProductSignature) -> float:
    if a.is_accessory != b.is_accessory:
        return 0.0
    if a.is_bundle != b.is_bundle:
        return 0.0
    if a.product_class != "other" and b.product_class != "other" and a.product_class != b.product_class:
        return 0.0
    if a.brand and b.brand and a.brand != b.brand:
        return 0.0
    if a.product_class in ("tv", "monitor") and (a.size_tag != b.size_tag):
        return 0.0
    if a.cap_tag and b.cap_tag and a.cap_tag != b.cap_tag:
        return 0.0
    if a.ram_tag and b.ram_tag and a.ram_tag != b.ram_tag:
        return 0.0
    if a.product_class in ("cpu", "notebook"):
        a_cpu = {c for c in a.model_codes if c.startswith("cpu")}
        b_cpu = {c for c in b.model_codes if c.startswith("cpu")}
        if (a_cpu and b_cpu and a_cpu != b_cpu) or (a.product_class == "cpu" and bool(a_cpu) != bool(b_cpu)):
            return 0.0
    if a.product_class in ("synth", "drum_machine", "midi_studio", "pedal"):
        a_tags = set(a.size_tag.split("|")) if a.size_tag else set()
        b_tags = set(b.size_tag.split("|")) if b.size_tag else set()
        # Key counts (e.g. 49k vs 61k) must agree when both are stated
        a_keys = {t for t in a_tags if t.endswith("k")}
        b_keys = {t for t in b_tags if t.endswith("k")}
        if a_keys and b_keys and a_keys != b_keys:
            return 0.0
        # Generations (gen2/gen3/gen4) must agree when both are stated
        a_gens = {t for t in a_tags if t.startswith("gen")}
        b_gens = {t for t in b_tags if t.startswith("gen")}
        if a_gens and b_gens and a_gens != b_gens:
            return 0.0
        # Model-changing variants (XD, XL, Nano, Bass, Mk2, Essential, Par, StudioKit, etc.) must match symmetrically
        if (a_tags & _STRICT_MUSIC_VARIANTS) != (b_tags & _STRICT_MUSIC_VARIANTS):
            return 0.0
    elif a.product_class in ("phone", "tablet", "console", "audio"):
        a_tags = set(a.size_tag.split("|")) if a.size_tag else set()
        b_tags = set(b.size_tag.split("|")) if b.size_tag else set()
        if (a_tags & _STRICT_TECH_VARIANTS) != (b_tags & _STRICT_TECH_VARIANTS):
            return 0.0
    elif a.product_class in ("printer3d", "lego", "grill", "chair", "tire", "tools", "spirits", "watch", "camera", "shoes", "outdoor", "ac"):
        a_tags = set(a.size_tag.split("|")) if a.size_tag else set()
        b_tags = set(b.size_tag.split("|")) if b.size_tag else set()
        # Soft descriptive adjectives shouldn't break matching when only one store includes them
        soft_desc = {"4k", "amoled", "movil", "mesh", "cordless", "proyector", "flash", "termo"}
        if (a_tags - soft_desc) != (b_tags - soft_desc):
            return 0.0
    elif a.size_tag and b.size_tag and a.size_tag != b.size_tag:
        return 0.0
    # Require compatible primary model codes when both have them
    if a.model_codes and b.model_codes:
        shared_codes = a.model_codes & b.model_codes
        if not shared_codes:
            return 0.0
        # Never allow CPUs/notebooks to match solely on bare family codes ("corei5", "ryzen5")
        if a.product_class in ("cpu", "notebook") and all(
            re.match(r"^(?:corei[3579]|ryzen[3579]|coreultra[579])$", c) for c in shared_codes
        ):
            return 0.0
        code_ratio = len(shared_codes) / max(len(a.model_codes), len(b.model_codes))
    else:
        code_ratio = 0.0

    union_t = a.tokens | b.tokens
    if not union_t:
        return 0.0
    tok_jaccard = len(a.tokens & b.tokens) / len(union_t)

    score = tok_jaccard * 0.45 + code_ratio * 0.45
    if a.brand and a.brand == b.brand:
        score += 0.06
    if a.cap_tag and a.cap_tag == b.cap_tag:
        score += 0.06
    return max(0.0, min(1.0, score))


def _is_valid_gs1_check_digit(digits: str) -> bool:
    total = 0
    for idx, ch in enumerate(reversed(digits[:-1])):
        total += int(ch) * (3 if idx % 2 == 0 else 1)
    expected = (10 - (total % 10)) % 10
    return expected == int(digits[-1])


def normalize_ean(raw: Any) -> str:
    raw_s = str(raw or "").strip()
    if not raw_s or re.search(r"[A-Za-z#]", raw_s):
        return ""
    digits = re.sub(r"\D+", "", raw_s)
    if len(digits) not in (8, 12, 13, 14):
        return ""
    if re.match(r"^0{4,}", digits):
        return ""
    if len(set(digits)) <= 1 or digits in ("12345678", "1234567890123"):
        return ""
    if not _is_valid_gs1_check_digit(digits):
        return ""
    # Canonicalize 12-digit UPC-A to 13-digit GTIN-13 so leading-zero variants match
    if len(digits) == 12:
        digits = digits.zfill(13)
    return digits


_RETAILER_GROUPS: dict[str, str] = {
    "jumbo": "cencosud",
    "disco": "cencosud",
    "vea": "cencosud",
    "easy": "cencosud",
}


def _retailer_group_id(p: dict[str, Any]) -> str:
    sid = str(p.get("store_id") or "").lower()
    if sid == "hardgamers":
        return f"hardgamers:{(p.get('seller_name') or '').lower()}"
    return _RETAILER_GROUPS.get(sid, sid)


def _is_same_retailer(a: dict[str, Any], b: dict[str, Any]) -> bool:
    # HardGamers aggregates 30+ independent PC stores; sister banners (Jumbo/Disco/Vea) share pricing feeds
    return _retailer_group_id(a) == _retailer_group_id(b)


def _sig_bucket_keys(sig: ProductSignature) -> list[tuple[str, str, str]]:
    if sig.is_accessory or sig.product_class == "other" or not sig.brand or not sig.model_codes:
        return []
    if sig.product_class == "lego":
        set_codes = [c for c in sig.model_codes if c.startswith("lego") and len(c) == 9]
        return [("lego", "lego", set_codes[0])] if set_codes else []
    if sig.product_class == "spirits" and not sig.size_tag:
        return []
    if sig.product_class in ("synth", "drum_machine", "midi_studio", "pedal", "handheld", "spirits", "shoes", "coffee", "camera", "watch", "grill", "chair"):
        strong_codes = [c for c in sig.model_codes if len(c) >= 3]
    elif sig.product_class == "printer3d":
        strong_codes = [c for c in sig.model_codes if len(c) >= 2 and any(ch.isdigit() for ch in c)]
    else:
        strong_codes = [c for c in sig.model_codes if len(c) >= 3 and any(ch.isdigit() for ch in c)]
    # Never index bare CPU family tokens alone
    if sig.product_class in ("cpu", "notebook"):
        strong_codes = [c for c in strong_codes if not re.match(r"^(?:corei[3579]|ryzen[3579]|coreultra[579])$", c)]
    if not strong_codes:
        return []
    cap_suffix = f"|{sig.cap_tag}" if (sig.cap_tag and sig.product_class in ("phone", "tablet", "notebook", "gpu", "console", "storage", "ram")) else ""
    size_suffix = f"|{sig.size_tag}" if (sig.size_tag and sig.product_class in ("tv", "monitor")) else ""
    # Multi-key inverted index: one bucket per strong code so extra SKUs don't drop matches!
    keys: list[tuple[str, str, str]] = []
    for code in sorted(set(strong_codes))[:3]:
        keys.append((sig.product_class, sig.brand, f"{code}{size_suffix}{cap_suffix}"))
    return keys


def _sig_bucket_key(sig: ProductSignature) -> tuple[str, str, str] | None:
    keys = _sig_bucket_keys(sig)
    return keys[0] if keys else None


def _ean_sigs_compatible(a: ProductSignature, b: ProductSignature) -> bool:
    if a.brand and b.brand and a.brand != b.brand:
        return False
    if a.product_class != "other" and b.product_class != "other" and a.product_class != b.product_class:
        return False
    if a.is_bundle != b.is_bundle:
        return False
    if a.cap_tag and b.cap_tag and a.cap_tag != b.cap_tag:
        return False
    if a.ram_tag and b.ram_tag and a.ram_tag != b.ram_tag:
        return False
    if a.product_class in ("tv", "monitor") and a.size_tag and b.size_tag and a.size_tag != b.size_tag:
        return False
    if a.model_codes and b.model_codes and not (a.model_codes & b.model_codes):
        return False
    return True


@dataclass
class MarketIndex:
    entries: list[tuple[dict[str, Any], ProductSignature, str, list[tuple[str, str, str]]]]
    ean_buckets: dict[str, list[tuple[dict[str, Any], ProductSignature]]]
    sig_buckets: dict[tuple[str, str, str], list[tuple[dict[str, Any], ProductSignature]]]


def build_market_index(all_products: list[dict[str, Any]]) -> MarketIndex:
    raw_entries: list[tuple[dict[str, Any], ProductSignature, str, list[tuple[str, str, str]]]] = []
    ean_buckets_raw: dict[str, list[tuple[dict[str, Any], ProductSignature]]] = defaultdict(list)

    for p in all_products:
        if not p.get("in_stock"):
            continue
        price = float(p.get("current_price") or 0.0)
        if not math.isfinite(price) or price <= 0 or price >= 48_000_000:
            continue
        if (str(p.get("currency") or LOCAL_CURRENCY)).upper() != LOCAL_CURRENCY:
            continue
        sig = build_signature(p["title"], p.get("brand", ""), p.get("category", ""))
        if sig.is_accessory:
            continue
        ean = normalize_ean(p.get("ean"))
        skeys = _sig_bucket_keys(sig)
        if not ean and not skeys:
            continue
        raw_entries.append((p, sig, ean, skeys))
        if ean:
            ean_buckets_raw[ean].append((p, sig))

    # Filter minority mismatched items out of shared EAN buckets (defeats Galaxy A08 carrying A57 EAN!)
    ean_buckets: dict[str, list[tuple[dict[str, Any], ProductSignature]]] = {}
    ean_rejected_pks: set[tuple[str, str]] = set()
    for ean, items in ean_buckets_raw.items():
        if len(items) < 3:
            ean_buckets[ean] = items
            continue
        # Vote dominant (brand, product_class, cap_tag) across independent retailers
        by_group: dict[str, tuple[str, str, str]] = {}
        for p, sig in items:
            by_group[_retailer_group_id(p)] = (sig.brand, sig.product_class, sig.cap_tag)
        counts: dict[tuple[str, str, str], int] = defaultdict(int)
        for key_tuple in by_group.values():
            counts[key_tuple] += 1
        dom_brand, dom_class, dom_cap = max(counts.items(), key=lambda kv: kv[1])[0]
        # Find dominant representative signature among majority items
        majority_items = [
            (p, sig) for p, sig in items
            if (not dom_brand or not sig.brand or sig.brand == dom_brand)
            and (dom_class == "other" or sig.product_class == "other" or sig.product_class == dom_class)
            and (not dom_cap or not sig.cap_tag or sig.cap_tag == dom_cap)
        ]
        if majority_items:
            model_counts: dict[str, int] = defaultdict(int)
            for _, sig in majority_items:
                for mc in sig.model_codes:
                    model_counts[mc] += 1
            dom_models = {mc for mc, c in model_counts.items() if c >= max(2, len(majority_items) // 2)}
            filtered: list[tuple[dict[str, Any], ProductSignature]] = []
            for p, sig in items:
                if (p, sig) not in majority_items:
                    ean_rejected_pks.add((ean, p["product_key"]))
                    continue
                if dom_models and sig.model_codes and not (sig.model_codes & dom_models):
                    ean_rejected_pks.add((ean, p["product_key"]))
                    continue
                filtered.append((p, sig))
            ean_buckets[ean] = filtered if filtered else items
        else:
            ean_buckets[ean] = items

    entries: list[tuple[dict[str, Any], ProductSignature, str, list[tuple[str, str, str]]]] = []
    sig_buckets: dict[tuple[str, str, str], list[tuple[dict[str, Any], ProductSignature]]] = defaultdict(list)
    for p, sig, ean, skeys in raw_entries:
        eff_ean = "" if (ean and (ean, p["product_key"]) in ean_rejected_pks) else ean
        entries.append((p, sig, eff_ean, skeys))
        for skey in skeys:
            sig_buckets[skey].append((p, sig))

    return MarketIndex(entries=entries, ean_buckets=ean_buckets, sig_buckets=sig_buckets)


def _robust_peer_consensus(retailer_prices: list[float]) -> tuple[float, bool]:
    """Return (consensus_median, is_tight) resistant to single outlier peers."""
    n = len(retailer_prices)
    if n == 0:
        return 0.0, False
    if n == 1:
        return float(retailer_prices[0]), True
    prices = sorted(float(p) for p in retailer_prices if p > 0)
    if len(prices) <= 1:
        return (prices[0], True) if prices else (0.0, False)
    raw_med = float(statistics.median(prices))
    if len(prices) >= 4:
        inliers = [p for p in prices if raw_med * 0.45 <= p <= raw_med * 2.0]
        if len(inliers) < 2:
            return raw_med, False
        inliers.sort()
        q1 = inliers[len(inliers) // 4]
        q3 = inliers[(len(inliers) * 3) // 4]
        is_tight = (q3 / max(1.0, q1)) <= 1.65
        return float(statistics.median(inliers)), is_tight
    is_tight = (prices[-1] / max(1.0, prices[0])) <= 2.3
    return raw_med, is_tight


def _collect_peers(
    target_p: dict[str, Any],
    target_sig: ProductSignature,
    target_ean: str,
    target_skeys: list[tuple[str, str, str]],
    ean_buckets: dict[str, list[tuple[dict[str, Any], ProductSignature]]],
    sig_buckets: dict[tuple[str, str, str], list[tuple[dict[str, Any], ProductSignature]]],
) -> tuple[list[float], set[str], set[str], set[str]]:
    pk = target_p["product_key"]
    seen_pks: set[str] = {pk}
    by_retailer: dict[str, list[float]] = defaultdict(list)
    ean_peer_stores: set[str] = set()
    official_ean_peer_stores: set[str] = set()

    if target_ean:
        for other_p, other_sig in ean_buckets.get(target_ean, ()):
            opk = other_p["product_key"]
            if opk in seen_pks or _is_same_retailer(target_p, other_p):
                continue
            if not _ean_sigs_compatible(target_sig, other_sig):
                continue
            seen_pks.add(opk)
            oprice = float(other_p["current_price"])
            store_sig = _retailer_group_id(other_p)
            by_retailer[store_sig].append(oprice)
            ean_peer_stores.add(store_sig)
            if other_p.get("is_official_seller"):
                # For single-peer official EAN checks, verify peer price is consistent with its own history
                pmed = float(other_p.get("median_price") or oprice)
                if pmed <= 0 or (0.75 <= (oprice / pmed) <= 1.35):
                    official_ean_peer_stores.add(store_sig)

    if target_skeys and len(ean_peer_stores) < 2:
        for skey in target_skeys:
            for other_p, other_sig in sig_buckets.get(skey, ()):
                opk = other_p["product_key"]
                if opk in seen_pks or _is_same_retailer(target_p, other_p):
                    continue
                if similarity_score(target_sig, other_sig) >= 0.62:
                    seen_pks.add(opk)
                    store_sig = _retailer_group_id(other_p)
                    by_retailer[store_sig].append(float(other_p["current_price"]))

    # Aggregate 1 representative price per independent retailer so multi-SKU stores can't outvote others
    peer_prices = [float(statistics.median(plist)) for plist in by_retailer.values() if plist]
    peer_stores = set(by_retailer.keys())
    return peer_prices, peer_stores, ean_peer_stores, official_ean_peer_stores


def find_cross_store_matches(
    target: dict[str, Any],
    all_products: list[dict[str, Any]],
    limit: int = 12,
    *,
    market_index: MarketIndex | None = None,
) -> list[dict[str, Any]]:
    """Find matching in-stock offers of the same model across other stores using MarketIndex."""
    t_sig = build_signature(target["title"], target.get("brand", ""), target.get("category", ""))
    t_ean = normalize_ean(target.get("ean"))
    t_key = target["product_key"]
    t_price = float(target["current_price"])
    t_skeys = _sig_bucket_keys(t_sig)

    candidates: dict[str, tuple[dict[str, Any], ProductSignature, str]] = {}
    if market_index is not None:
        if t_ean:
            for op, osig in market_index.ean_buckets.get(t_ean, ()):
                if op["product_key"] != t_key and not _is_same_retailer(target, op):
                    candidates[op["product_key"]] = (op, osig, "ean")
        for skey in t_skeys:
            for op, osig in market_index.sig_buckets.get(skey, ()):
                if op["product_key"] != t_key and op["product_key"] not in candidates and not _is_same_retailer(target, op):
                    candidates[op["product_key"]] = (op, osig, "titulo")
    else:
        for p in all_products:
            if p["product_key"] == t_key or not p.get("in_stock") or float(p["current_price"]) <= 0:
                continue
            if _is_same_retailer(target, p):
                continue
            p_ean = normalize_ean(p.get("ean"))
            sig = build_signature(p["title"], p.get("brand", ""), p.get("category", ""))
            if sig.is_accessory:
                continue
            if t_ean and p_ean and t_ean == p_ean:
                candidates[p["product_key"]] = (p, sig, "ean")
            else:
                candidates[p["product_key"]] = (p, sig, "titulo")

    scored: list[tuple[float, dict[str, Any]]] = []
    for p, sig, match_kind in candidates.values():
        if sig.is_accessory != t_sig.is_accessory:
            continue
        if match_kind == "ean":
            if not _ean_sigs_compatible(t_sig, sig):
                continue
            sim = 1.0
        else:
            sim = similarity_score(t_sig, sig)
            if sim < 0.55:
                continue
        p_price = float(p["current_price"])
        diff_pct = round(((p_price - t_price) / t_price) * 100.0, 1) if t_price > 0 else 0.0
        scored.append(
            (
                sim,
                {
                    "product_key": p["product_key"],
                    "store_id": p["store_id"],
                    "store_name": p["store_name"],
                    "seller_name": p.get("seller_name", ""),
                    "title": p["title"],
                    "url": p["url"],
                    "current_price": p_price,
                    "diff_pct": diff_pct,
                    "similarity": round(sim * 100),
                    "match_kind": match_kind,
                },
            )
        )

    scored.sort(key=lambda x: (-x[0], x[1]["current_price"]))
    top = [item for _, item in scored[:limit]]
    top.sort(key=lambda x: x["current_price"])
    return top


def detect_market_outliers(
    all_products: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    market_index: MarketIndex | None = None,
) -> list[AlertCandidate]:
    """Cross-store outlier bug detector: catches items priced >= X% below tight multi-store consensus (EAN + title)."""
    if not settings.get("market_outlier_enabled", True):
        return []

    outlier_pct = float(settings.get("market_outlier_pct", 55.0))
    high_fulfillment_pct = float(settings.get("high_fulfillment_outlier_pct", 45.0))
    min_ref = float(settings.get("min_reference_price_ars", money(200000.0)))
    idx = market_index if market_index is not None else build_market_index(all_products)

    candidates: list[AlertCandidate] = []
    seen_keys: set[str] = set()

    for target_p, target_sig, target_ean, target_skeys in idx.entries:
        pk = target_p["product_key"]
        if pk in seen_keys:
            continue
        t_price = float(target_p["current_price"])
        peer_prices, peer_stores, ean_peer_stores, official_ean_peers = _collect_peers(
            target_p, target_sig, target_ean, target_skeys, idx.ean_buckets, idx.sig_buckets
        )
        if not peer_prices:
            continue

        peer_med, is_tight = _robust_peer_consensus(peer_prices)
        if peer_med < min_ref or t_price >= peer_med or not is_tight:
            continue

        is_off = bool(target_p.get("is_official_seller", 1))
        tier = get_store_fulfillment_tier(target_p["store_id"], is_off)
        eff_outlier_pct = min(outlier_pct, high_fulfillment_pct) if tier == "alta" else outlier_pct

        drop_pct = round((1.0 - t_price / peer_med) * 100.0, 1)
        has_enough_peers = len(peer_stores) >= 2 or (
            len(official_ean_peers) >= 1 and drop_pct >= max(65.0, eff_outlier_pct) and is_off
        )
        if not has_enough_peers or drop_pct < eff_outlier_pct:
            continue

        seen_keys.add(pk)
        severity = "critical" if drop_pct >= 65.0 or (tier == "alta" and drop_pct >= 55.0) else "high"
        ean_bonus = 4 if ean_peer_stores else 0
        tier_bonus = 6 if tier == "alta" else (-6 if tier == "baja" else 0)
        score = max(10, min(99, int(55 + drop_pct * 0.45 + (6 if is_off else 0) + ean_bonus + tier_bonus)))
        match_note = " (cruce exacto por EAN)" if ean_peer_stores else ""
        tier_note = " — Alto cumplimiento" if tier == "alta" else ""
        candidates.append(
            AlertCandidate(
                product_key=pk,
                store_id=target_p["store_id"],
                store_name=target_p["store_name"],
                title=target_p["title"],
                url=target_p["url"],
                image_url=target_p.get("image_url", ""),
                seller_name=target_p.get("seller_name", ""),
                is_official_seller=is_off,
                alert_type="market_outlier",
                severity=severity,
                price=t_price,
                reference_price=round(peer_med, 2),
                drop_pct=drop_pct,
                reason=f"Anomalía de mercado: {drop_pct:.1f}% debajo de {len(peer_stores)} tienda(s) comparable(s){match_note}{tier_note}",
                score=score,
                max_csi=int(target_p.get("max_csi") or 0),
                csi_value=float(target_p.get("csi_value") or 0.0),
                cart_url=str(target_p.get("cart_url") or ""),
                fulfillment_tier=tier,
                stock_qty=target_p.get("stock_qty"),
            )
        )

    return candidates


def compute_market_opportunities(
    all_products: list[dict[str, Any]],
    *,
    min_savings_pct: float = 25.0,
    min_market_median: float = money(200000.0),
    csi_monthly_rate_pct: float = 2.5,
    limit: int = 80,
    market_index: MarketIndex | None = None,
) -> list[dict[str, Any]]:
    """Find top verified cross-store bargains (exact EAN matches + tight multi-store title consensus)."""
    idx = market_index if market_index is not None else build_market_index(all_products)

    deals: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_store_ean: set[tuple[str, str]] = set()

    for target_p, target_sig, target_ean, target_skeys in idx.entries:
        pk = target_p["product_key"]
        if pk in seen_keys:
            continue
        t_price = float(target_p["current_price"])
        peer_prices, peer_stores, ean_peer_stores, official_ean_peers = _collect_peers(
            target_p, target_sig, target_ean, target_skeys, idx.ean_buckets, idx.sig_buckets
        )
        has_valid_consensus = len(peer_stores) >= 2 or (len(official_ean_peers) >= 1 and len(peer_prices) >= 1)
        if not has_valid_consensus:
            continue

        peer_med, is_tight = _robust_peer_consensus(peer_prices)
        if peer_med < min_market_median or not is_tight or t_price >= peer_med:
            continue

        savings_pct = round((1.0 - t_price / peer_med) * 100.0, 1)
        if savings_pct >= min_savings_pct:
            if target_ean:
                se_key = (_retailer_group_id(target_p), target_ean)
                if se_key in seen_store_ean:
                    continue
                seen_store_ean.add(se_key)
            seen_keys.add(pk)
            max_csi = int(target_p.get("max_csi") or 0)
            csi_val = float(target_p.get("csi_value") or 0.0)
            eff_price, fin_pct = compute_csi_present_value(t_price, max_csi, csi_val, csi_monthly_rate_pct)
            eff_savings_pct = round((1.0 - eff_price / peer_med) * 100.0, 1) if peer_med > eff_price else savings_pct
            deals.append(
                {
                    "product_key": pk,
                    "store_id": target_p["store_id"],
                    "store_name": target_p["store_name"],
                    "seller_name": target_p.get("seller_name", ""),
                    "is_official_seller": bool(target_p.get("is_official_seller", 1)),
                    "fulfillment_tier": get_store_fulfillment_tier(target_p["store_id"], bool(target_p.get("is_official_seller", 1))),
                    "title": target_p["title"],
                    "url": target_p["url"],
                    "cart_url": target_p.get("cart_url", ""),
                    "image_url": target_p.get("image_url", ""),
                    "category_class": target_sig.product_class,
                    "ean": target_ean,
                    "match_kind": "ean" if ean_peer_stores else "titulo",
                    "current_price": t_price,
                    "effective_price": eff_price,
                    "financial_savings_pct": fin_pct,
                    "effective_savings_pct": eff_savings_pct,
                    "market_median": round(peer_med, 2),
                    "savings_pct": savings_pct,
                    "savings_ars": round(peer_med - t_price, 2),
                    "peer_count": len(peer_stores),
                    "max_csi": max_csi,
                    "csi_value": csi_val,
                    "kind": "market_deal",
                }
            )

    deals.sort(key=lambda x: (-x["savings_pct"], -x["savings_ars"]))
    return deals[:limit]


def compute_csi_effective_deals(
    all_products: list[dict[str, Any]],
    *,
    csi_monthly_rate_pct: float = 2.5,
    min_csi: int = 6,
    min_effective_savings_pct: float = 18.0,
    min_market_median: float = money(200000.0),
    limit: int = 60,
    market_index: MarketIndex | None = None,
) -> list[dict[str, Any]]:
    """Find best financing arbitrages where 0%-interest CSI present value beats cross-store cash median."""
    if csi_monthly_rate_pct <= 0:
        return []
    idx = market_index if market_index is not None else build_market_index(all_products)

    deals: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    seen_store_ean: set[tuple[str, str]] = set()

    for target_p, target_sig, target_ean, target_skeys in idx.entries:
        max_csi = int(target_p.get("max_csi") or 0)
        csi_val = float(target_p.get("csi_value") or 0.0)
        if max_csi < min_csi or csi_val <= 0:
            continue
        pk = target_p["product_key"]
        if pk in seen_keys:
            continue

        t_price = float(target_p["current_price"])
        peer_prices, peer_stores, ean_peer_stores, official_ean_peers = _collect_peers(
            target_p, target_sig, target_ean, target_skeys, idx.ean_buckets, idx.sig_buckets
        )
        has_valid_consensus = len(peer_stores) >= 2 or (len(official_ean_peers) >= 1 and len(peer_prices) >= 1)
        if not has_valid_consensus:
            continue

        peer_med, is_tight = _robust_peer_consensus(peer_prices)
        if peer_med < min_market_median or not is_tight:
            continue
        if t_price > peer_med * 1.12:
            continue

        eff_price, fin_pct = compute_csi_present_value(t_price, max_csi, csi_val, csi_monthly_rate_pct)
        if eff_price <= 0 or eff_price >= peer_med or fin_pct <= 0:
            continue

        eff_savings_pct = round((1.0 - eff_price / peer_med) * 100.0, 1)
        if eff_savings_pct >= min_effective_savings_pct:
            if target_ean:
                se_key = (_retailer_group_id(target_p), target_ean)
                if se_key in seen_store_ean:
                    continue
                seen_store_ean.add(se_key)
            seen_keys.add(pk)
            deals.append(
                {
                    "product_key": pk,
                    "store_id": target_p["store_id"],
                    "store_name": target_p["store_name"],
                    "seller_name": target_p.get("seller_name", ""),
                    "is_official_seller": bool(target_p.get("is_official_seller", 1)),
                    "fulfillment_tier": get_store_fulfillment_tier(target_p["store_id"], bool(target_p.get("is_official_seller", 1))),
                    "title": target_p["title"],
                    "url": target_p["url"],
                    "cart_url": target_p.get("cart_url", ""),
                    "image_url": target_p.get("image_url", ""),
                    "category_class": target_sig.product_class,
                    "ean": target_ean,
                    "match_kind": "ean" if ean_peer_stores else "titulo",
                    "current_price": t_price,
                    "effective_price": eff_price,
                    "financial_savings_pct": fin_pct,
                    "effective_savings_pct": eff_savings_pct,
                    "effective_savings_ars": round(peer_med - eff_price, 2),
                    "market_median": round(peer_med, 2),
                    "peer_count": len(peer_stores),
                    "max_csi": max_csi,
                    "csi_value": csi_val,
                    "kind": "csi_deal",
                }
            )

    deals.sort(key=lambda x: (-x["effective_savings_pct"], -x["effective_savings_ars"]))
    return deals[:limit] if limit > 0 else deals


def detect_csi_effective_outliers(
    csi_deals: list[dict[str, Any]], settings: dict[str, Any]
) -> list[AlertCandidate]:
    """Alert generator when 12+ CSI effective price crushes market cash median at reliable retailers."""
    if not settings.get("csi_deal_alert_enabled", False):
        return []
    min_csi = int(settings.get("csi_deal_min_csi", 12))
    min_pct = float(settings.get("csi_deal_min_savings_pct", 48.0))
    candidates: list[AlertCandidate] = []
    for d in csi_deals:
        if int(d["max_csi"]) < min_csi or float(d["effective_savings_pct"]) < min_pct:
            continue
        ftier = d.get("fulfillment_tier") or get_store_fulfillment_tier(d["store_id"], bool(d.get("is_official_seller", True)))
        if ftier == "baja" or not d.get("is_official_seller", True):
            continue
        match_note = " (EAN exacto)" if d["match_kind"] == "ean" else ""
        eff_str = f"${d['effective_price']:,.0f}".replace(",", COUNTRY.thousands_sep)
        candidates.append(
            AlertCandidate(
                product_key=d["product_key"],
                store_id=d["store_id"],
                store_name=d["store_name"],
                title=d["title"],
                url=d["url"],
                image_url=d.get("image_url", ""),
                seller_name=d.get("seller_name", ""),
                is_official_seller=bool(d.get("is_official_seller", True)),
                alert_type="csi_deal",
                severity="high" if d["effective_savings_pct"] >= 50.0 else "medium",
                price=float(d["current_price"]),
                reference_price=float(d["market_median"]),
                drop_pct=float(d["effective_savings_pct"]),
                reason=(
                    f"Cuotas ganadoras: {d['max_csi']} CSI dejan un costo efectivo de {eff_str} "
                    f"(-{d['effective_savings_pct']:.1f}% vs. {d['peer_count']} tienda(s){match_note})"
                ),
                score=min(95, int(52 + d["effective_savings_pct"] * 0.75 + (4 if d["match_kind"] == "ean" else 0) + (5 if ftier == "alta" else 0))),
                max_csi=int(d["max_csi"]),
                csi_value=float(d["csi_value"]),
                cart_url=str(d.get("cart_url") or ""),
                fulfillment_tier=ftier,
            )
        )
    return candidates


# ---------- Self-Calibrating Spec-Tier p10 Outlier Detector ----------
_SPEC_HARD_BANNED: frozenset[str] = frozenset(
    (
        ACCESSORY_WORDS
        - {
            "ram", "memoria", "disco", "pantalla", "display", "plus", "mini", "edition",
            "teclado", "camara", "bateria", "cooler", "control", "astro",
        }
    )
    | {
        "retro", "juguete", "manual", "libro", "revista", "poster", "caja", "vacia",
        "usado", "usada", "reacondicionado", "refurbished", "outlet",
        "combo", "pc", "armada", "desktop", "escritorio", "all", "one", "aio",
        "watch", "smartwatch", "buds", "airpods", "tab", "tablet", "ipad", "stick", "box",
        "reproductor", "proyector", "impresora", "scanner", "router", "modem",
        "mouse", "parlante", "barra", "soundbar", "silla", "mesa", "rack",
        "mueble", "funda", "protector", "vidrio", "templado", "silicone", "silicona",
        "cover", "cubierta", "cubiertas", "cobertor", "hardshell", "sleeve", "case",
        "bolso", "tapas", "lectora", "stand", "presets", "applecare",
        "juego", "game", "fisico", "digital", "codigo", "card", "gift", "pass",
        "joystick", "dualsense", "joycon", "volante", "pedales", "vr",
        "sodimm", "hdd", "flex", "bisagra", "caddy", "sintonizadora", "armado", "servicio",
        "soporte", "brazo", "mensula", "mensulas", "deflector", "repuesto", "filtro",
        "mario", "zelda", "fifa", "fc25", "fc26", "wolverine", "spider", "horizon", "gran", "turismo",
        "sonic", "pokemon", "kirby", "metroid", "splatoon", "minecraft", "fortnite", "gta",
        "call", "duty", "resident", "evil", "god", "war", "elden", "ring",
    }
)

_HAS_STORAGE_OR_RAM_RE = re.compile(r"\b(4|6|8|12|16|24|32|64|128|256|512)\s*gb\b|\b(1|2|4)\s*tb\b|\bssd\b")
_GPU_TIER_RE = re.compile(r"\b(rtx\s*4060|rtx\s*4070|rtx\s*5060|rtx\s*5070|rtx\s*5080|rtx\s*5090|rx\s*7700|rx\s*7800|rx\s*7900|rx\s*9070)\b")
_MONITOR_HZ_RE = re.compile(r"\b(144|165|170|180|200|240|280|300|360)\s*hz\b")
_SPEC_ACC_HEAD_RE = re.compile(
    r"^(?:bolso|funda|estuche|tapas?|lectora|protector|stand|soporte|carcasa|cable|cargador|bateria|teclado|camara|presets|applecare|repuesto|memoria|disco|ssd|cooler|pantalla|display)\b"
)


def classify_strict_spec_tier(title: str, brand_raw: str = "", category_raw: str = "") -> str | None:
    """Assign ONLY unmistakable high-ticket main electronics & music gear products to a tight spec tier."""
    tn = _strip_clone_clause(normalize_str(title))
    words = set(tn.split())

    if _SPEC_ACC_HEAD_RE.search(tn) or any(
        k in tn for k in ("para macbook", "para ps5", "para notebook", "para laptop", "para elektron", "para line 6", "para strymon", "protector de pantalla")
    ):
        return None

    # 0. High-ticket electronic music gear & boutique pedals (strictly hardware, no software/accessories/used)
    music_banned = MUSIC_ACCESSORY_WORDS | {
        "usado", "usada", "reacondicionado", "refurbished", "outlet", "vacia", "poster", "juguete",
        "protector", "stand", "presets", "bolso",
    }
    if not (words & music_banned):
        if "strymon" in words and any(
            k in tn
            for k in (
                "bigsky", "big sky", "bluesky", "blue sky", "timeline", "mobius",
                "el capistan", "flint", "deco", "iridium", "cloudburst", "nightsky", "zelzah", "volante",
            )
        ):
            return "Pedal Strymon"
        if any(k in tn for k in ("hx stomp", "line 6 helix", "line6 helix", "hx effects")):
            return "Line 6 HX / Helix"
        if "elektron" in words and any(
            k in tn for k in ("digitakt", "digitone", "syntakt", "octatrack", "analog rytm", "analog four")
        ):
            return "Elektron Hardware"
        if "akai" in words and any(k in tn for k in ("mpc one", "mpc live", "mpc x", "mpc key")):
            return "Akai MPC"
        if "korg" in words and any(k in tn for k in ("minilogue", "opsix", "wavestate", "modwave", "multi poly")):
            return "Korg Sintetizador Polifónico"
        if "arturia" in words and any(k in tn for k in ("microfreak", "minifreak", "minibrute 2")):
            return "Arturia MicroFreak / MiniFreak"
        if "roland" in words and any(k in tn for k in ("tr 8s", "tr 6s", "sp 404", "mc 707", "sh 4d")):
            return "Roland Groovebox / TR-8S / SP-404"
        if any(k in words for k in ("moog", "sequential", "nord")) and any(
            k in tn
            for k in (
                "sintetizador", "subsequent", "grandmother", "matriarch", "prophet",
                "take 5", "teo 5", "nord lead", "nord stage", "nord electro",
                "mother 32", "subharmonicon",
            )
        ):
            return "Sintetizador Moog / Sequential / Nord"

    # Allow "digital" only for PlayStation 5 Console edition ("consola ps5 edicion digital")
    banned_here = _SPEC_HARD_BANNED - ({"digital"} if "consola" in words else set())
    if words & banned_here:
        return None

    # 1. Placas de Video RTX / RX (must NOT be a notebook or desktop)
    m_gpu = _GPU_TIER_RE.search(tn)
    if m_gpu and "notebook" not in words and "laptop" not in words and "macbook" not in words:
        if any(k in tn for k in ("gb", "gddr", "geforce", "radeon", "placa", "vga")):
            code = re.sub(r"\s+", " ", m_gpu.group(1)).upper()
            return f"Placa {code}"

    # 2. Consolas principales (strictly requires explicit console hardware phrase!)
    if ("consola" in words and any(k in tn for k in ("playstation 5", "ps5"))) or any(
        k in tn for k in ("ps5 slim", "ps5 pro", "playstation 5 slim", "playstation 5 pro")
    ):
        return "Consola PlayStation 5"
    if "consola" in words and "nintendo switch" in tn and "oled" in words:
        return "Consola Switch OLED"
    if "xbox series x" in tn or "xbox series s" in tn:
        return "Consola Xbox Series"

    # 3. Smart TVs by exact inch bracket (43", 50", 55", 65", 75")
    if any(k in tn for k in ("smart tv", "tv led", "tv qled", "tv oled", "tv 4k", "tv uhd", "tv google", "tv android", "tv nanocell", "tv miniled", "tv")):
        if "monitor" not in words:
            m_sz = _TV_INCH_RE.search(tn)
            if m_sz and m_sz.group(1) in ("43", "50", "55", "65", "75"):
                sz = m_sz.group(1)
                if "oled" in words:
                    return f"Smart TV {sz}\" OLED"
                return f"Smart TV {sz}\""

    # 4. Notebooks by CPU tier (requires notebook/macbook + RAM/SSD marker!)
    if "macbook" in words and any(k in words for k in ("air", "pro", "m1", "m2", "m3", "m4", "m5")):
        return "MacBook"
    if ("notebook" in words or "laptop" in words) and _HAS_STORAGE_OR_RAM_RE.search(tn):
        if any(k in tn for k in ("core i7", "i7 ", "core ultra 7")):
            return "Notebook Core i7"
        if any(k in tn for k in ("core i5", "i5 ", "core ultra 5")):
            return "Notebook Core i5"
        if any(k in tn for k in ("ryzen 7", " r7 ")):
            return "Notebook Ryzen 7"
        if any(k in tn for k in ("ryzen 5", " r5 ")):
            return "Notebook Ryzen 5"
        if any(k in tn for k in ("core i3", "i3 ", "ryzen 3", " r3 ")):
            return "Notebook i3 / Ryzen 3"

    # 5. Flagship Smartphones (requires explicit storage capacity like 128gb/256gb/512gb/1tb!)
    if _HAS_STORAGE_OR_RAM_RE.search(tn):
        if re.search(r"\biphone\s*1[5-7]\b", tn):
            return "iPhone 15 / 16 / 17"
        if re.search(r"\bgalaxy\s*s\s*2[4-6]\b", tn) and "fe" not in words:
            return "Samsung Galaxy S24-S26"
        if re.search(r"\b(motorola|moto)\s*edge\s*[5-7]0\b", tn):
            return "Motorola Edge"

    # 6. Monitores Gamer 144Hz+
    if "monitor" in words and _MONITOR_HZ_RE.search(tn):
        return "Monitor Gamer 144Hz+"

    return None


def compute_spec_benchmarks(
    all_products: list[dict[str, Any]],
    *,
    outlier_ratio: float = 0.40,
    min_group_size: int = 4,
    min_p10_ars: float = money(280000.0),
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Compute live official-retailer p10/median benchmarks and tripwires across strict spec tiers."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in all_products:
        if not p.get("in_stock"):
            continue
        price = float(p.get("current_price") or 0.0)
        if not math.isfinite(price) or price <= 0 or price >= 48_000_000:
            continue
        if (str(p.get("currency") or LOCAL_CURRENCY)).upper() != LOCAL_CURRENCY:
            continue
        tier = classify_strict_spec_tier(p["title"], p.get("brand", ""), p.get("category", ""))
        if tier:
            groups[tier].append(p)

    benchmarks: list[dict[str, Any]] = []
    valid_groups: dict[str, list[dict[str, Any]]] = {}

    for tier, items in sorted(groups.items()):
        # Build official-only, per-retailer deduplicated baseline so 3P ghosts cannot poison p10!
        official_by_retailer: dict[str, list[float]] = defaultdict(list)
        all_by_retailer: dict[str, list[float]] = defaultdict(list)
        for x in items:
            rg = _retailer_group_id(x)
            xp = float(x["current_price"])
            all_by_retailer[rg].append(xp)
            if x.get("is_official_seller", 1):
                official_by_retailer[rg].append(xp)

        baseline_map = official_by_retailer if len(official_by_retailer) >= min_group_size else all_by_retailer
        if len(baseline_map) < min_group_size and len(items) < min_group_size:
            continue
        if len(baseline_map) >= min_group_size:
            prices = sorted(float(statistics.median(v)) for v in baseline_map.values() if v)
        else:
            prices = sorted(float(x["current_price"]) for x in items if x.get("is_official_seller", 1))
            if len(prices) < min_group_size:
                prices = sorted(float(x["current_price"]) for x in items)

        # For small tiers (4 <= N < 10), avoid p10 == min by using index >= 1 (second-lowest official price)
        if len(prices) < 10:
            p10_idx = 1 if len(prices) >= 2 else 0
        else:
            p10_idx = max(1, int(len(prices) * 0.10))
        p10 = prices[p10_idx]
        med = float(statistics.median(prices))
        if p10 < min_p10_ars:
            continue
        tripwire = round(p10 * outlier_ratio, 2)
        benchmarks.append(
            {
                "tier": tier,
                "count": len(items),
                "retailer_count": len(baseline_map),
                "min_price": prices[0],
                "p10_price": p10,
                "median_price": med,
                "tripwire_price": tripwire,
                "_baseline_by_retailer": {rg: float(statistics.median(v)) for rg, v in baseline_map.items() if v},
            }
        )
        valid_groups[tier] = items

    benchmarks.sort(key=lambda b: -b["median_price"])
    return benchmarks, valid_groups


def detect_spec_tier_outliers(
    all_products: list[dict[str, Any]], settings: dict[str, Any]
) -> tuple[list[AlertCandidate], list[dict[str, Any]]]:
    """Detect brand-new or exclusive SKUs priced <= 40% of live leave-one-retailer-out p10 of their spec tier."""
    ratio = float(settings.get("spec_outlier_ratio", 0.40))
    min_ref = max(money(250000.0), float(settings.get("min_reference_price_ars", money(200000.0))))
    benchmarks, valid_groups = compute_spec_benchmarks(
        all_products, outlier_ratio=ratio, min_group_size=4, min_p10_ars=min_ref
    )
    if not settings.get("spec_outlier_enabled", True):
        return [], [{k: v for k, v in b.items() if not k.startswith("_")} for b in benchmarks]

    candidates: list[AlertCandidate] = []
    for bm in benchmarks:
        tier = bm["tier"]
        base_map: dict[str, float] = bm.get("_baseline_by_retailer") or {}
        med = bm["median_price"]
        for p in valid_groups.get(tier, []):
            price = float(p["current_price"])
            if price <= 0:
                continue
            rg = _retailer_group_id(p)
            # Leave-one-retailer-out p10 so a bugged listing cannot lower its own tripwire
            other_prices = sorted(v for k, v in base_map.items() if k != rg)
            if len(other_prices) >= 3:
                eff_idx = 0 if len(other_prices) < 10 else max(0, int(len(other_prices) * 0.10))
                p10 = other_prices[eff_idx]
            else:
                p10 = bm["p10_price"]
            if p10 < min_ref:
                continue
            tripwire = round(p10 * ratio, 2)
            if price <= tripwire:
                drop_vs_med = round((1.0 - price / med) * 100.0, 1)
                drop_vs_p10 = round((1.0 - price / p10) * 100.0, 1)
                is_off = bool(p.get("is_official_seller", 1))
                ftier = get_store_fulfillment_tier(p["store_id"], is_off)
                tier_bonus = 5 if ftier == "alta" else (-5 if ftier == "baja" else 0)
                score = max(10, min(99, int(74 + drop_vs_p10 * 0.25 + (5 if is_off else 0) + tier_bonus)))
                candidates.append(
                    AlertCandidate(
                        product_key=p["product_key"],
                        store_id=p["store_id"],
                        store_name=p["store_name"],
                        title=p["title"],
                        url=p["url"],
                        image_url=p.get("image_url", ""),
                        seller_name=p.get("seller_name", ""),
                        is_official_seller=is_off,
                        alert_type="spec_outlier",
                        severity="critical",
                        price=price,
                        reference_price=round(med, 2),
                        drop_pct=drop_vs_med,
                        reason=(
                            f"Error fuera de escala en {tier}: {drop_vs_p10:.0f}% debajo del piso real "
                            f"de mercado (${p10:,.0f}".replace(",", COUNTRY.thousands_sep) + f", {bm['count']} modelos)"
                        ),
                        score=score,
                        max_csi=int(p.get("max_csi") or 0),
                        csi_value=float(p.get("csi_value") or 0.0),
                        cart_url=str(p.get("cart_url") or ""),
                        fulfillment_tier=ftier,
                        stock_qty=p.get("stock_qty"),
                    )
                )
    public_benchmarks = [{k: v for k, v in b.items() if not k.startswith("_")} for b in benchmarks]
    return candidates, public_benchmarks
