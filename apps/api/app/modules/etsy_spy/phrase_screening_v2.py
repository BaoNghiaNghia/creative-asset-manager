"""Phrase-based Trademark & IP Screener V2 for TikTok Spy (Etsy + Amazon + Design + SEO).

Replaces noisy 1-word token matching with:
1. Clause-aware segmentation (never glues n-grams across `, | / ; : ( ) -` boundaries).
2. Layer 1A: Protected product & material trademarks (Onesie, Velcro, Dri-Fit, Stanley Cup, PopSocket...).
3. Layer 1B: Curated IP / Franchise / Anime / Gaming / Music / Celebrity / Sports & NCAA entities
   + fuzzy edit-distance evasion detection ("Residence Evil" -> "Resident Evil", "Straykid" -> "Stray Kids")
   + bootleg / inspired cue detection.
4. Layer 1C: USPTO Class 025 Phrase Index V2 (`marks_v2.sqlite`), distinguishing Registered Standard
   Character Wordmarks (`LIVE` conflict) from Pending Applications & Stylized/Design marks (`review`),
   while never matching single common English dictionary words.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
import unicodedata

SCREENING_VERSION = "v3"
SOURCE_V2 = "USPTO · Multi-Class IP V3"
SOURCE_V3 = SOURCE_V2
ADVISORY_NOTE = (
    "Automated multi-class phrase and multimodal IP screening is a risk-reduction aid, "
    "not formal legal clearance. Verify active rights with USPTO TSDR."
)

RELEASE_ROOT = Path(__file__).resolve().parents[5]
OPS_ROOT = RELEASE_ROOT.parent.parent.joinpath("ops")
DEFAULT_INDEX_V3 = OPS_ROOT.joinpath("etsy-tm-data", "marks_v3.sqlite")
DEFAULT_INDEX_V2 = OPS_ROOT.joinpath("etsy-tm-data", "marks_v2.sqlite")
FALLBACK_INDEX_V1 = OPS_ROOT.joinpath("etsy-tm-data", "marks.sqlite")

CLAUSE_SPLIT_RE = re.compile(r"[,|/;:\(\)\[\]\{\}\u2013\u2014!?\"\u201c\u201d]+|\s+[-~•·]+\s+")
APOS_RE = re.compile(r"(?<=[a-z0-9])['\u2019`´](?=[a-z0-9])")
AMP_RE = re.compile(r"\s*&\s*")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Blank garment brands: stripped when screening competitor titles so "Comfort Colors 1717"
# does not flag every POD shirt, and checked against target SKU on outbound TikTok SEO copy.
BLANK_GARMENT_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("comfort colors", "C1717", re.compile(r"\b(?:comfort\s+colou?rs?(?:\s+(?:1717|1566|6014|c1717))?|c1717)\b")),
    ("gildan", "GILDAN", re.compile(r"\bgildan(?:\s+(?:18000|18500|5000|5000b|64000|2000|g180|g185|g500))?\b")),
    ("bella canvas", "BC3001", re.compile(r"\bbella\s*\+?\s*canvas(?:\s+3001)?\b")),
    ("jerzees", "JERZEES", re.compile(r"\bjerzees(?:\s+\d{3,5})?\b")),
    ("hanes", "HANES", re.compile(r"\bhanes(?:\s+beefy)?\b")),
    ("next level", "NEXT_LEVEL", re.compile(r"\bnext\s+level(?:\s+(?:3600|6210|apparel))?\b")),
    ("port and company", "PORT_CO", re.compile(r"\bport\s+(?:and|&)\s+company\b")),
    ("independent trading", "IND_TRADING", re.compile(r"\bindependent\s+trading(?:\s+co)?\b")),
    ("shaka wear", "SHAKA", re.compile(r"\bshaka\s+wear\b")),
    ("lane seven", "LANE_SEVEN", re.compile(r"\blane\s+seven\b")),
    ("richardson 112", "R112", re.compile(r"\brichardson\s+112\b")),
)

SKU_ALLOWED_BLANK_CODES: dict[str, frozenset[str]] = {
    "C1717": frozenset({"C1717"}),
    "G500": frozenset({"GILDAN"}),
    "G180": frozenset({"GILDAN"}),
    "G185": frozenset({"GILDAN"}),
}

# Layer 1A — Trademarked product types, fabric technologies, and hardgoods terms
# frequently misused by POD sellers as generic product nouns.
PRODUCT_TM_TERMS: dict[str, str] = {
    "onesie": "Gerber Childrenswear (ONESIES®)",
    "onesies": "Gerber Childrenswear (ONESIES®)",
    "velcro": "Velcro IP Holdings (VELCRO®)",
    "dri fit": "Nike (DRI-FIT®)",
    "drifit": "Nike (DRI-FIT®)",
    "dry fit": "Nike (DRI-FIT® phonetic)",
    "gore tex": "W. L. Gore & Associates (GORE-TEX®)",
    "goretex": "W. L. Gore & Associates (GORE-TEX®)",
    "lycra": "The LYCRA Company (LYCRA®)",
    "thinsulate": "3M (THINSULATE®)",
    "polartec": "Polartec / Milliken (POLARTEC®)",
    "coolmax": "The LYCRA Company (COOLMAX®)",
    "cordura": "INVISTA (CORDURA®)",
    "kevlar": "DuPont (KEVLAR®)",
    "crossfit": "CrossFit, LLC (CROSSFIT®)",
    "zumba": "Zumba Fitness (ZUMBA®)",
    "peloton": "Peloton Interactive (PELOTON®)",
    "popsocket": "PopSockets LLC (POPSOCKETS®)",
    "popsockets": "PopSockets LLC (POPSOCKETS®)",
    "stanley cup": "Stanley / NHL (STANLEY®)",
    "hydro flask": " Helen of Troy (HYDRO FLASK®)",
    "hydroflask": "Helen of Troy (HYDRO FLASK®)",
    "chapstick": "Haleon (CHAPSTICK®)",
    "band aid": "Kenvue / J&J (BAND-AID®)",
    "bandaid": "Kenvue / J&J (BAND-AID®)",
    "polaroid": "Polaroid B.V. (POLAROID®)",
    "sharpie": "Newell Brands (SHARPIE®)",
    "crayola": "Crayola Properties (CRAYOLA®)",
    "frisbee": "Wham-O (FRISBEE®)",
    "hula hoop": "Wham-O (HULA HOOP®)",
    "rollerblade": "Tecnica Group (ROLLERBLADE®)",
    "rollerblades": "Tecnica Group (ROLLERBLADE®)",
    "jacuzzi": "Jacuzzi Inc. (JACUZZI®)",
    "tupperware": "Tupperware Brands (TUPPERWARE®)",
    "thermos": "Thermos L.L.C. (THERMOS®)",
    "kleenex": "Kimberly-Clark (KLEENEX®)",
    "q tip": "Unilever (Q-TIPS®)",
    "q tips": "Unilever (Q-TIPS®)",
    "qtip": "Unilever (Q-TIPS®)",
    "qtips": "Unilever (Q-TIPS®)",
    "post it": "3M (POST-IT®)",
    "scotch tape": "3M (SCOTCH®)",
    "bubble wrap": "Sealed Air (BUBBLE WRAP®)",
    "play doh": "Hasbro (PLAY-DOH®)",
    "playdoh": "Hasbro (PLAY-DOH®)",
    "rubiks": "Spin Master (RUBIK'S®)",
    "rubiks cube": "Spin Master (RUBIK'S®)",
    "hot wheels": "Mattel (HOT WHEELS®)",
    "barbie": "Mattel (BARBIE®)",
    "lego": "LEGO Juris A/S (LEGO®)",
    "legos": "LEGO Juris A/S (LEGO®)",
    "nerf": "Hasbro (NERF®)",
}

# Layer 1B — High-enforcement Franchises, Characters, Gaming, Anime, Music/Celebrities,
# Brands, Sports Leagues & NCAA programs (single coined names + multi-word proper entities).
CURATED_IP_ENTITIES: dict[str, str] = {
    # Entertainment, Cartoons, Movies & Books
    "disney": "Disney",
    "disneyland": "Disney",
    "disney world": "Disney",
    "walt disney": "Disney",
    "mickey mouse": "Disney",
    "minnie mouse": "Disney",
    "donald duck": "Disney",
    "winnie the pooh": "Disney",
    "tinkerbell": "Disney",
    "tinker bell": "Disney",
    "lilo and stitch": "Disney",
    "hakuna matata": "Disney (The Lion King)",
    "lion king": "Disney",
    "toy story": "Disney / Pixar",
    "pixar": "Disney / Pixar",
    "cars land": "Disney / Pixar",
    "lightning mcqueen": "Disney / Pixar",
    "monsters inc": "Disney / Pixar",
    "marvel": "Marvel",
    "avengers": "Marvel",
    "spider man": "Marvel / Sony",
    "spiderman": "Marvel / Sony",
    "peter parker": "Marvel",
    "miles morales": "Marvel",
    "iron man": "Marvel",
    "stark industries": "Marvel",
    "captain america": "Marvel",
    "winter soldier": "Marvel",
    "bucky barnes": "Marvel",
    "doctor doom": "Marvel",
    "dr doom": "Marvel",
    "deadpool": "Marvel",
    "wolverine": "Marvel",
    "x men": "Marvel",
    "xavier institute": "Marvel (X-Men)",
    "loki laufeyson": "Marvel",
    "silent hill": "Konami (Silent Hill)",
    "pyramid head": "Konami (Silent Hill)",
    "raccoon city": "Capcom (Resident Evil)",
    "dungeon crawler carl": "Matt Dinniman / LitRPG",
    "finnick odair": "Lionsgate / The Hunger Games",
    "fiona the hippo": "Cincinnati Zoo (Fiona®)",
    "university of american samoa": "Sony Pictures (Better Call Saul)",
    "noah kahan": "Noah Kahan",
    "kanye west": "Ye / Kanye West",
    "kan west": "Ye / Kanye West (evasion)",
    "yeezy": "Ye / Yeezy",
    "you look like you love me": "Ella Langley & Riley Green",
    "star wars": "Lucasfilm",
    "lucasfilm": "Lucasfilm",
    "darth vader": "Lucasfilm",
    "mandalorian": "Lucasfilm",
    "baby yoda": "Lucasfilm",
    "grogu": "Lucasfilm",
    "chewbacca": "Lucasfilm",
    "obi wan": "Lucasfilm",
    "anakin skywalker": "Lucasfilm",
    "luke skywalker": "Lucasfilm",
    "millennium falcon": "Lucasfilm",
    "harry potter": "Warner Bros",
    "hogwarts": "Warner Bros",
    "gryffindor": "Warner Bros",
    "slytherin": "Warner Bros",
    "hufflepuff": "Warner Bros",
    "ravenclaw": "Warner Bros",
    "hermione granger": "Warner Bros",
    "voldemort": "Warner Bros",
    "dumbledore": "Warner Bros",
    "lord of the rings": "Middle-earth Enterprises",
    "middle earth": "Middle-earth Enterprises",
    "frodo baggins": "Middle-earth Enterprises",
    "gandalf": "Middle-earth Enterprises",
    "mount doom": "Middle-earth Enterprises",
    "batman": "DC Comics",
    "gotham city": "DC Comics",
    "superman": "DC Comics",
    "wonder woman": "DC Comics",
    "harley quinn": "DC Comics",
    "teen titans": "DC Comics",
    "sanrio": "Sanrio",
    "hello kitty": "Sanrio",
    "hellokitty": "Sanrio",
    "kuromi": "Sanrio",
    "cinnamoroll": "Sanrio",
    "my melody": "Sanrio",
    "pompompurin": "Sanrio",
    "pochacco": "Sanrio",
    "keroppi": "Sanrio",
    "chococat": "Sanrio",
    "badtz maru": "Sanrio",
    "snoopy": "Peanuts Worldwide",
    "peanuts": "Peanuts Worldwide",
    "charlie brown": "Peanuts Worldwide",
    "grinch": "Dr. Seuss Enterprises",
    "the grinch": "Dr. Seuss Enterprises",
    "whoville": "Dr. Seuss Enterprises",
    "dr seuss": "Dr. Seuss Enterprises",
    "cat in the hat": "Dr. Seuss Enterprises",
    "rudolph": "The Rudolph Company (Rudolph the Red-Nosed Reindeer)",
    "rudolph the red nosed reindeer": "The Rudolph Company",
    "frosty the snowman": "Warner Chappell / Classic Media",
    "bluey": "Ludo Studio / BBC",
    "bluey heeler": "Ludo Studio / BBC",
    "spongebob": "Viacom / Nickelodeon",
    "spongebob squarepants": "Viacom / Nickelodeon",
    "patrick star": "Viacom / Nickelodeon",
    "squidward": "Viacom / Nickelodeon",
    "bikini bottom": "Viacom / Nickelodeon",
    "sesame street": "Sesame Workshop",
    "cookie monster": "Sesame Workshop",
    "elmo": "Sesame Workshop",
    "kermit the frog": "Disney / Muppets",
    "the muppets": "Disney / Muppets",
    "garfield": "Paws, Inc.",
    "scooby doo": "Hanna-Barbera / WB",
    "shrek": "DreamWorks",
    "looney tunes": "Warner Bros",
    "bugs bunny": "Warner Bros",
    "daffy duck": "Warner Bros",
    "powerpuff girls": "Cartoon Network",
    "adventure time": "Cartoon Network",
    "rick and morty": "Adult Swim / WB",
    "the simpsons": "20th Television",
    "homer simpson": "20th Television",
    "bart simpson": "20th Television",
    "bobs burgers": "20th Television",
    "family guy": "20th Television",
    "south park": "Paramount",
    "stranger things": "Netflix",
    "hellfire club": "Netflix (Stranger Things)",
    "wednesday addams": "MGM / Netflix",
    "beetlejuice": "Warner Bros",
    "home alone": "20th Century Studios",
    "ya filthy animal": "20th Century Studios (Home Alone)",
    "christmas vacation": "Warner Bros (National Lampoon)",
    "national lampoon": "National Lampoon",
    "griswold family": "Warner Bros",
    "clark griswold": "Warner Bros",
    "cousin eddie": "Warner Bros",
    "gilmore girls": "Warner Bros",
    "stars hollow": "Warner Bros (Gilmore Girls)",
    "lukes diner": "Warner Bros (Gilmore Girls)",
    "schitts creek": "Not A Real Company Productions",
    "rose apothecary": "Schitt's Creek IP",
    "the golden girls": "Disney / ABC",
    "golden girls": "Disney / ABC",
    "pirates of the caribbean": "Disney",
    "jack sparrow": "Disney",
    "universal studios": "Universal",
    "jurassic park": "Universal",
    "jurassic world": "Universal",
    "back to the future": "Universal",
    "jaws": "Universal",
    "godzilla": "Toho",
    "hunger games": "Lionsgate",
    "twilight saga": "Lionsgate",
    "edward cullen": "Lionsgate",
    "jacob black": "Lionsgate",
    "basgiath war college": "Entangled / Rebecca Yarros (Fourth Wing)",
    "fourth wing": "Entangled / Rebecca Yarros",
    "acotar": "Sarah J. Maas IP",
    "velaris": "Sarah J. Maas IP",
    "night court": "Sarah J. Maas IP",
    "throne of glass": "Sarah J. Maas IP",
    "elephant and piggie": "Mo Willems IP",
    "reading rainbow": "WNED / Reading Rainbow",
    "care bears": "Cloudco Entertainment",
    "strawberry shortcake": "Shortcake IP Holdings",
    "ninja turtles": "Paramount / Nickelodeon",
    "tmnt": "Paramount / Nickelodeon",
    "transformers": "Hasbro",
    "optimus prime": "Hasbro",
    "dungeons and dragons": "Wizards of the Coast",
    "dungeons dragons": "Wizards of the Coast",
    # Anime & Gaming
    "pokemon": "Nintendo / Pokémon",
    "pikachu": "Nintendo / Pokémon",
    "charizard": "Nintendo / Pokémon",
    "eevee": "Nintendo / Pokémon",
    "gengar": "Nintendo / Pokémon",
    "snorlax": "Nintendo / Pokémon",
    "mewtwo": "Nintendo / Pokémon",
    "nintendo": "Nintendo",
    "super mario": "Nintendo",
    "mario kart": "Nintendo",
    "legend of zelda": "Nintendo",
    "zelda": "Nintendo",
    "hyrule": "Nintendo",
    "animal crossing": "Nintendo",
    "splatoon": "Nintendo",
    "minecraft": "Mojang / Microsoft",
    "roblox": "Roblox Corp",
    "fortnite": "Epic Games",
    "resident evil": "Capcom",
    "leon kennedy": "Capcom (Resident Evil)",
    "leon s kennedy": "Capcom (Resident Evil)",
    "umbrella corp": "Capcom (Resident Evil)",
    "umbrella corporation": "Capcom (Resident Evil)",
    "raccoon city": "Capcom (Resident Evil)",
    "final fantasy": "Square Enix",
    "hollow knight": "Team Cherry",
    "stardew valley": "ConcernedApe",
    "world of warcraft": "Blizzard",
    "elden ring": "FromSoftware / Bandai Namco",
    "baldurs gate": "Wizards of the Coast / Larian",
    "grand theft auto": "Take-Two / Rockstar",
    "cyberpunk 2077": "CD Projekt",
    "cyberpunk edgerunners": "CD Projekt",
    "five nights at freddys": "Scott Cawthon",
    "fnaf": "Scott Cawthon",
    "sonic the hedgehog": "SEGA",
    "studio ghibli": "Studio Ghibli",
    "ghibli": "Studio Ghibli",
    "my neighbor totoro": "Studio Ghibli",
    "totoro": "Studio Ghibli",
    "spirited away": "Studio Ghibli",
    "howls moving castle": "Studio Ghibli",
    "kikis delivery service": "Studio Ghibli",
    "princess mononoke": "Studio Ghibli",
    "ponyototoro": "Studio Ghibli",
    "naruto": "Viz / Shueisha",
    "naruto uzumaki": "Viz / Shueisha",
    "uchiha": "Viz / Shueisha",
    "akatsuki": "Viz / Shueisha",
    "one piece": "Toei / Shueisha",
    "monkey d luffy": "Toei / Shueisha",
    "roronoa zoro": "Toei / Shueisha",
    "dragon ball": "Toei / Bird Studio",
    "goku": "Toei / Bird Studio",
    "vegeta": "Toei / Bird Studio",
    "demon slayer": "Aniplex / Shueisha",
    "tanjiro": "Aniplex / Shueisha",
    "nezuko": "Aniplex / Shueisha",
    "jujutsu kaisen": "MAPPA / Shueisha",
    "satoru gojo": "MAPPA / Shueisha",
    "ryomen sukuna": "MAPPA / Shueisha",
    "attack on titan": "Kodansha",
    "chainsaw man": "MAPPA / Shueisha",
    "pochita": "MAPPA / Shueisha",
    "sailor moon": "Toei / Naoko Takeuchi",
    "delicious in dungeon": "Kadokawa",
    "dungeon meshi": "Kadokawa",
    # Music, Celebrities, Actors & Athletes
    "taylor swift": "Taylor Swift / TAS Rights",
    "taylorswift": "Taylor Swift / TAS Rights",
    "swiftie": "Taylor Swift / TAS Rights",
    "swifties": "Taylor Swift / TAS Rights",
    "eras tour": "Taylor Swift / TAS Rights",
    "the eras tour": "Taylor Swift / TAS Rights",
    "tortured poets department": "Taylor Swift / TAS Rights",
    "harry styles": "Harry Styles",
    "stevie nicks": "Stevie Nicks",
    "fleetwood mac": "Fleetwood Mac",
    "morgan wallen": "Morgan Wallen",
    "luke combs": "Luke Combs",
    "zach bryan": "Zach Bryan",
    "chris stapleton": "Chris Stapleton",
    "post malone": "Post Malone",
    "jelly roll": "Jelly Roll",
    "dolly parton": "Dolly Parton",
    "lainey wilson": "Lainey Wilson",
    "noah kahan": "Noah Kahan",
    "frank ocean": "Frank Ocean",
    "oliver tree": "Oliver Tree",
    "billie eilish": "Billie Eilish",
    "olivia rodrigo": "Olivia Rodrigo",
    "sabrina carpenter": "Sabrina Carpenter",
    "chappell roan": "Chappell Roan",
    "charli xcx": "Charli XCX",
    "lana del rey": "Lana Del Rey",
    "beyonce": "Beyoncé",
    "rihanna": "Rihanna",
    "kendrick lamar": "Kendrick Lamar",
    "travis scott": "Travis Scott",
    "bad bunny": "Bad Bunny",
    "eminem": "Eminem",
    "snoop dogg": "Snoop Dogg",
    "tupac": "Tupac Shakur Estate",
    "tupac shakur": "Tupac Shakur Estate",
    "metallica": "Metallica",
    "nirvana": "Nirvana",
    "pink floyd": "Pink Floyd",
    "led zeppelin": "Led Zeppelin",
    "rolling stones": "The Rolling Stones",
    "the beatles": "Apple Corps (The Beatles)",
    "grateful dead": "Grateful Dead",
    "the cranberries": "The Cranberries",
    "iron maiden": "Iron Maiden",
    "black sabbath": "Black Sabbath",
    "guns n roses": "Guns N' Roses",
    "ac dc": "AC/DC",
    "acdc": "AC/DC",
    "slipknot": "Slipknot",
    "stray kids": "JYP Entertainment (Stray Kids)",
    "straykids": "JYP Entertainment (Stray Kids)",
    "blackpink": "YG Entertainment (BLACKPINK)",
    "bts army": "HYBE (BTS)",
    "ryan gosling": "Celebrity Right of Publicity (Ryan Gosling)",
    "pedro pascal": "Celebrity Right of Publicity (Pedro Pascal)",
    "keanu reeves": "Celebrity Right of Publicity (Keanu Reeves)",
    "adam sandler": "Celebrity Right of Publicity (Adam Sandler)",
    "danny devito": "Celebrity Right of Publicity (Danny DeVito)",
    "joe burrow": "NFLPA / Joe Burrow",
    "jamarr chase": "NFLPA / Ja'Marr Chase",
    "caleb williams": "NFLPA / Caleb Williams",
    "patrick mahomes": "NFLPA / Patrick Mahomes",
    "travis kelce": "NFLPA / Travis Kelce",
    "josh allen": "NFLPA / Josh Allen",
    "lamar jackson": "NFLPA / Lamar Jackson",
    "jaxon smith njigba": "NFLPA / Jaxon Smith-Njigba",
    "saquon barkley": "NFLPA / Saquon Barkley",
    "caitlin clark": "WNBPA / Caitlin Clark",
    "lebron james": "NBPA / LeBron James",
    "stephen curry": "NBPA / Stephen Curry",
    "shohei ohtani": "MLBPA / Shohei Ohtani",
    "kirby smart": "NCAA / Kirby Smart",
    # Brands, Food/Beverage & Retail
    "nike": "Nike",
    "just do it": "Nike (JUST DO IT®)",
    "adidas": "Adidas",
    "lululemon": "Lululemon",
    "carhartt": "Carhartt",
    "patagonia": "Patagonia",
    "the north face": "The North Face",
    "north face": "The North Face",
    "under armour": "Under Armour",
    "new balance": "New Balance",
    "harley davidson": "Harley-Davidson",
    "gucci": "Gucci",
    "balenciaga": "Balenciaga",
    "louis vuitton": "Louis Vuitton",
    "chrome hearts": "Chrome Hearts",
    "fear of god": "Fear of God",
    "dr pepper": " Keurig Dr Pepper",
    "coca cola": "The Coca-Cola Company",
    "diet coke": "The Coca-Cola Company",
    "mountain dew": "PepsiCo",
    "pepsi": "PepsiCo",
    "starbucks": "Starbucks",
    "mcdonalds": "McDonald's",
    "taco bell": "Taco Bell",
    "chick fil a": "Chick-fil-A",
    "chickfila": "Chick-fil-A",
    "buc ees": "Buc-ee's",
    "bucees": "Buc-ee's",
    "costco": "Costco Wholesale",
    "kirkland signature": "Costco Wholesale",
    "trader joes": "Trader Joe's",
    "waffle house": "Waffle House",
    "cracker barrel": "Cracker Barrel",
    "jack daniels": "Jack Daniel's",
    "coors banquet": "Molson Coors",
    "coors light": "Molson Coors",
    "bud light": "Anheuser-Busch",
    "budweiser": "Anheuser-Busch",
    "wild turkey": "Campari (Wild Turkey)",
    "guinness": "Diageo (Guinness)",
    # Major Sports Leagues, Events & NFL/NBA/MLB/NCAA
    "super bowl": "NFL (SUPER BOWL®)",
    "world series": "MLB (WORLD SERIES®)",
    "stanley cup playoffs": "NHL",
    "march madness": "NCAA (MARCH MADNESS®)",
    "final four": "NCAA (FINAL FOUR®)",
    "iron bowl": "NCAA (IRON BOWL®)",
    "chicago bears": "NFL (Chicago Bears)",
    "san francisco 49ers": "NFL (San Francisco 49ers)",
    "minnesota vikings": "NFL (Minnesota Vikings)",
    "dallas cowboys": "NFL (Dallas Cowboys)",
    "philadelphia eagles": "NFL (Philadelphia Eagles)",
    "kansas city chiefs": "NFL (Kansas City Chiefs)",
    "buffalo bills": "NFL (Buffalo Bills)",
    "detroit lions": "NFL (Detroit Lions)",
    "green bay packers": "NFL (Green Bay Packers)",
    "pittsburgh steelers": "NFL (Pittsburgh Steelers)",
    "cincinnati bengals": "NFL (Cincinnati Bengals)",
    "baltimore ravens": "NFL (Baltimore Ravens)",
    "cleveland browns": "NFL (Cleveland Browns)",
    "seattle seahawks": "NFL (Seattle Seahawks)",
    "new york giants": "NFL (New York Giants)",
    "new york jets": "NFL (New York Jets)",
    "miami dolphins": "NFL (Miami Dolphins)",
    "new england patriots": "NFL (New England Patriots)",
    "washington commanders": "NFL (Washington Commanders)",
    "carolina panthers": "NFL (Carolina Panthers)",
    "atlanta falcons": "NFL (Atlanta Falcons)",
    "tampa bay buccaneers": "NFL (Tampa Bay Buccaneers)",
    "new orleans saints": "NFL (New Orleans Saints)",
    "los angeles rams": "NFL (LA Rams)",
    "los angeles chargers": "NFL (LA Chargers)",
    "las vegas raiders": "NFL (Las Vegas Raiders)",
    "denver broncos": "NFL (Denver Broncos)",
    "houston texans": "NFL (Houston Texans)",
    "indianapolis colts": "NFL (Indianapolis Colts)",
    "jacksonville jaguars": "NFL (Jacksonville Jaguars)",
    "tennessee titans": "NFL (Tennessee Titans)",
    "arizona cardinals": "NFL (Arizona Cardinals)",
    "ohio state": "NCAA (Ohio State University)",
    "notre dame": "NCAA (University of Notre Dame)",
    "texas longhorns": "NCAA (University of Texas)",
    "auburn tigers": "NCAA (Auburn University)",
    "florida gators": "NCAA (University of Florida)",
    "alabama crimson tide": "NCAA (University of Alabama)",
    "roll tide": "NCAA (University of Alabama)",
    "georgia bulldogs": "NCAA (University of Georgia)",
    "georgia football": "NCAA (University of Georgia)",
    "how bout them dawgs": "NCAA (Georgia Bulldogs slogan)",
    "michigan wolverines": "NCAA (University of Michigan)",
    "penn state": "NCAA (Penn State University)",
    "oregon ducks": "NCAA (University of Oregon)",
    "tennessee volunteers": "NCAA (University of Tennessee)",
    "lsu tigers": "NCAA (LSU)",
    "clemson tigers": "NCAA (Clemson University)",
    "oklahoma sooners": "NCAA (University of Oklahoma)",
    "hillman college": "A Different World TV IP (Hillman College)",
}

# Multi-word high-evasion targets checked with tight fuzzy matching (catches "Residence Evil", "Stray Kid", "Dr Peper", "Harri Potter").
FUZZY_IP_TARGETS: tuple[tuple[str, tuple[str, ...], str], ...] = tuple(
    (phrase, tuple(phrase.split()), owner)
    for phrase, owner in CURATED_IP_ENTITIES.items()
    if 2 <= len(phrase.split()) <= 3 and len(phrase) >= 9
)

# Function words, basic conversational words, and generic POD apparel/recipient/style words.
# A Class 025 database n-gram composed *entirely* of these words (e.g. "i am", "my dad", "party shirt",
# "vintage retro", "cool aunt", "big brother", "best friends") is ordinary descriptive/ornamental speech.
BASIC_OR_POD_WORDS = frozenset("""
a an the and or but nor so yet for of in on at to by with from into onto upon about above after again
against all almost alone along already also always am among around as ask away back be became because
become been before began behind being believe below best better between beyond big both boy boys bring
brother brothers built buy call came can cannot care cat cats cause change child children city classic
clean close club coffee cold color colors come comes cool cozy country crew cute dad dads dark daughter
daughters day days dear deep did different do does dog dogs doing done dont down drink each early easy
eat end enough even ever every everyone everything eye eyes face fact fall family fan far farm fast
father favorite feel feet few find fine first five flower floral food foot for found four free friend
friends full fun funny future game games gave get gets getting gift gifts girl girls give gives go god
goes going gold good got grandma grandpa great green group grow guy guys had half hand hands happen
happy hard has hat have having he head heart help her here hers herself high him himself his hold
holiday home hope hot hour house how however husband i idea if ill im important in inside instead into
is it its itself job just keep kids kind king know known lady large last late later laughigh lead learn
least leave left less let lets life light like likely line little live lives living long look looking
looks lost lot love loved lover lovers loves lucky made make makes making man many mama may maybe me
mean men merry might mind mine miss mom moms money month moon more morning most mother mountain move
much music must my myself name nature near need never new next nice night nine no nobody none nor not
nothing now number ocean off often oh ok okay old on once one ones only open order other others our
ours out outside over own page papa part party past pay people per person pet phone photo pick picture
pink place plan plant play please plus point poor pop power pretty problem proud puppy put queen quite
rain rather reach read reading ready real really red remember rest retro rich right river road rock
room rose round run running said same santa santas saw say saying says school sea season second see
seem seen self send sense set seven several she shirt shirts shoe shoes shop short show side sign
simple since sing sister sisters six size sky sleep small smile snow so some somebody someone something
sometimes son sons soon sorry soul sound south space speak special spring stand star stars start state
stay step still stop story street strong student style such summer sun sunday sundays super support
sure sweater sweatshirt sweatshirts sweet system table take taken taking talk teach teacher teachers
team tech tee tees tell ten thank thanks that the their theirs them themselves then there these they
thing things think thinking third this those though thought three through time times today together
told tomorrow too top tops total touch tour toward town trade trendy trip true try turn two ugly uncle
under until up upon us usa use used using usually vacation very vibe vibes vintage visit voice wait
walk want warm was watch water wave way we wear weather week well went were west what whatever when
where whether which while white who whole whom whose why wife wild will wind window winter wish with
within without woman women wonderful wood word words work working world worry would write wrong year
years yes yesterday yet you young your yours yourself youth
""".split())

DANGLING_START_WORDS = frozenset({
    "and", "or", "but", "of", "with", "from", "than", "into", "onto", "upon", "to", "for", "at", "by",
})
DANGLING_END_WORDS = frozenset({
    "of", "for", "with", "to", "in", "on", "at", "by", "from", "into", "onto", "and", "or", "but",
    "is", "are", "was", "were", "will", "be", "am", "have", "has", "had", "do", "does", "did",
    "the", "a", "an", "my", "your", "his", "her", "our", "their", "its", "this", "that", "these", "those",
})
GARMENT_TAIL_WORDS = frozenset({
    "shirt", "shirts", "tshirt", "tshirts", "tee", "tees", "hoodie", "hoodies",
    "sweatshirt", "sweatshirts", "crewneck", "crewnecks", "sweater", "sweaters",
    "apparel", "clothing", "wear", "merch", "outfit", "gift", "gifts", "top", "tank",
})

# Ubiquitous English animal names, drinks, natural phenomena, and ornamental POD idioms
# that appear in USPTO Class 025 as third-party clothing label names, not exclusive phrase rights
# over descriptive/ornamental decorative shirt themes.
ORDINARY_DESCRIPTIVE_PHRASES = frozenset({
    "silly goose",
    "golden retriever",
    "pit bull",
    "teddy bear",
    "black sheep",
    "black cat",
    "t rex",
    "oh deer",
    "espresso martini",
    "x ray",
    "solar system",
    "starry night",
    "great lakes",
    "american football",
    "black gold",
    "black and gold",
    "tropical palm",
    "blue wave",
    "new wave",
    "gold thread",
    "rose letter",
    "vintage iron",
    "american classic",
    "merry and bright",
    "merry bright",
    "santas favorite",
    "black santa",
    "give thanks",
    "child of god",
    "be still",
    "be the light",
    "so loved",
    "we are family",
    "i love you",
    "old school",
    "dad joke",
    "sunday funday",
    "hot mess",
    "gym rat",
    "brew crew",
    "tech support",
    "pew pew",
    "hide and seek",
    "true story",
    "no doubt",
    "all wet",
    "bend over",
    "lights out",
    "first down",
    "bad influence",
    "lucky in love",
    "love language",
    "i got this",
    "i know a guy",
    "im cold",
    "everything is fine",
    "making memories together",
    "greatest of all time",
    "for the birds",
    "respect the locals",
    "lookin like a snack",
    "puppy kisses",
    "reel cool",
    "just pretend",
    "be patient",
    "life is full of important choices",
    "shirts that go hard",
    "literacy and justice for all",
    "the brown",
    "the black",
    "the white",
    "the green",
    "the blue",
    "the red",
})

BOOTLEG_RE = re.compile(r"\bbootleg\b", re.IGNORECASE)
INSPIRED_CUE_RE = re.compile(r"\b(?:inspired|fan\s*art|parody|homage)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ScreeningVerdict:
    status: str
    risk: str
    matches: list[dict[str, Any]]
    live_count: int
    dead_count: int
    unknown_count: int
    primary_conflict: str | None = None
    source: str = SOURCE_V2
    decision: str = "clean"
    scrub_terms: tuple[str, ...] = ()


def resolve_index_path() -> Path:
    override = (
        os.getenv("CAM_ETSY_TM_INDEX_V3_PATH", "").strip()
        or os.getenv("CAM_ETSY_TM_INDEX_V2_PATH", "").strip()
    )
    if override:
        return Path(override)
    if DEFAULT_INDEX_V3.is_file():
        return DEFAULT_INDEX_V3
    if DEFAULT_INDEX_V2.is_file():
        return DEFAULT_INDEX_V2
    return FALLBACK_INDEX_V1


def open_index(path: Path | None = None) -> sqlite3.Connection:
    target = path or resolve_index_path()
    db = sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.2)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA cache_size=-6144")
    return db


def fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_clause_text(text: str, *, strip_blanks: bool = True) -> str:
    lowered = APOS_RE.sub("", fold_ascii(text).casefold())
    if "&" in lowered:
        lowered = AMP_RE.sub(" and ", lowered)
    cleaned = NON_ALNUM_RE.sub(" ", lowered).strip()
    if strip_blanks and cleaned:
        for _label, _code, pattern in BLANK_GARMENT_PATTERNS:
            cleaned = pattern.sub(" ", cleaned)
        cleaned = " ".join(cleaned.split())
    return cleaned


def split_clauses(text: str, *, strip_blanks: bool = True) -> list[list[str]]:
    if not text or not text.strip():
        return []
    clauses: list[list[str]] = []
    for raw_clause in CLAUSE_SPLIT_RE.split(text):
        normed = normalize_clause_text(raw_clause, strip_blanks=strip_blanks)
        if normed:
            tokens = normed.split()[:48]
            if tokens:
                clauses.append(tokens)
    return clauses


def _is_meaningful_uspto_phrase(tokens: list[str], phrase: str) -> bool:
    if len(tokens) < 2 or len(tokens) > 7:
        return False
    if phrase in ORDINARY_DESCRIPTIVE_PHRASES:
        return False
    if tokens[0] in DANGLING_START_WORDS or tokens[-1] in DANGLING_END_WORDS:
        return False
    if all(len(t) <= 1 or t.isdigit() for t in tokens):
        return False
    if sum(len(t) == 1 for t in tokens) >= 2:
        return False
    if len(tokens) == 2 and tokens[0] == "the" and tokens[1] in BASIC_OR_POD_WORDS:
        return False
    if len(tokens) == 2 and (tokens[0] in GARMENT_TAIL_WORDS or tokens[1] in GARMENT_TAIL_WORDS):
        return False
    if all(t in BASIC_OR_POD_WORDS or t.isdigit() for t in tokens):
        return False
    return True


def _detect_curated_and_fuzzy(
    clauses: list[list[str]],
    *,
    raw_text: str,
    surface: str,
    allow_product_terms: bool = True,
    tenant_ip_rules: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    hits: dict[str, dict[str, Any]] = {}
    memory_rules = tenant_ip_rules or {}

    # Check compact D&D / AC/DC style markers in raw text before punctuation stripping
    if re.search(r"(?<![a-z0-9])d\s*&\s*d(?![a-z0-9])", raw_text, re.IGNORECASE):
        hits["d&d"] = {
            "markText": "d&d",
            "matchedText": "D&D",
            "serialNumber": "IP-DND",
            "liveStatus": "LIVE",
            "source": "Protected IP / Brand",
            "statusCode": "CURATED_IP",
            "class": "025/IP",
            "registered": True,
            "stdChar": True,
            "category": "ip_entity",
            "owner": "Wizards of the Coast (D&D®)",
            "surface": surface,
            "severity": "conflict",
        }

    for tokens in clauses:
        n = len(tokens)
        for size in range(min(n, 5), 0, -1):
            for start in range(n - size + 1):
                span_tokens = tokens[start : start + size]
                phrase = " ".join(span_tokens)
                if allow_product_terms and phrase in PRODUCT_TM_TERMS:
                    hits.setdefault(
                        f"prod:{phrase}",
                        {
                            "markText": phrase,
                            "matchedText": phrase,
                            "serialNumber": "PRODUCT-TM",
                            "liveStatus": "LIVE",
                            "source": "Product Term TM",
                            "statusCode": "PRODUCT_TM",
                            "class": "025/Product",
                            "registered": True,
                            "stdChar": True,
                            "category": "product_term",
                            "owner": PRODUCT_TM_TERMS[phrase],
                            "surface": surface,
                            "severity": "conflict",
                            "isHardIp": False,
                        },
                    )
                    continue
                if phrase in memory_rules:
                    rule = memory_rules[phrase]
                    hits.setdefault(
                        f"mem:{phrase}",
                        {
                            "markText": phrase,
                            "matchedText": phrase,
                            "serialNumber": "IP-MEMORY",
                            "liveStatus": "LIVE",
                            "source": "CAM Closed-Loop IP Memory V3",
                            "statusCode": "IP_MEMORY",
                            "class": "IP/Memory",
                            "registered": True,
                            "stdChar": True,
                            "category": "ip_memory",
                            "owner": str(rule.get("owner") or "Closed-Loop IP Memory"),
                            "surface": surface,
                            "severity": "conflict",
                            "isHardIp": True,
                        },
                    )
                    continue
                if phrase in CURATED_IP_ENTITIES:
                    # Avoid redundant sub-phrases if a longer curated entity already matched
                    if any(
                        k.startswith("ip:") and phrase in k[3:] and phrase != k[3:]
                        for k in hits
                    ):
                        continue
                    hits.setdefault(
                        f"ip:{phrase}",
                        {
                            "markText": phrase,
                            "matchedText": phrase,
                            "serialNumber": "IP-ENTITY",
                            "liveStatus": "LIVE",
                            "source": "Protected IP / Brand",
                            "statusCode": "CURATED_IP",
                            "class": "025/IP",
                            "registered": True,
                            "stdChar": True,
                            "category": "ip_entity",
                            "owner": CURATED_IP_ENTITIES[phrase],
                            "surface": surface,
                            "severity": "conflict",
                            "isHardIp": True,
                        },
                    )

        # Fuzzy evasion detector: catches 1-2 char misspellings on multi-word franchises
        # such as "Residence Evil" -> "Resident Evil", "Stray Kid" -> "Stray Kids", "Dr Peper" -> "Dr Pepper"
        for size in (2, 3):
            if n < size:
                continue
            for start in range(n - size + 1):
                span = tokens[start : start + size]
                candidate = " ".join(span)
                if candidate in CURATED_IP_ENTITIES or len(candidate) < 9:
                    continue
                first_char = span[0][0]
                last_first_char = span[-1][0]
                for target_phrase, target_toks, owner in FUZZY_IP_TARGETS:
                    if len(target_toks) != size:
                        continue
                    if target_toks[0][0] != first_char or target_toks[-1][0] != last_first_char:
                        continue
                    if abs(len(candidate) - len(target_phrase)) > 2:
                        continue
                    # Require every token to be >= 0.80 similar and overall >= 0.88 similar,
                    # AND avoid matching ordinary English pairs like "starry night" -> "star wars".
                    overall = SequenceMatcher(None, candidate, target_phrase).ratio()
                    if overall < 0.88:
                        continue
                    tok_sims = [
                        SequenceMatcher(None, a, b).ratio()
                        for a, b in zip(span, target_toks)
                    ]
                    if min(tok_sims) >= 0.78 and any(a == b for a, b in zip(span, target_toks)):
                        hits.setdefault(
                            f"fuzzy:{target_phrase}",
                            {
                                "markText": target_phrase,
                                "matchedText": candidate,
                                "serialNumber": "IP-EVASION",
                                "liveStatus": "LIVE",
                                "source": "Protected IP / Fuzzy Evasion",
                                "statusCode": "FUZZY_IP",
                                "class": "025/IP",
                                "registered": True,
                                "stdChar": True,
                                "category": "fuzzy_evasion",
                                "owner": owner,
                                "surface": surface,
                                "severity": "conflict",
                            },
                        )
                        break

        # Also catch concatenated multi-word evasions like "straykid" -> "straykids"
        for tok in tokens:
            if len(tok) >= 8 and tok not in BASIC_OR_POD_WORDS:
                for single_target in ("straykids", "hellokitty", "spiderman", "taylorswift", "spongebob", "chickfila", "harleydavidson"):
                    if tok != single_target and abs(len(tok) - len(single_target)) <= 1:
                        if SequenceMatcher(None, tok, single_target).ratio() >= 0.88:
                            hits.setdefault(
                                f"fuzzy:{single_target}",
                                {
                                    "markText": single_target,
                                    "matchedText": tok,
                                    "serialNumber": "IP-EVASION",
                                    "liveStatus": "LIVE",
                                    "source": "Protected IP / Fuzzy Evasion",
                                    "statusCode": "FUZZY_IP",
                                    "class": "025/IP",
                                    "registered": True,
                                    "stdChar": True,
                                    "category": "fuzzy_evasion",
                                    "owner": CURATED_IP_ENTITIES.get(single_target, "Protected IP"),
                                    "surface": surface,
                                    "severity": "conflict",
                                },
                            )

    if BOOTLEG_RE.search(raw_text):
        has_ip_conflict = any(m["severity"] == "conflict" for m in hits.values())
        hits.setdefault(
            "cue:bootleg",
            {
                "markText": "bootleg style cue",
                "matchedText": "bootleg",
                "serialNumber": "CUE-BOOTLEG",
                "liveStatus": "LIVE" if has_ip_conflict else "REVIEW",
                "source": "Bootleg / Celebrity Cue",
                "statusCode": "BOOTLEG_CUE",
                "class": "IP/Publicity",
                "registered": False,
                "stdChar": True,
                "category": "bootleg_cue",
                "surface": surface,
                "severity": "conflict" if has_ip_conflict else "review",
            },
        )

    return list(hits.values())


def _index_columns(index: sqlite3.Connection) -> set[str]:
    return {row[1] for row in index.execute("PRAGMA table_info(marks)").fetchall()}


def _index_has_std_char(index: sqlite3.Connection) -> bool:
    return "std_char" in _index_columns(index)


def _index_has_v3(index: sqlite3.Connection) -> bool:
    cols = _index_columns(index)
    return {"supp_reg", "incontestable", "in_025", "ent_mask"}.issubset(cols)


def _format_class_badge(has_025: int, c009: int, c016: int, c028: int, c041: int) -> str:
    classes: list[str] = []
    if c009:
        classes.append("009")
    if c016:
        classes.append("016")
    if has_025:
        classes.append("025")
    if c028:
        classes.append("028")
    if c041:
        classes.append("041")
    return ",".join(classes) if classes else "025"


def _enrich_curated_serials(
    index: sqlite3.Connection | None,
    curated_hits: list[dict[str, Any]],
) -> None:
    if index is None or not curated_hits:
        return
    lookup_terms = list({
        m["markText"]
        for m in curated_hits
        if not re.fullmatch(r"[0-9]{8}", str(m.get("serialNumber") or ""))
    })
    if not lookup_terms:
        return
    has_std = _index_has_std_char(index)
    order_std = "std_char DESC, " if has_std else ""
    rows = index.execute(
        f"SELECT phrase, serial FROM ("
        f"SELECT phrase, serial, row_number() OVER ("
        f"PARTITION BY phrase ORDER BY (state='LIVE') DESC, registered DESC, {order_std}serial DESC"
        f") AS rn FROM marks WHERE phrase IN ({','.join('?' for _ in lookup_terms)})"
        f") WHERE rn = 1",
        lookup_terms,
    ).fetchall()
    serial_by_phrase = {
        phrase: serial for phrase, serial in rows if re.fullmatch(r"[0-9]{8}", str(serial or ""))
    }
    for hit in curated_hits:
        sn = serial_by_phrase.get(hit["markText"])
        if sn:
            hit["serialNumber"] = sn


def _query_uspto_phrases(
    index: sqlite3.Connection,
    clauses: list[list[str]],
    *,
    surface: str,
    already_matched_phrases: set[str],
) -> list[dict[str, Any]]:
    candidate_phrases: dict[str, int] = {}
    for clause_idx, tokens in enumerate(clauses):
        n = len(tokens)
        for size in range(min(n, 7), 1, -1):
            for start in range(n - size + 1):
                span = tokens[start : start + size]
                phrase = " ".join(span)
                if phrase in already_matched_phrases:
                    continue
                if not _is_meaningful_uspto_phrase(span, phrase):
                    continue
                if phrase not in candidate_phrases or clause_idx < candidate_phrases[phrase]:
                    candidate_phrases[phrase] = clause_idx
                if len(candidate_phrases) >= 160:
                    break
            if len(candidate_phrases) >= 160:
                break

    phrases = list(candidate_phrases)
    if not phrases:
        return []

    if _index_has_v3(index):
        placeholders = ",".join("?" for _ in phrases)
        sql_v3 = (
            "SELECT "
            "  phrase, "
            "  MAX(CASE WHEN state='LIVE' THEN 2 WHEN state='UNKNOWN' THEN 1 ELSE 0 END) AS state_rank, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND std_char=1 THEN serial END) AS prin_std_serial, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND std_char=1 THEN serial END) AS reg_std_serial, "
            "  MAX(CASE WHEN state='LIVE' THEN serial END) AS live_serial, "
            "  MAX(serial) AS any_serial, "
            "  MAX(CASE WHEN state='LIVE' THEN code END) AS live_code, "
            "  MAX(code) AS any_code, "
            "  MAX(CASE WHEN state='LIVE' THEN registered ELSE 0 END) AS live_reg, "
            "  MAX(CASE WHEN state='LIVE' THEN std_char ELSE 0 END) AS live_std, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 THEN 1 ELSE 0 END) AS has_prin_reg, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=1 THEN 1 ELSE 0 END) AS has_supp_reg, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND incontestable=1 THEN 1 ELSE 0 END) AS has_incontest, "
            "  MAX(CASE WHEN state='LIVE' AND in_025=1 THEN 1 ELSE 0 END) AS has_live_025, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND in_025=1 THEN 1 ELSE 0 END) AS has_prin_025, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND (ent_mask & 1) != 0 THEN 1 ELSE 0 END) AS c009, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND (ent_mask & 2) != 0 THEN 1 ELSE 0 END) AS c016, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND (ent_mask & 4) != 0 THEN 1 ELSE 0 END) AS c028, "
            "  MAX(CASE WHEN state='LIVE' AND registered=1 AND supp_reg=0 AND (ent_mask & 8) != 0 THEN 1 ELSE 0 END) AS c041, "
            "  MAX(CASE WHEN in_025=1 THEN 1 ELSE 0 END) AS any_025 "
            f"FROM marks WHERE phrase IN ({placeholders}) GROUP BY phrase"
        )
        v3_rows = index.execute(sql_v3, phrases).fetchall()
        v3_parsed: dict[str, tuple[Any, ...]] = {}
        live_phrases_v3: list[str] = []
        for row in v3_rows:
            phrase = str(row[0])
            state_rank = int(row[1] or 0)
            has_live_025 = int(row[13] or 0)
            has_prin_025 = int(row[14] or 0)
            c009, c016, c028, c041 = int(row[15] or 0), int(row[16] or 0), int(row[17] or 0), int(row[18] or 0)
            prin_class_count = has_prin_025 + c009 + c016 + c028 + c041
            has_incontest = int(row[12] or 0)
            any_025 = int(row[19] or 0)

            if state_rank == 2 and not has_live_025:
                if prin_class_count < 2 and not (has_incontest and (c016 or c028 or c041)):
                    continue
            elif state_rank < 2 and not any_025:
                continue

            v3_parsed[phrase] = row
            if state_rank == 2:
                live_phrases_v3.append(phrase)

        matches_v3: list[dict[str, Any]] = []
        for phrase, row in v3_parsed.items():
            if any(lp != phrase and f" {phrase} " in f" {lp} " for lp in live_phrases_v3):
                continue
            (
                _p,
                state_rank,
                prin_std_serial,
                reg_std_serial,
                live_serial,
                any_serial,
                live_code,
                any_code,
                live_reg,
                live_std,
                has_prin_reg,
                has_supp_reg,
                has_incontest,
                has_live_025,
                has_prin_025,
                c009,
                c016,
                c028,
                c041,
                _any_025,
            ) = row
            serial = str(prin_std_serial or reg_std_serial or live_serial or any_serial or "")
            if not re.fullmatch(r"[0-9]{8}", serial):
                continue
            code = str(live_code or any_code or "")
            prin_class_count = int(has_prin_025 or 0) + int(c009 or 0) + int(c016 or 0) + int(c028 or 0) + int(c041 or 0)
            class_badge = _format_class_badge(int(has_live_025 or 0), int(c009 or 0), int(c016 or 0), int(c028 or 0), int(c041 or 0))
            clause_idx = candidate_phrases.get(phrase, 0)
            is_hard_ip = False

            if state_rank == 2:
                if prin_std_serial and prin_class_count >= 2:
                    severity = "conflict"
                    live_status = "LIVE"
                    category = "uspto_multiclass_ip"
                    is_hard_ip = True
                elif not has_live_025:
                    severity = "review"
                    live_status = "REVIEW"
                    category = "uspto_entertainment_mark"
                elif not has_prin_reg and has_supp_reg:
                    if surface == "outbound_copy":
                        severity = "conflict"
                        live_status = "LIVE"
                    elif surface == "title":
                        severity = "scrub_seo"
                        live_status = "SCRUB_SEO"
                    else:
                        severity = "review"
                        live_status = "REVIEW"
                    category = "uspto_supplemental_025"
                elif prin_std_serial:
                    if surface in ("outbound_copy", "lookup"):
                        severity = "conflict"
                        live_status = "LIVE"
                        category = "uspto_wordmark"
                    elif surface == "design_slogan":
                        if has_incontest:
                            severity = "conflict"
                            live_status = "LIVE"
                            category = "uspto_incontestable_025"
                        else:
                            severity = "review"
                            live_status = "REVIEW"
                            category = "uspto_ornamental_025"
                    else:
                        if has_incontest:
                            severity = "conflict"
                            live_status = "LIVE"
                            category = "uspto_incontestable_025"
                        elif clause_idx >= 1:
                            severity = "scrub_seo"
                            live_status = "SCRUB_SEO"
                            category = "uspto_seo_filler_025"
                        else:
                            severity = "review"
                            live_status = "REVIEW"
                            category = "uspto_ornamental_025"
                elif live_std and not live_reg:
                    severity = "review"
                    live_status = "PENDING"
                    category = "uspto_pending"
                else:
                    severity = "review"
                    live_status = "REVIEW"
                    category = "uspto_stylized"
            elif state_rank == 1:
                severity = "review"
                live_status = "REVIEW"
                category = "uspto_unknown"
            else:
                severity = "dead"
                live_status = "DEAD"
                category = "uspto_dead"

            matches_v3.append(
                {
                    "markText": phrase,
                    "matchedText": phrase,
                    "serialNumber": serial,
                    "liveStatus": live_status,
                    "source": SOURCE_V2,
                    "statusCode": code,
                    "class": class_badge,
                    "classes": class_badge,
                    "registered": bool(live_reg if state_rank == 2 else True),
                    "stdChar": bool(live_std if state_rank == 2 else True),
                    "supplemental": bool(has_supp_reg and not has_prin_reg),
                    "incontestable": bool(has_incontest),
                    "multiClass": prin_class_count >= 2,
                    "isHardIp": is_hard_ip,
                    "category": category,
                    "surface": surface,
                    "severity": severity,
                }
            )
        return matches_v3

    has_std = _index_has_std_char(index)
    if has_std:
        sql = (
            "SELECT phrase, serial, state, code, registered, std_char FROM ("
            "SELECT phrase, serial, state, code, registered, std_char, "
            "row_number() OVER ("
            "PARTITION BY phrase, state "
            "ORDER BY std_char DESC, registered DESC, serial DESC"
            ") AS rn FROM marks WHERE phrase IN ("
            + ",".join("?" for _ in phrases)
            + ")) WHERE rn = 1 "
            "ORDER BY (state='LIVE') DESC, std_char DESC, registered DESC, length(phrase) DESC, serial DESC"
        )
        rows = index.execute(sql, phrases).fetchall()
    else:
        sql = (
            "SELECT phrase, serial, state, code, registered, 1 AS std_char FROM ("
            "SELECT phrase, serial, state, code, registered, "
            "row_number() OVER ("
            "PARTITION BY phrase, state "
            "ORDER BY registered DESC, serial DESC"
            ") AS rn FROM marks WHERE phrase IN ("
            + ",".join("?" for _ in phrases)
            + ")) WHERE rn = 1 "
            "ORDER BY (state='LIVE') DESC, registered DESC, length(phrase) DESC, serial DESC"
        )
        rows = index.execute(sql, phrases).fetchall()

    by_phrase: dict[str, list[tuple[str, str, str, int, int]]] = {}
    for phrase, serial, state, code, registered, std_char in rows:
        if not re.fullmatch(r"[0-9]{8}", str(serial or "")):
            continue
        by_phrase.setdefault(phrase, []).append(
            (str(serial), str(state), str(code or ""), int(bool(registered)), int(bool(std_char)))
        )

    live_phrases = [
        p for p, entries in by_phrase.items() if any(e[1] == "LIVE" for e in entries)
    ]

    matches: list[dict[str, Any]] = []
    for phrase, entries in by_phrase.items():
        if any(lp != phrase and f" {phrase} " in f" {lp} " for lp in live_phrases):
            continue
        entries.sort(
            key=lambda e: (
                e[1] != "LIVE",
                e[1] != "UNKNOWN",
                -e[4],
                -e[3],
            )
        )
        serial, state, code, registered, std_char = entries[0]
        if state == "LIVE":
            if std_char == 1 and registered == 1:
                severity = "conflict"
                live_status = "LIVE"
                category = "uspto_wordmark"
            elif std_char == 1 and registered == 0:
                severity = "review"
                live_status = "PENDING"
                category = "uspto_pending"
            else:
                severity = "review"
                live_status = "REVIEW"
                category = "uspto_stylized"
        elif state == "UNKNOWN":
            severity = "review"
            live_status = "REVIEW"
            category = "uspto_unknown"
        else:
            severity = "dead"
            live_status = "DEAD"
            category = "uspto_dead"

        matches.append(
            {
                "markText": phrase,
                "matchedText": phrase,
                "serialNumber": serial,
                "liveStatus": live_status,
                "source": SOURCE_V2,
                "statusCode": code,
                "class": "025",
                "registered": bool(registered),
                "stdChar": bool(std_char),
                "category": category,
                "surface": surface,
                "severity": severity,
            }
        )
    return matches


def _finalize_verdict(all_matches: list[dict[str, Any]]) -> ScreeningVerdict:
    severity_rank = {"conflict": 0, "review": 1, "scrub_seo": 2, "dead": 3}
    all_matches.sort(
        key=lambda m: (
            severity_rank.get(m.get("severity", "dead"), 4),
            0 if m.get("category") in ("ip_memory", "product_term", "ip_entity", "fuzzy_evasion", "uspto_multiclass_ip") else 1,
            -len(str(m.get("markText") or "")),
        )
    )
    live_conflicts = [m for m in all_matches if m.get("severity") == "conflict"]
    reviews = [m for m in all_matches if m.get("severity") == "review"]
    scrubs = [m for m in all_matches if m.get("severity") == "scrub_seo"]
    deads = [m for m in all_matches if m.get("severity") == "dead"]

    scrub_terms = tuple(
        dict.fromkeys(
            str(m.get("markText") or "").strip()
            for m in scrubs
            if str(m.get("markText") or "").strip()
        )
    )

    if live_conflicts:
        risk = "potential_conflict"
        primary = str(live_conflicts[0].get("markText") or "")
        decision = "block_ip"
    elif reviews:
        risk = "warning"
        primary = str(reviews[0].get("markText") or "")
        decision = "review_ornamental"
    elif scrubs:
        risk = "no_match"
        primary = None
        decision = "safe_scrub_seo"
    elif deads:
        risk = "dead_only"
        primary = None
        decision = "clean"
    else:
        risk = "no_match"
        primary = None
        decision = "clean"

    capped = (live_conflicts + reviews + scrubs + deads)[:12]
    return ScreeningVerdict(
        status="complete",
        risk=risk,
        matches=capped,
        live_count=len(live_conflicts),
        dead_count=len(deads),
        unknown_count=len(reviews),
        primary_conflict=primary,
        source=SOURCE_V2,
        decision=decision,
        scrub_terms=scrub_terms,
    )


def screen_text(
    text: str,
    *,
    index: sqlite3.Connection | None = None,
    surface: str = "title",
    strip_blanks: bool = True,
    allow_product_terms: bool = True,
    tenant_ip_rules: dict[str, dict[str, Any]] | None = None,
) -> ScreeningVerdict:
    if not text or not text.strip():
        return ScreeningVerdict(
            status="complete",
            risk="no_match",
            matches=[],
            live_count=0,
            dead_count=0,
            unknown_count=0,
            primary_conflict=None,
            source=SOURCE_V2,
        )
    clauses = split_clauses(text, strip_blanks=strip_blanks)
    if not clauses:
        return ScreeningVerdict(
            status="complete",
            risk="no_match",
            matches=[],
            live_count=0,
            dead_count=0,
            unknown_count=0,
            primary_conflict=None,
            source=SOURCE_V2,
        )

    curated_hits = _detect_curated_and_fuzzy(
        clauses,
        raw_text=text,
        surface=surface,
        allow_product_terms=allow_product_terms,
        tenant_ip_rules=tenant_ip_rules,
    )
    _enrich_curated_serials(index, curated_hits)
    already = {m["markText"] for m in curated_hits}
    uspto_hits = (
        _query_uspto_phrases(index, clauses, surface=surface, already_matched_phrases=already)
        if index is not None
        else []
    )
    return _finalize_verdict(curated_hits + uspto_hits)


def screen_design_phrases(
    phrases: list[str],
    *,
    index: sqlite3.Connection | None = None,
    tenant_ip_rules: dict[str, dict[str, Any]] | None = None,
) -> ScreeningVerdict:
    clean_phrases = [
        p.strip()
        for p in (phrases or [])
        if isinstance(p, str) and 2 <= len(p.strip()) <= 240
    ]
    if not clean_phrases:
        return ScreeningVerdict(
            status="complete",
            risk="no_match",
            matches=[],
            live_count=0,
            dead_count=0,
            unknown_count=0,
            primary_conflict=None,
            source=SOURCE_V2,
        )
    joined = " | ".join(clean_phrases)
    return screen_text(
        joined,
        index=index,
        surface="design_slogan",
        strip_blanks=False,
        allow_product_terms=True,
        tenant_ip_rules=tenant_ip_rules,
    )


def screen_outbound_copy(
    *,
    title: str,
    highlights: list[str],
    search_terms: list[str],
    description: str = "",
    target_garment: str | None = None,
    index: sqlite3.Connection | None = None,
    extra_scrub_terms: list[str] | tuple[str, ...] = (),
    tenant_ip_rules: dict[str, dict[str, Any]] | None = None,
) -> ScreeningVerdict:
    """Screen AI-generated TikTok Shop outbound copy before saving or SMS handoff."""
    segments = [title, *(highlights or []), *(search_terms or [])]
    if description:
        segments.append(description)
    combined_raw = " | ".join(s.strip() for s in segments if isinstance(s, str) and s.strip())

    allowed_blanks = SKU_ALLOWED_BLANK_CODES.get((target_garment or "").upper(), frozenset())
    blank_leaks: list[dict[str, Any]] = []
    lowered_fold = APOS_RE.sub("", fold_ascii(combined_raw).casefold())
    for brand_label, blank_code, pattern in BLANK_GARMENT_PATTERNS:
        if blank_code in allowed_blanks:
            continue
        if pattern.search(lowered_fold):
            blank_leaks.append(
                {
                    "markText": brand_label,
                    "matchedText": brand_label,
                    "serialNumber": "BLANK-BRAND",
                    "liveStatus": "LIVE",
                    "source": "Blank Garment Brand Gate",
                    "statusCode": "BLANK_GARMENT_LEAK",
                    "class": "025/Blank",
                    "registered": True,
                    "stdChar": True,
                    "category": "blank_garment_leak",
                    "surface": "outbound_copy",
                    "severity": "conflict",
                }
            )

    norm_combined = f" {normalize_clause_text(combined_raw, strip_blanks=False)} "
    for raw_scrub in extra_scrub_terms or ():
        norm_scrub = normalize_clause_text(str(raw_scrub or ""), strip_blanks=False)
        if norm_scrub and len(norm_scrub) >= 3 and f" {norm_scrub} " in norm_combined:
            blank_leaks.append(
                {
                    "markText": norm_scrub,
                    "matchedText": norm_scrub,
                    "serialNumber": "SEO-SCRUB",
                    "liveStatus": "LIVE",
                    "source": "Inbound SEO Scrub Gate V3",
                    "statusCode": "SEO_SCRUB_LEAK",
                    "class": "025/Scrub",
                    "registered": True,
                    "stdChar": True,
                    "category": "seo_scrub_leak",
                    "surface": "outbound_copy",
                    "severity": "conflict",
                }
            )

    primary_seo = " | ".join(
        s.strip() for s in [title, *(search_terms or [])] if isinstance(s, str) and s.strip()
    )
    prose_seo = " | ".join(
        s.strip() for s in [*(highlights or []), description] if isinstance(s, str) and s.strip()
    )

    own_conn = False
    conn = index
    if conn is None and resolve_index_path().is_file():
        conn = open_index()
        own_conn = True
    try:
        v_primary = screen_text(
            primary_seo,
            index=conn,
            surface="outbound_copy",
            strip_blanks=True,
            allow_product_terms=True,
            tenant_ip_rules=tenant_ip_rules,
        )
        v_prose = screen_text(
            prose_seo,
            index=None,
            surface="outbound_copy",
            strip_blanks=True,
            allow_product_terms=True,
            tenant_ip_rules=tenant_ip_rules,
        )
    finally:
        if own_conn and conn is not None:
            conn.close()

    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for m in [*blank_leaks, *v_primary.matches, *v_prose.matches]:
        dedup.setdefault((str(m.get("markText")), str(m.get("severity"))), m)
    return _finalize_verdict(list(dedup.values()))


def lookup_trademark_queries(
    queries: list[str],
    *,
    mode: str = "exactMatch",
    index: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """Direct offline lookup against Curated IP/Product TM + USPTO Class 025 `marks_v2.sqlite`."""
    own_conn = False
    conn = index
    if conn is None and resolve_index_path().is_file():
        conn = open_index()
        own_conn = True
    try:
        results: dict[str, dict[str, Any]] = {}
        for raw_q in queries:
            norm_q = normalize_clause_text(raw_q, strip_blanks=False)
            if not norm_q:
                continue
            verdict = screen_text(
                raw_q,
                index=conn,
                surface="lookup",
                strip_blanks=False,
                allow_product_terms=True,
            )
            for match in verdict.matches:
                key = f"{match.get('serialNumber')}:{match.get('markText')}:{match.get('liveStatus')}"
                results.setdefault(key, match)

            if conn is not None:
                has_std = _index_has_std_char(conn)
                std_col = "std_char" if has_std else "1 AS std_char"
                if mode == "exactMatch":
                    rows = conn.execute(
                        f"SELECT phrase, serial, state, code, registered, {std_col} "
                        f"FROM marks WHERE phrase = ? "
                        f"ORDER BY (state='LIVE') DESC, registered DESC, serial DESC LIMIT 25",
                        (norm_q,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT phrase, serial, state, code, registered, {std_col} "
                        f"FROM marks WHERE phrase LIKE ? "
                        f"ORDER BY (state='LIVE') DESC, registered DESC, length(phrase) ASC, serial DESC LIMIT 40",
                        (f"%{norm_q}%",),
                    ).fetchall()
                for phrase, serial, state, code, reg, std_c in rows:
                    key = f"{serial}:{phrase}:{state}"
                    results.setdefault(
                        key,
                        {
                            "markText": phrase,
                            "matchedText": phrase,
                            "serialNumber": serial,
                            "liveStatus": state,
                            "source": SOURCE_V2,
                            "statusCode": code,
                            "class": "025",
                            "registered": bool(reg),
                            "stdChar": bool(std_c),
                            "category": "uspto_lookup",
                            "surface": "lookup",
                            "severity": "conflict" if (state == "LIVE" and reg and std_c) else ("review" if state == "LIVE" else "dead"),
                        },
                    )
        return list(results.values())[:200]
    finally:
        if own_conn and conn is not None:
            conn.close()
