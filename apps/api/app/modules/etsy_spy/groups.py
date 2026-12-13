"""Deterministic, mutually exclusive Etsy listing topic groups.

Groups are assigned from observed listing titles and search keywords, never
generated or guessed from a per-page subset. Lowest rank wins across repeated
Search/Shop/keyword observations of the same Etsy Listing ID.
"""
from __future__ import annotations

import re

from sqlalchemy import case, func, literal, or_

# Higher-signal design themes take precedence over generic product wording.
# Group codes are stable API identifiers; the UI may translate labels.
CATEGORY_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("christmas", "Christmas", (
        "christmas", "xmas", "santa", "rudolph", "reindeer", "grinch",
        "north pole", "merry and bright", "elf on the shelf", "sleigh")),
    ("thanksgiving", "Thanksgiving", (
        "thanksgiving", "turkey day", "gobble gobble", "friendsgiving")),
    ("halloween", "Halloween", (
        "halloween", "spooky", "pumpkin", "trick or treat", "witchy",
        "haunted", "ghost", "hocus pocus")),
    ("valentine", "Valentine", (
        "valentine", "valentines", "galentine", "galentines")),
    # Explicit seasonal intent precedes broad sports, family, animal and craft themes.
    # Generic "mom", "dad", "football" and "teacher" remain evergreen.
    ("super_bowl", "Super Bowl", ("super bowl", "superbowl", "big game sunday")),
    ("lunar_new_year", "Lunar New Year", ("lunar new year", "chinese new year")),
    ("new_year", "New Year", ("new year", "new years", "new year s")),
    ("st_patricks", "St. Patrick's Day", ("st patrick s day", "st patricks day",
        "saint patrick s day", "saint patricks day", "st paddy s day", "st paddys day")),
    ("march_madness", "March Madness", ("march madness", "college basketball tournament")),
    ("easter", "Easter", ("easter", "resurrection sunday")),
    ("earth_day", "Earth Day", ("earth day",)),
    ("cinco_de_mayo", "Cinco de Mayo", ("cinco de mayo",)),
    ("teacher_appreciation", "Teacher Appreciation", ("teacher appreciation", "thank you teacher")),
    ("mothers_day", "Mother's Day", ("mother s day", "mothers day", "mothering sunday")),
    ("graduation", "Graduation", ("graduation", "graduating class", "graduate gift", "grad gift")),
    ("memorial_day", "Memorial Day", ("memorial day",)),
    ("pride", "Pride Month", ("pride month", "lgbtq pride", "gay pride", "pride parade")),
    ("fathers_day", "Father's Day", ("father s day", "fathers day")),
    ("juneteenth", "Juneteenth", ("juneteenth",)),
    ("independence_day", "Independence Day", ("independence day", "fourth of july",
        "4th of july", "july 4th", "july fourth")),
    ("back_to_school", "Back to School", ("back to school", "first day of school",
        "100 days of school", "100th day of school")),
    ("labor_day", "Labor Day", ("labor day", "labour day")),
    ("grandparents_day", "Grandparents Day", ("grandparents day", "grandparent s day")),
    ("breast_cancer_awareness", "Breast Cancer Awareness", ("breast cancer awareness", "pink october")),
    ("veterans_day", "Veterans Day", ("veterans day", "veteran s day")),
    ("hanukkah", "Hanukkah", ("hanukkah", "chanukah", "chanukkah", "hanukah")),
    ("ramadan_eid", "Ramadan & Eid", ("ramadan", "eid mubarak", "eid al fitr", "eid al adha")),
    ("diwali", "Diwali", ("diwali", "deepavali")),
    ("dia_de_los_muertos", "Dia de los Muertos", ("dia de los muertos", "día de los muertos", "day of the dead")),
    ("oktoberfest", "Oktoberfest", ("oktoberfest",)),
    ("summer", "Summer", ("summer vacation", "summer break", "summer vibes")),
    ("autumn", "Fall / Autumn", ("fall vibes", "autumn vibes", "hello fall", "hello autumn")),
    ("winter", "Winter", ("winter vacation", "winter vibes", "hello winter")),
    ("spring", "Spring", ("spring break", "spring vibes", "hello spring")),
    # Bootleg is a separately filterable commercial design style. Explicit
    # seasonal occasions still win; generic vintage/retro is not bootleg.
    ("bootleg", "Bootleg", ("bootleg", "bootlegs", "boot leg", "boot legs")),
    ("birthday", "Birthday", ("birthday",)),
    ("wedding", "Wedding", ("wedding", "bachelorette", "bridesmaid", "bride to be", "bridal shower", "groomsman", "groomsmen")),
    ("anniversary", "Anniversary", ("anniversary",)),
    ("baby", "Pregnancy & Baby", ("pregnancy announcement", "baby shower", "mom to be", "dad to be")),
    ("retirement", "Retirement", ("retirement", "retired", "retiree")),
    ("engagement", "Engagement", ("engagement party", "just engaged", "fiance", "fiancee", "fiancé", "fiancée", "future mrs")),
    ("family_reunion", "Family Reunion", ("family reunion", "family gathering")),
    ("memorial", "Memorial & Remembrance", ("in loving memory", "rest in peace", "memorial shirt", "memorial tee", "forever in our hearts")),
    ("housewarming", "Housewarming", ("housewarming", "new home gift")),
    ("friendship", "Friendship", ("best friend", "best friends", "bestie", "besties", "friendship", "soul sister")),
    ("travel", "Travel & Vacation", ("vacation", "cruise trip", "cruise squad", "family cruise", "cruise crew", "road trip", "universal studios", "theme park", "disney trip", "disney vacation", "disney world trip", "girls trip", "beach trip", "family trip", "travel crew", "travel lover")),
    ("golf", "Golf", ("golf", "golfer", "golfing", "golfers", "golf club", "may the course be with you")),
    ("outdoor", "Fishing & Outdoors", ("fishing", "fisherman", "fishermen", "angler", "anglers", "hunting", "hunter", "camping", "camper", "hiking", "hiker", "hikers", "national park", "national parks")),
    ("fitness", "Fitness", ("gym rat", "gym lover", "weightlifting", "powerlifting", "bodybuilding", "pilates", "yoga", "fitness", "marathon runner", "workout")),
    ("healthcare", "Healthcare", ("nurse", "nurses", "nursing", "registered nurse", "doctor", "dentist", "dental assistant", "pharmacist", "physical therapist", "medical assistant", "midwife", "nurse practitioner")),
    ("first_responders", "First Responders", ("firefighter", "firefighters", "fireman", "paramedic", "paramedics", "emt", "police officer", "first responder", "first responders")),
    ("teachers", "Teachers", ("teacher", "teachers", "teaching", "educator", "educators", "school counselor")),
    ("military", "Military", ("veteran", "veterans", "military", "army veteran", "navy veteran", "marine corps", "air force veteran")),
    ("professions", "Professions", ("engineer", "engineers", "mechanic", "mechanics", "electrician", "plumber", "truck driver", "hair stylist", "hairstylist", "barber", "accountant", "social worker", "postal worker", "chef", "construction worker")),
    ("mental_health", "Mental Health", ("mental health", "mental health awareness", "anxiety awareness", "therapy is cool", "self care")),
    ("awareness", "Awareness", ("autism awareness", "autism acceptance", "cancer survivor", "cancer awareness", "cancer fighter", "down syndrome awareness", "suicide prevention", "disability awareness")),
    ("anime", "Anime & Manga", ("anime", "manga", "otaku", "cosplay")),
    ("pop_culture", "Pop Culture", ("pop culture", "viral meme", "internet meme", "connor wood", "connor wood eras", "celebrity fan")),
    ("western", "Western & Cowboy", ("cowboy", "cowgirl", "western wear", "rodeo", "cowgirl era")),
    ("vehicles", "Cars & Motorcycles", ("car enthusiast", "car lover", "race car", "racecar", "motorcycle", "motorcycles", "biker", "bikers", "classic car", "car racing", "truck lover")),
    ("food_drink", "Food & Drinks", ("coffee lover", "coffee addict", "coffee club", "espresso", "wine lover", "wine mom", "beer lover", "pizza lover", "taco lover", "tacos", "pickle lover", "foodie", "matcha lover", "baking lover")),
    ("gardening", "Gardening", ("gardening", "gardener", "garden lover", "plant mom", "plant dad", "plant lady", "houseplant", "plant lover")),
    ("sports", "Sports", (
        "football", "baseball", "basketball", "soccer", "hockey", "rugby",
        "volleyball", "buffalo bills", "bulldogs", "tennis", "pickleball", "softball", "lacrosse", "wrestling", "cheerleading", "gymnastics", "track and field", "swimming", "bowling", "nascar", "formula one", "f1 racing", "skiing", "snowboarding")),
    ("books", "Books", (
        "bookworm", "bookish", "books", "reading", "reader", "librarian",
        "book lover", "book club", "library")),
    ("gaming", "Gaming", (
        "video game", "gaming", "gamer", "game day", "level up",
        "dungeons and dragons", "dnd", "rpg", "xbox")),
    ("movies", "Movies & TV", (
        "movie", "film", "cinema", "tv show", "snape", "harry potter",
        "hobbit", "lord of the rings", "bobs burgers", "bob s burgers",
        "aragorn", "basgiath", "law and order", "law order", "olivia benson", "dwts", "dancing with the stars", "tv series", "television show", "sitcom", "reality tv")),
    ("music", "Music", (
        "music", "concert", "singer", "rock band", "stevie nicks",
        "tour shirt", "guitar", "song lyric", "jonas brothers", "jonas sweatshirt", "jonas shirt", "band tee", "band shirt", "concert tee", "musician", "music lover")),
    ("animals", "Animals", (
        "frog", "silly goose", "goose", "cat", "dog", "puppy", "kitten",
        "pet", "bird", "cow", "horse", "duck", "chicken", "otter", "tiger", "tigers", "lion", "lions", "wolf", "wolves", "bear", "bears", "fox", "foxes", "raccoon", "rabbit", "bunny", "dachshund", "beagle", "capybara", "shark", "whale", "butterfly", "butterflies", "elephant", "giraffe", "cats", "dogs", "puppies", "kittens")),
    ("crafts", "Crafts", (
        "sewing", "crochet", "knitting", "quilt", "quilter",
        "embroidery lover", "embroidery hobby", "embroiderer", "crafting", "craft lover", "crocheter", "knitter", "sewist", "quilting")),
    ("faith", "Faith", (
        "christian", "jesus", "bible", "scripture", "church", "prayer",
        "holy spirit", "faith over fear")),
    ("family", "Family", (
        "mama", "mom", "mother", "dad", "father", "grandma", "grandpa",
        "nana", "papa", "family reunion", "family", "cousin", "cousins", "sister", "sisters", "brother", "brothers", "sibling", "siblings", "big sis", "little sis", "lil sis", "big bro", "little bro", "lil bro", "aunt", "auntie", "uncle", "grandmother", "grandfather", "grandparents", "daughter", "son", "granddaughter", "grandson", "wife", "husband", "couples", "couple")),
    ("motivational", "Motivation", (
        "you can do hard things", "keep going", "be brave", "stay strong",
        "you are enough", "be kind", "choose joy", "believe in yourself", "positive vibes", "good vibes only")),
    ("nature", "Nature & Floral", ("wildflower", "wildflowers", "floral", "botanical", "sunflower", "sunflowers", "mountain lover", "nature lover", "forest lover", "flower lover")),
    ("humor", "Humor & Sarcasm", ("sarcastic", "sarcasm", "dark humor", "dad joke", "dad jokes", "funny saying", "funny quote", "funny slogan", "funny meme")),
    ("aesthetic", "Aesthetic & Graphic", ("abstract art", "abstract graphic", "geometric design", "geometric graphic", "minimalist graphic", "retro aesthetic", "y2k aesthetic", "grunge aesthetic", "gothic aesthetic", "coquette aesthetic", "boho aesthetic", "nostalgia graphic")),
)
OTHER_GROUP_KEY = "other"
GROUP_LABELS = {code: label for code, label, _ in CATEGORY_GROUPS} | {
    OTHER_GROUP_KEY: "Chưa phân loại",
}
GROUP_RANKS = {code: index for index, (code, _, _) in enumerate(CATEGORY_GROUPS)}


