"""Bounded scene cues for one-person Jenca clips. Never pass listing copy to an image model."""
import re

from app.modules.muse_bridge import jenca_story as story

PROFILE = "occasion_v1"
# Keep props well away from the print. All action comes from the adult and the location.
# Each cue is (background, ambient sound, reaction).
CUES = {
    "remembrance": ("a quiet sunlit garden path beside a stone bench", "gentle garden breeze and leaves", "a calm reflective gaze"),
    "mothers_day": ("a sunlit brunch patio beside a linen side table", "morning birds and soft ribbon rustle", "a warm gentle half-smile"),
    "fathers_day": ("a sunlit backyard patio beside a wooden prep table", "warm outdoor breeze and wood tap", "a composed proud nod"),
    "valentine": ("a bright sunlit floral counter with soft greenery", "subtle paper wrap rustle", "a soft understated half-smile"),
    "birthday": ("a sunlit wooden console table with a wrapped gift box", "crisp paper and ribbon rustle", "a light warm expression"),
    "graduation": ("a sunlit campus courtyard path beside a low stone wall", "breeze rustling courtyard leaves", "a quiet proud nod"),
    "wedding": ("a sunlit garden patio beside a linen-draped side table", "soft garden birds and card rustle", "a quiet fond expression"),
    "christmas": ("a warm daylight living room corner with soft pine accents", "crisp kraft paper and twine rustle", "a warm relaxed look"),
    "halloween": ("a crisp autumn porch in natural daylight with small pumpkins", "dry autumn leaves rustling", "a wry playful smirk"),
    "easter": ("a sunny spring garden patio beside a wooden bench", "spring songbirds and wicker rustle", "a bright relaxed half-smile"),
    "thanksgiving": ("a warm sunlit dining table edge with folded linen", "soft linen cloth and dish contact", "a calm appreciative nod"),
    "independence": ("a sunlit backyard picnic table in clear summer daylight", "warm summer breeze and glass clink", "an easy confident nod"),
    "family": ("a sunlit kitchen counter corner with fresh wildflowers", "morning birds outside and ceramic tap", "a warm grounded half-smile"),
    "marina": ("a sunlit wooden marina boardwalk beside calm water", "gentle water lapping against wood", "a relaxed knowing half-smile"),
    "golf": ("a sunny practice green walkway in crisp daylight", "light outdoor breeze on turf", "a wry understated nod"),
    "moon": ("a quiet early-evening porch in soft natural twilight", "gentle evening crickets and ceramic clink", "a calm upward glance that settles"),
    "pets": ("a sunlit home entryway beside a low wooden bench", "canvas strap rustle and soft room ambience", "a warm affectionate half-smile"),
    "art": ("a sunlit creative workbench with closed sketchbooks", "wood pencil tap on paper", "a thoughtful focused nod"),
    "tea": ("a quiet sunlit wooden tea counter with ceramic ware", "soft ceramic cup settling on wood", "a calm peaceful expression"),
    "science": ("a bright sunlit study corner beside a wooden desk", "crisp notebook page rustle and pen click", "a curious eyebrow lift"),
    "books": ("a sunlit reading corner beside blurred wooden bookshelves", "soft paperback page rustle", "a quiet pleased half-smile"),
    "faith": ("a quiet sun-dappled garden walkway in soft daylight", "gentle breeze and distant leaves", "a serene grounded expression"),
    "wildlife": ("a sunny nature trail beside calm water and reeds", "reeds rustling in a light breeze", "a curious observant glance"),
    "school": ("a sunlit wooden study desk corner with stacked notebooks", "soft notebook slide on wood", "a warm encouraging nod"),
    "music": ("a sunlit listening corner with a wooden record shelf", "soft vinyl sleeve rustle", "a subtle rhythmic nod"),
    "coffee": ("a sunlit wooden cafe counter in natural morning light", "soft ceramic cup clink on wood", "a relaxed morning half-smile"),
    "outdoors": ("a sunny woodland trail in clear natural daylight", "breeze through trail foliage", "a refreshed calm look"),
    "ride": ("a sunny park path beside a parked bicycle", "light outdoor breeze and leather tap", "an easy ready-to-roll nod"),
    "gaming": ("a sunlit wooden tabletop game corner in warm daylight", "crisp tile click on wood", "a wry playful nod"),
    "sports": ("a sunlit park walkway near an open recreation field", "crisp outdoor breeze and canvas rustle", "a calm confident nod"),
    "retro": ("a sunlit vintage record corner with warm wood shelves", "soft cardboard sleeve rustle", "a warm nostalgic half-smile"),
    "humor": ("a sunlit neighborhood cafe counter in casual daylight", "soft ceramic clink on wood", "a deadpan look that softens slightly"),
    "everyday": ("the original natural daylight setting with clean backdrop", "soft cotton rustle and room ambience", "a calm natural expression"),
}
MOTIFS = (
    ("marina", "boat boating docking dockfather sailing marina"),
    ("golf", "golf golfing golfer"),
    ("moon", "moon moonlight howling"),
    ("science", "scientist science chemistry physics photosynthesis botany nasa wormhole astronomy"),
    ("tea", "tea teapot iroh"),
    ("art", "art artist painting painter gogh"),
    ("family", "mama mommy mom grandma dad daddy grandpa family"),
    ("pets", "dachshund terrier bulldog frenchie dog dogs cats cat meow meowied"),
    ("sports", "football soccer baseball basketball pickleball"),
    ("books", "books bookish reading librarian"),
    ("faith", "jesus christian church bible prayer pastor"),
    ("wildlife", "hippo zoo wildlife bird goose"),
    ("music", "music musician guitar concert"),
    ("school", "school teacher"),
    ("coffee", "coffee espresso latte"),
    ("outdoors", "hiking camping national park cryptid trail fishing"),
    ("gaming", "mahjong chess boardgame controller arcade"),
    ("humor", "funny humor joke sarcastic"),
    ("retro", "retro vintage"),
)


def cue_for(job, theme):
    title, keyword = (s[:700] if isinstance(s, str) else "" for s in (job.title, job.keyword))
    words = set(re.findall("[a-z0-9]+", title.lower()))
    effective_keyword = "" if len(words) >= 2 else keyword
    topic, occasion, scene = story.direction(theme, title=title, keyword=effective_keyword,
                                            identity=f"{job.listing_key}:{job.artwork_sha256}")
    if topic == "memorial":
        return topic, "remembrance", scene, "remembrance"
    # Generic gift terms in SEO tails should not displace a specific event or title motif.
    if re.search(r"\b(mother|father)['\u2019]?s?[- ]+day\b", title, re.I):
        occasion = "mothers_day" if re.search(r"\bmother['\u2019]?s?[- ]+day\b", title, re.I) else "fathers_day"
    elif "thanksgiving" in words:
        occasion = "thanksgiving"
    elif "july" in words and words.intersection({"4th", "fourth"}):
        occasion = "independence"
    motif = next((key for key, terms in MOTIFS if words.intersection(terms.split())), None)
    fallback = topic if topic in CUES else "everyday"
    if motif in (None, "retro", "humor") and fallback not in ("everyday", "humor", "retro"):
        motif = fallback
    key = occasion if occasion in CUES else motif or fallback
    return topic, occasion, scene, key