def _words(value):
    # Word boundaries also prevent "cat" matching "educate".
    for punctuation in ("-", "_", ".", "/", "&", ",", "'", "’", ":", "!", "?", "(", ")", "#"):
        value = func.replace(value, punctuation, " ")
    for _ in range(2):
        value = func.replace(value, "  ", " ")
    return literal(" ") + func.trim(value) + literal(" ")


def _phrase_pattern(phrases: tuple[str, ...]) -> str:
    alternatives = "|".join(re.escape(phrase).replace(r"\ ", "[^a-z0-9]+") for phrase in phrases)
    return r"(^|[^a-z0-9])(" + alternatives + r")([^a-z0-9]|$)"


_OCCASION_PATTERNS = {code: re.compile(_phrase_pattern(phrases))
                      for code, _, phrases in CATEGORY_GROUPS}


def listing_occasion_badges(title: str | None, keyword: str | None,
                            primary_rank: int | None) -> list[dict]:
    """Primary uses the parent/day facet rank; extras require title evidence."""
    if primary_rank is None:
        source = ((title or "") + " " + (keyword or "")).lower()
        primary_rank = next((GROUP_RANKS[code] for code, pattern in _OCCASION_PATTERNS.items()
                             if pattern.search(source)), len(CATEGORY_GROUPS))
    primary = (CATEGORY_GROUPS[primary_rank][0]
               if 0 <= primary_rank < len(CATEGORY_GROUPS) else OTHER_GROUP_KEY)
    keys = [primary]
    if primary != OTHER_GROUP_KEY:
        keys.extend(code for code, pattern in _OCCASION_PATTERNS.items()
                    if code != primary and pattern.search((title or "").lower()))
    return [{"key": code, "label": GROUP_LABELS[code], "primary": index == 0}
            for index, code in enumerate(keys)]


def category_phrase_condition(listing, group_code: str):
    """Match the same word-bounded phrases used by the topic badge.

    This intentionally ignores other groups' precedence: if the title or
    search keyword contains a requested season, it must route to Later even
    when another group appears earlier in the daily category CASE.
    """
    phrases = next(
        (phrases for code, _label, phrases in CATEGORY_GROUPS
         if code == group_code), ()
    )
    if not phrases:
        return literal(False)
    # A compact word-boundary regex reuses the existing group vocabulary but
    # avoids embedding the sixteen nested punctuation REPLACE operations once
    # per phrase inside every distinct/day-group query. SQLAlchemy compiles
    # regexp_match for PostgreSQL (~) and SQLite (REGEXP via re.search).
    pattern = _OCCASION_PATTERNS[group_code].pattern
    source = func.lower(func.coalesce(listing.title, "") + literal(" ") +
                        func.coalesce(listing.keyword, ""))
    return source.regexp_match(pattern)


def category_rank_expression(listing):
    """Portable SQLite/PostgreSQL CASE; one stable precedence rank per row."""
    # One bounded regex per group, not a nested punctuation REPLACE per phrase.
    return case(*[(category_phrase_condition(listing, code), index)
                  for index, (code, _, _) in enumerate(CATEGORY_GROUPS)],
                else_=len(CATEGORY_GROUPS))
